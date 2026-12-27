import ast
import asyncio
import base64
import gc
import html
import io
import logging
import operator
import os
import random
import re
import secrets
import string
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import aiohttp
import qrcode
from aiogram import Bot
from aiogram.types import BufferedInputFile, Message
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

import config

MAX_SIDE = 480
GIF_SIDE = 360

_RATE_CACHE: dict[str, tuple[float, dict]] = {}

_FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "C:\\Windows\\Fonts\\arial.ttf",
)

_EN_KEYS = """`qwertyuiop[]asdfghjkl;'zxcvbnm,./~@#$%^&QWERTYUIOP{}ASDFGHJKL:"ZXCVBNM<>?"""
_RU_KEYS = """ёйцукенгшщзхъфывапролджэячсмитьбю.Ё"№;%:?ЙЦУКЕНГШЩЗХЪФЫВАПРОЛДЖЭЯЧСМИТЬБЮ,"""
_EN_TO_RU = str.maketrans(_EN_KEYS, _RU_KEYS)
_RU_TO_EN = str.maketrans(_RU_KEYS, _EN_KEYS)

_MORSE_MAP = {
    "A": ".-", "B": "-...", "C": "-.-.", "D": "-..", "E": ".", "F": "..-.",
    "G": "--.", "H": "....", "I": "..", "J": ".---", "K": "-.-", "L": ".-..",
    "M": "--", "N": "-.", "O": "---", "P": ".--.", "Q": "--.-", "R": ".-.",
    "S": "...", "T": "-", "U": "..-", "V": "...-", "W": ".--", "X": "-..-",
    "Y": "-.--", "Z": "--..", "0": "-----", "1": ".----", "2": "..---",
    "3": "...--", "4": "....-", "5": ".....", "6": "-....", "7": "--...",
    "8": "---..", "9": "----.", "А": ".-", "Б": "-...", "В": ".--", "Г": "--.",
    "Д": "-..", "Е": ".", "Ж": "...-", "З": "--..", "И": "..", "Й": ".---",
    "К": "-.-", "Л": ".-..", "М": "--", "Н": "-.", "О": "---", "П": ".--.",
    "Р": ".-.", "С": "...", "Т": "-", "У": "..-", "Ф": "..-.", "Х": "....",
    "Ц": "-.-.", "Ч": "---.", "Ш": "----", "Щ": "--.-", "Ы": "-.--", "Ь": "-..-",
    "Э": "..-..", "Ю": "..--", "Я": ".-.-", " ": "/",
}

_FLIP_SRC = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789абвгдежзиклмнопрстуфхцчшщыэюя"
_FLIP_DST = "ɐqɔpǝɟƃɥᴉɾʞlɯuodbɹsʇnʌʍxʎz∀qƆpƎℲפHIſʞ˥WNOԀQɹS┴∩ΛMX⅄Z0ƖᄅƐㄣϛ9ㄥ86ɐƍʚɹɓǝжεиʞvwноudɔɯʎфхǹҺmщıqєoʁ"
_FLIP_MAP = str.maketrans(_FLIP_SRC, _FLIP_DST)

_ZALGO_MARKS = ["\u030d", "\u030e", "\u0304", "\u0305", "\u033f", "\u0311", "\u0306", "\u0310", "\u0352", "\u0357", "\u0351", "\u0307", "\u0308", "\u030a", "\u0342", "\u0343", "\u0344", "\u034a", "\u034b", "\u034c", "\u0303", "\u0302", "\u030c", "\u0350", "\u0300", "\u0301", "\u030b", "\u030f", "\u0312", "\u0313", "\u0314", "\u033d", "\u0309"]

_AST_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}


def format_template(text: str, user_name: str, username: str) -> str:
    now = datetime.now()
    uname = f"@{username}" if username else user_name
    return (
        text.replace("{name}", user_name or "друг")
        .replace("{username}", uname)
        .replace("{time}", now.strftime("%H:%M"))
        .replace("{date}", now.strftime("%d.%m.%Y"))
    )


def _get_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in _FONT_CANDIDATES:
        if os.path.isfile(path):
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                pass
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _wrap_text(draw: ImageDraw.ImageDraw, text: str, font, max_width: int) -> list[str]:
    words = text.replace("\n", " \n ").split(" ")
    lines, cur = [], ""
    for w in words:
        if w == "\n":
            lines.append(cur.strip())
            cur = ""
            continue
        test = (cur + " " + w).strip()
        bbox = draw.textbbox((0, 0), test, font=font)
        if bbox[2] - bbox[0] <= max_width:
            cur = test
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines[:14] or [""]


def _open_resized(raw_bytes: bytes, max_side: int = MAX_SIDE) -> Image.Image:
    with io.BytesIO(raw_bytes) as bio:
        img = Image.open(bio)
        img.load()
    if img.mode not in ("RGB", "RGBA"):
        img = img.convert("RGBA")
    img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    return img


def make_text_gif(text: str, style: str = "banner") -> bytes:
    w, h = 420, 150
    font = _get_font(26)
    frames = []
    clean = (text or "XHronos")[:80]

    if style == "matrix":
        drops = [random.randint(0, 10) for _ in range(28)]
        s_font = _get_font(14)
        for i in range(14):
            im = Image.new("RGB", (w, h), (5, 14, 8))
            d = ImageDraw.Draw(im)
            for col_idx, y_idx in enumerate(drops):
                ch = random.choice("01XHRCODE79")
                d.text((col_idx * 15 + 4, (y_idx * 14) % h), ch, fill=(35, 175, 70), font=s_font)
                drops[col_idx] = (y_idx + 1) % 12
            bbox = d.textbbox((0, 0), clean, font=font)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
            d.rectangle(((w - tw) // 2 - 10, (h - th) // 2 - 8, (w + tw) // 2 + 10, (h + th) // 2 + 8), fill=(5, 20, 10), outline=(60, 255, 120))
            d.text(((w - tw) // 2, (h - th) // 2 - 2), clean, fill=(170, 255, 190), font=font)
            frames.append(im.convert("P", palette=Image.Palette.ADAPTIVE))
    elif style == "pulse":
        for i in range(12):
            val = 120 + int(125 * abs((i - 6) / 6.0))
            im = Image.new("RGB", (w, h), (15, 18, 28))
            d = ImageDraw.Draw(im)
            d.rectangle((6, 6, w - 7, h - 7), outline=(60, val, 255), width=3)
            lines = _wrap_text(d, clean, font, w - 40)[:3]
            y = max(20, (h - len(lines) * 32) // 2)
            for ln in lines:
                bbox = d.textbbox((0, 0), ln, font=font)
                d.text(((w - (bbox[2] - bbox[0])) // 2, y), ln, fill=(230, 240, 255), font=font)
                y += 32
            frames.append(im.convert("P", palette=Image.Palette.ADAPTIVE))
    else:
        dummy = Image.new("RGB", (1, 1))
        tw = ImageDraw.Draw(dummy).textbbox((0, 0), clean, font=font)[2]
        dummy.close()
        total_dist = w + tw + 40
        for i in range(16):
            im = Image.new("RGB", (w, h), (13, 17, 23))
            d = ImageDraw.Draw(im)
            x = w - int((total_dist / 16) * i)
            d.rectangle((4, 4, w - 5, h - 5), outline=(48, 54, 61), width=2)
            d.text((x, (h - 30) // 2), clean, fill=(88, 166, 255), font=font)
            frames.append(im.convert("P", palette=Image.Palette.ADAPTIVE))

    out = io.BytesIO()
    frames[0].save(out, format="GIF", save_all=True, append_images=frames[1:], loop=0, duration=75)
    for f in frames:
        f.close()
    res = out.getvalue()
    out.close()
    gc.collect()
    return res


def make_image_gif(raw_bytes: bytes, style: str = "shake") -> bytes:
    base = _open_resized(raw_bytes, GIF_SIDE).convert("RGB")
    w, h = base.size
    frames = []

    if style == "spin":
        for i in range(12):
            fr = base.rotate(i * 30, fillcolor=(13, 17, 23))
            frames.append(fr.convert("P", palette=Image.Palette.ADAPTIVE))
    elif style == "pulse":
        for i in range(12):
            scale = 1.0 + 0.16 * (1.0 - abs((i - 6) / 6.0))
            nw, nh = int(w * scale), int(h * scale)
            zoomed = base.resize((nw, nh), Image.Resampling.BILINEAR)
            lx, ty = (nw - w) // 2, (nh - h) // 2
            fr = zoomed.crop((lx, ty, lx + w, ty + h))
            zoomed.close()
            frames.append(fr.convert("P", palette=Image.Palette.ADAPTIVE))
    elif style == "glitch":
        for i in range(12):
            r, g, b = base.split()
            shift = random.randint(-12, 12)
            r2 = r.transform((w, h), Image.Transform.AFFINE, (1, 0, shift, 0, 1, 0))
            b2 = b.transform((w, h), Image.Transform.AFFINE, (1, 0, -shift, 0, 1, 0))
            fr = Image.merge("RGB", (r2, g, b2))
            frames.append(fr.convert("P", palette=Image.Palette.ADAPTIVE))
    elif style == "slide":
        for i in range(12):
            dx = int((w / 12) * i)
            fr = Image.new("RGB", (w, h))
            fr.paste(base.crop((dx, 0, w, h)), (0, 0))
            fr.paste(base.crop((0, 0, dx, h)), (w - dx, 0))
            frames.append(fr.convert("P", palette=Image.Palette.ADAPTIVE))
    else:
        offsets = [(-8, -4), (8, 5), (-6, 6), (7, -5), (-5, 0), (5, 4), (0, -6), (6, 2), (-7, -3), (4, 6)]
        for dx, dy in offsets:
            fr = base.transform((w, h), Image.Transform.AFFINE, (1, 0, dx, 0, 1, dy))
            frames.append(fr.convert("P", palette=Image.Palette.ADAPTIVE))

    base.close()
    out = io.BytesIO()
    frames[0].save(out, format="GIF", save_all=True, append_images=frames[1:], loop=0, duration=70)
    for f in frames:
        f.close()
    res = out.getvalue()
    out.close()
    gc.collect()
    return res


def make_quote_card(author: str, text: str, avatar_bytes: bytes | None = None) -> bytes:
    w = 640
    t_font = _get_font(22)
    a_font = _get_font(20)
    dummy = Image.new("RGB", (w, 100))
    lines = _wrap_text(ImageDraw.Draw(dummy), text[:450], t_font, w - 140)
    dummy.close()
    h = max(140, 86 + len(lines) * 30)

    im = Image.new("RGB", (w, h), (18, 22, 30))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((10, 10, w - 11, h - 11), radius=18, fill=(26, 32, 44), outline=(56, 139, 253), width=2)

    if avatar_bytes:
        av = _open_resized(avatar_bytes, 64).convert("RGBA").resize((64, 64))
        mask = Image.new("L", (64, 64), 0)
        ImageDraw.Draw(mask).ellipse((0, 0, 63, 63), fill=255)
        im.paste(av.convert("RGB"), (28, 28), mask)
        av.close()
        mask.close()
    else:
        d.ellipse((28, 28, 92, 92), fill=(31, 111, 235))
        init = (author[:1] or "?").upper()
        d.text((52, 46), init, fill=(255, 255, 255), font=_get_font(26))

    d.text((112, 28), author[:36], fill=(88, 166, 255), font=a_font)
    y = 62
    for ln in lines:
        d.text((112, y), ln, fill=(235, 240, 245), font=t_font)
        y += 30

    out = io.BytesIO()
    im.save(out, format="PNG")
    im.close()
    res = out.getvalue()
    out.close()
    return res


def make_demotivator(raw_bytes: bytes, title: str, subtitle: str = "") -> bytes:
    src = _open_resized(raw_bytes, MAX_SIDE).convert("RGB")
    pw, ph = src.size
    pad = 44
    bottom = 115 if subtitle else 85
    w, h = pw + pad * 2, ph + pad + bottom

    im = Image.new("RGB", (w, h), (0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rectangle((pad - 4, pad - 4, pad + pw + 3, pad + ph + 3), outline=(255, 255, 255), width=2)
    im.paste(src, (pad, pad))
    src.close()

    f_title = _get_font(28)
    f_sub = _get_font(18)
    t_box = d.textbbox((0, 0), title[:40], font=f_title)
    d.text(((w - (t_box[2] - t_box[0])) // 2, pad + ph + 16), title[:40], fill=(255, 255, 255), font=f_title)
    if subtitle:
        s_box = d.textbbox((0, 0), subtitle[:55], font=f_sub)
        d.text(((w - (s_box[2] - s_box[0])) // 2, pad + ph + 54), subtitle[:55], fill=(210, 210, 210), font=f_sub)

    out = io.BytesIO()
    im.save(out, format="PNG")
    im.close()
    res = out.getvalue()
    out.close()
    return res


def make_meme_caption(raw_bytes: bytes, text: str) -> bytes:
    src = _open_resized(raw_bytes, MAX_SIDE).convert("RGB")
    w, ph = src.size
    font = _get_font(24)
    lines = _wrap_text(ImageDraw.Draw(src), text[:240], font, w - 32)[:5]
    bar_h = 26 + len(lines) * 30

    im = Image.new("RGB", (w, ph + bar_h), (255, 255, 255))
    d = ImageDraw.Draw(im)
    y = 14
    for ln in lines:
        d.text((16, y), ln, fill=(15, 15, 15), font=font)
        y += 30
    im.paste(src, (0, bar_h))
    src.close()

    out = io.BytesIO()
    im.save(out, format="PNG")
    im.close()
    res = out.getvalue()
    out.close()
    return res


def make_sticker_webp(raw_bytes: bytes) -> bytes:
    im = _open_resized(raw_bytes, 512).convert("RGBA")
    out = io.BytesIO()
    im.save(out, format="WEBP", quality=85)
    im.close()
    res = out.getvalue()
    out.close()
    return res


def make_round_png(raw_bytes: bytes) -> bytes:
    im = _open_resized(raw_bytes, MAX_SIDE).convert("RGBA")
    side = min(im.size)
    im = ImageOps.fit(im, (side, side), Image.Resampling.LANCZOS)
    mask = Image.new("L", (side, side), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, side - 1, side - 1), fill=255)
    im.putalpha(mask)
    mask.close()
    out = io.BytesIO()
    im.save(out, format="PNG")
    im.close()
    res = out.getvalue()
    out.close()
    return res


def apply_fx(raw_bytes: bytes, fx: str, wm_text: str = "") -> bytes:
    im = _open_resized(raw_bytes, MAX_SIDE).convert("RGB")
    if fx == "blur":
        im = im.filter(ImageFilter.GaussianBlur(radius=6))
    elif fx == "pixel":
        w, h = im.size
        small = im.resize((max(16, w // 14), max(16, h // 14)), Image.Resampling.NEAREST)
        im.close()
        im = small.resize((w, h), Image.Resampling.NEAREST)
    elif fx == "bw":
        im = ImageOps.grayscale(im).convert("RGB")
    elif fx == "invert":
        im = ImageOps.invert(im)
    elif fx == "mirror":
        im = ImageOps.mirror(im)
    elif fx == "wm" and wm_text:
        im = im.convert("RGBA")
        overlay = Image.new("RGBA", im.size, (0, 0, 0, 0))
        d = ImageDraw.Draw(overlay)
        font = _get_font(22)
        w, h = im.size
        for y in range(20, h, 90):
            for x in range(10, w, 180):
                d.text((x, y), wm_text[:24], fill=(255, 255, 255, 95), font=font)
        im = Image.alpha_composite(im, overlay).convert("RGB")
        overlay.close()

    out = io.BytesIO()
    im.save(out, format="PNG")
    im.close()
    res = out.getvalue()
    out.close()
    return res


def make_palette_card(raw_bytes: bytes) -> bytes:
    im = _open_resized(raw_bytes, 160).convert("RGB")
    q = im.quantize(colors=5, method=Image.Quantize.MEDIANCUT)
    pal = q.getpalette()[:15]
    im.close()
    q.close()
    colors = [(pal[i], pal[i + 1], pal[i + 2]) for i in range(0, len(pal), 3)][:5]

    card = Image.new("RGB", (500, 140), (18, 22, 28))
    d = ImageDraw.Draw(card)
    font = _get_font(16)
    cw = 100
    for idx, rgb in enumerate(colors):
        x0 = idx * cw
        d.rectangle((x0 + 6, 10, x0 + cw - 6, 95), fill=rgb)
        hex_c = f"#{rgb[0]:02X}{rgb[1]:02X}{rgb[2]:02X}"
        d.text((x0 + 14, 106), hex_c, fill=(230, 237, 243), font=font)

    out = io.BytesIO()
    card.save(out, format="PNG")
    card.close()
    res = out.getvalue()
    out.close()
    return res


def make_ascii_art(raw_bytes: bytes) -> str:
    chars = "@%#*+=-:. "
    im = _open_resized(raw_bytes, 120).convert("L")
    w = 38
    h = max(10, int((im.height / max(1, im.width)) * w * 0.52))
    im = im.resize((w, h), Image.Resampling.BILINEAR)
    pixels = list(im.getdata())
    im.close()
    lines = []
    for row in range(h):
        line = "".join(chars[min(9, pixels[row * w + col] * 10 // 256)] for col in range(w))
        lines.append(line)
    return "\n".join(lines)


def strip_exif(raw_bytes: bytes) -> bytes:
    with io.BytesIO(raw_bytes) as bio:
        src = Image.open(bio)
        src.load()
        clean = Image.new(src.mode, src.size)
        clean.putdata(list(src.getdata()))
        src.close()
    if clean.mode not in ("RGB", "RGBA"):
        clean = clean.convert("RGB")
    out = io.BytesIO()
    clean.save(out, format="PNG")
    clean.close()
    res = out.getvalue()
    out.close()
    return res


def make_qr_png(data: str) -> bytes:
    qr = qrcode.QRCode(border=2, box_size=8)
    qr.add_data(data[:600])
    qr.make(fit=True)
    im = qr.make_image(fill_color="black", back_color="white").convert("RGB")
    out = io.BytesIO()
    im.save(out, format="PNG")
    im.close()
    res = out.getvalue()
    out.close()
    return res


def make_vcard_qr(raw_args: str) -> bytes:
    parts = [p.strip() for p in raw_args.split("|")]
    name = parts[0] if len(parts) > 0 and parts[0] else "Contact"
    phone = parts[1] if len(parts) > 1 else ""
    note = parts[2] if len(parts) > 2 else ""
    payload = f"BEGIN:VCARD\nVERSION:3.0\nFN:{name}\n"
    if phone:
        payload += f"TEL:{phone}\n"
    if note:
        payload += f"NOTE:{note}\n"
    payload += "END:VCARD"
    return make_qr_png(payload)


def safe_calc(expr: str) -> str:
    clean = expr.strip().replace(",", ".").replace("^", "**")
    if len(clean) > 80:
        return "Слишком длинное выражение."

    def _eval(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        if isinstance(node, ast.UnaryOp) and type(node.op) in _AST_OPS:
            return _AST_OPS[type(node.op)](_eval(node.operand))
        if isinstance(node, ast.BinOp) and type(node.op) in _AST_OPS:
            right = _eval(node.right)
            if isinstance(node.op, ast.Pow) and abs(right) > 100:
                raise ValueError("Слишком большая степень")
            return _AST_OPS[type(node.op)](_eval(node.left), right)
        raise ValueError("Недопустимое выражение")

    try:
        tree = ast.parse(clean, mode="eval")
        res = _eval(tree.body)
        if isinstance(res, float) and res.is_integer():
            res = int(res)
        return f"<code>{html.escape(expr)}</code> = <b>{res}</b>"
    except Exception as e:
        return f"Ошибка вычисления: {e}"


def gen_password(length: int = 16) -> str:
    length = max(8, min(48, length))
    alphabet = string.ascii_letters + string.digits + "!@#$%^&*_-+"
    return "".join(secrets.choice(alphabet) for _ in range(length))


def convert_layout(text: str) -> str:
    ru_cnt = sum(1 for c in text if c in _RU_KEYS)
    en_cnt = sum(1 for c in text if c in _EN_KEYS)
    return text.translate(_RU_TO_EN if ru_cnt > en_cnt else _EN_TO_RU)


def to_morse(text: str) -> str:
    return " ".join(_MORSE_MAP.get(ch, ch) for ch in text.upper())


def to_flip(text: str) -> str:
    return text.translate(_FLIP_MAP)[::-1]


def to_zalgo(text: str) -> str:
    return "".join(ch + "".join(random.choices(_ZALGO_MARKS, k=2)) if ch.isalpha() else ch for ch in text[:120])


def clean_url(url: str) -> str:
    p = urlparse(url.strip())
    if not p.scheme:
        p = urlparse("https://" + url.strip())
    drop = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "fbclid", "yclid", "gclid", "si", "igshid", "ref"}
    q = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if k.lower() not in drop]
    return urlunparse((p.scheme, p.netloc, p.path, p.params, urlencode(q), p.fragment))


def get_timezone_time(offset_str: str) -> str:
    m = re.fullmatch(r"([+-]?\d{1,2})(?::(\d{2}))?", offset_str.strip().replace("UTC", "").replace("utc", ""))
    if not m:
        now = datetime.now(timezone.utc)
        return f"UTC: <b>{now.strftime('%H:%M (%d.%m.%Y)')}</b>"
    hrs = max(-12, min(14, int(m.group(1))))
    mins = int(m.group(2) or 0) * (-1 if hrs < 0 else 1)
    dt = datetime.now(timezone.utc) + timedelta(hours=hrs, minutes=mins)
    sign = "+" if hrs >= 0 else ""
    return f"UTC{sign}{hrs}: <b>{dt.strftime('%H:%M (%d.%m.%Y)')}</b>"


async def fetch_rate(query: str) -> str:
    tokens = query.strip().upper().split()
    amount = 1.0
    if tokens and re.fullmatch(r"\d+(?:\.\d+)?", tokens[0]):
        amount = float(tokens.pop(0))
    src = tokens[0] if len(tokens) >= 1 else "USD"
    dst = tokens[1] if len(tokens) >= 2 else "RUB"

    now = time.time()
    cached = _RATE_CACHE.get("all")
    rates = cached[1] if (cached and now - cached[0] < 300) else None

    if not rates:
        rates = {"RUB": 1.0}
        async with aiohttp.ClientSession() as session:
            try:
                async with session.get("https://www.cbr-xml-daily.ru/daily_json.js", timeout=aiohttp.ClientTimeout(total=4)) as r:
                    if r.status == 200:
                        data = await r.json(content_type=None)
                        for code, info in data.get("Valute", {}).items():
                            rates[code] = info["Value"] / info["Nominal"]
            except Exception:
                pass
            try:
                cg_url = "https://api.coingecko.com/api/v3/simple/price?ids=bitcoin,the-open-network,ethereum,tether&vs_currencies=usd,rub"
                async with session.get(cg_url, timeout=aiohttp.ClientTimeout(total=4)) as r:
                    if r.status == 200:
                        cg = await r.json()
                        mapping = {"BTC": "bitcoin", "TON": "the-open-network", "ETH": "ethereum", "USDT": "tether"}
                        for sym, cid in mapping.items():
                            if cid in cg and "rub" in cg[cid]:
                                rates[sym] = float(cg[cid]["rub"])
            except Exception:
                pass
        _RATE_CACHE["all"] = (now, rates)

    if src not in rates or dst not in rates:
        return f"Неизвестная валюта. Доступно: USD, EUR, RUB, BTC, TON, ETH, USDT, CNY, KZT и др."
    val = amount * (rates[src] / rates[dst])
    return f"<b>{amount:g} {src}</b> = <b>{val:,.4f} {dst}</b>".replace(",", " ")


async def _download_reply_image(bot: Bot, msg: Message) -> bytes | None:
    r = msg.reply_to_message
    if not r:
        return None
    target = None
    if r.photo:
        target = r.photo[-1]
    elif r.sticker and not r.sticker.is_animated and not r.sticker.is_video:
        target = r.sticker
    elif r.document and (r.document.mime_type or "").startswith("image/"):
        target = r.document
    if not target or (getattr(target, "file_size", 0) or 0) > config.MAX_FILE_SCAN_BYTES:
        return None
    buf = io.BytesIO()
    try:
        await bot.download(target, destination=buf)
        return buf.getvalue()
    except Exception:
        return None
    finally:
        buf.close()


async def _send_reply(bot: Bot, msg: Message, text: str = "", photo_bytes: bytes | None = None, anim_bytes: bytes | None = None, sticker_bytes: bytes | None = None, doc_bytes: bytes | None = None, doc_name: str = "file.png"):
    kw = {"business_connection_id": msg.business_connection_id} if msg.business_connection_id else {}
    if anim_bytes:
        await bot.send_animation(msg.chat.id, BufferedInputFile(anim_bytes, filename="xhronos.gif"), **kw)
    elif sticker_bytes:
        await bot.send_sticker(msg.chat.id, BufferedInputFile(sticker_bytes, filename="sticker.webp"), **kw)
    elif photo_bytes:
        await bot.send_photo(msg.chat.id, BufferedInputFile(photo_bytes, filename="xhronos.png"), caption=text or None, parse_mode="HTML" if text else None, **kw)
    elif doc_bytes:
        await bot.send_document(msg.chat.id, BufferedInputFile(doc_bytes, filename=doc_name), caption=text or None, **kw)
    elif text:
        await bot.send_message(msg.chat.id, text, parse_mode="HTML", **kw)


async def execute_tool_command(bot: Bot, msg: Message, cmd: str, arg: str) -> bool:
    """Единый обработчик утилит и медиа-генераторов для Business и Групп. Возвращает True, если команда обработана."""
    r = msg.reply_to_message
    reply_txt = (r.text or r.caption or "") if r else ""
    src_txt = arg.strip() or reply_txt

    if cmd == ".qr":
        if not src_txt:
            return True
        img_b = await asyncio.to_thread(make_qr_png, src_txt)
        await _send_reply(bot, msg, photo_bytes=img_b)
        return True

    if cmd == ".vcard":
        if not arg.strip():
            return True
        img_b = await asyncio.to_thread(make_vcard_qr, arg)
        await _send_reply(bot, msg, text="QR-визитка контакта", photo_bytes=img_b)
        return True

    if cmd == ".calc":
        if not src_txt:
            return True
        await _send_reply(bot, msg, text=safe_calc(src_txt))
        return True

    if cmd == ".pass":
        ln = int(arg.strip()) if arg.strip().isdigit() else 16
        await _send_reply(bot, msg, text=f"Пароль: <code>{html.escape(gen_password(ln))}</code>")
        return True

    if cmd == ".layout":
        if src_txt:
            await _send_reply(bot, msg, text=html.escape(convert_layout(src_txt)))
        return True

    if cmd == ".b64":
        if src_txt:
            enc = base64.b64encode(src_txt.encode("utf-8")).decode("ascii")
            await _send_reply(bot, msg, text=f"<code>{html.escape(enc)}</code>")
        return True

    if cmd == ".unb64":
        if src_txt:
            try:
                dec = base64.b64decode(src_txt.encode("ascii")).decode("utf-8", errors="replace")
                await _send_reply(bot, msg, text=html.escape(dec))
            except Exception:
                await _send_reply(bot, msg, text="Некорректный Base64.")
        return True

    if cmd == ".morse":
        if src_txt:
            await _send_reply(bot, msg, text=f"<code>{html.escape(to_morse(src_txt))}</code>")
        return True

    if cmd == ".flip":
        if src_txt:
            await _send_reply(bot, msg, text=html.escape(to_flip(src_txt)))
        return True

    if cmd == ".zalgo":
        if src_txt:
            await _send_reply(bot, msg, text=html.escape(to_zalgo(src_txt)))
        return True

    if cmd == ".count":
        if src_txt:
            words = len(src_txt.split())
            lines = len(src_txt.splitlines())
            await _send_reply(bot, msg, text=f"Символов: <b>{len(src_txt)}</b> | Слов: <b>{words}</b> | Строк: <b>{lines}</b>")
        return True

    if cmd == ".cleanurl":
        if src_txt:
            await _send_reply(bot, msg, text=f"<code>{html.escape(clean_url(src_txt))}</code>")
        return True

    if cmd == ".time":
        await _send_reply(bot, msg, text=get_timezone_time(arg or "0"))
        return True

    if cmd == ".rate":
        await _send_reply(bot, msg, text=await fetch_rate(arg))
        return True

    if cmd == ".roll":
        mx = int(arg.strip()) if arg.strip().isdigit() else 100
        mx = max(2, min(1_000_000, mx))
        await _send_reply(bot, msg, text=f"Случайное число (1-{mx}): <b>{random.randint(1, mx)}</b>")
        return True

    if cmd == ".coin":
        await _send_reply(bot, msg, text=f"Монетка: <b>{random.choice(['Орел', 'Решка'])}</b>")
        return True

    if cmd == ".choose":
        opts = [x.strip() for x in re.split(r"[,|;]", arg) if x.strip()]
        if opts:
            await _send_reply(bot, msg, text=f"Выбор: <b>{html.escape(random.choice(opts))}</b>")
        return True

    if cmd == ".timer":
        parts = arg.strip().split(maxsplit=1)
        m = re.fullmatch(r"(\d+)([sm])", parts[0].lower()) if parts else None
        if m:
            sec = min(600, int(m.group(1)) * (60 if m.group(2) == "m" else 1))
            label = parts[1] if len(parts) > 1 else "Таймер"
            kw = {"business_connection_id": msg.business_connection_id} if msg.business_connection_id else {}
            sent = await bot.send_message(msg.chat.id, f"[Таймер] <b>{html.escape(label)}</b>: {sec}с...", parse_mode="HTML", **kw)

            async def _countdown():
                await asyncio.sleep(sec)
                try:
                    await sent.edit_text(f"[Таймер завершен] <b>{html.escape(label)}</b>!", parse_mode="HTML")
                except Exception:
                    pass

            asyncio.create_task(_countdown())
        return True

    if cmd in (".q", ".quote") and r:
        author = r.from_user.full_name if r.from_user else "Unknown"
        qtext = reply_txt or "[Медиа]"
        av_bytes = None
        try:
            if r.from_user:
                photos = await bot.get_user_profile_photos(r.from_user.id, limit=1)
                if photos.total_count > 0:
                    buf = io.BytesIO()
                    await bot.download(photos.photos[0][-1], destination=buf)
                    av_bytes = buf.getvalue()
                    buf.close()
        except Exception:
            pass
        card = await asyncio.to_thread(make_quote_card, author, qtext, av_bytes)
        await _send_reply(bot, msg, photo_bytes=card)
        return True

    if cmd == ".gif":
        raw_img = await _download_reply_image(bot, msg)
        if raw_img:
            style = arg.strip().lower().split()[0] if arg.strip() else "shake"
            if style not in ("shake", "spin", "pulse", "glitch", "slide"):
                style = "shake"
            gif_b = await asyncio.to_thread(make_image_gif, raw_img, style)
            await _send_reply(bot, msg, anim_bytes=gif_b)
            return True
        if src_txt:
            style = "banner"
            txt = src_txt
            low_p = src_txt.split(maxsplit=1)
            if len(low_p) == 2 and low_p[0].lower() in ("matrix", "pulse", "banner"):
                style, txt = low_p[0].lower(), low_p[1]
            gif_b = await asyncio.to_thread(make_text_gif, txt, style)
            await _send_reply(bot, msg, anim_bytes=gif_b)
            return True
        return True

    if cmd in (".dem", ".meme", ".sticker", ".round", ".fx", ".wm", ".palette", ".ascii", ".noexif"):
        raw_img = await _download_reply_image(bot, msg)
        if not raw_img:
            return True
        if cmd == ".dem":
            parts = [p.strip() for p in (arg or "Заголовок").split("|", 1)]
            out_b = await asyncio.to_thread(make_demotivator, raw_img, parts[0], parts[1] if len(parts) > 1 else "")
            await _send_reply(bot, msg, photo_bytes=out_b)
        elif cmd == ".meme":
            out_b = await asyncio.to_thread(make_meme_caption, raw_img, arg or "Мем")
            await _send_reply(bot, msg, photo_bytes=out_b)
        elif cmd == ".sticker":
            out_b = await asyncio.to_thread(make_sticker_webp, raw_img)
            await _send_reply(bot, msg, sticker_bytes=out_b)
        elif cmd == ".round":
            out_b = await asyncio.to_thread(make_round_png, raw_img)
            await _send_reply(bot, msg, doc_bytes=out_b, doc_name="round.png")
        elif cmd == ".fx":
            fx_name = (arg.strip().lower().split()[0] if arg.strip() else "blur")
            out_b = await asyncio.to_thread(apply_fx, raw_img, fx_name)
            await _send_reply(bot, msg, photo_bytes=out_b)
        elif cmd == ".wm":
            out_b = await asyncio.to_thread(apply_fx, raw_img, "wm", arg or "XHronos")
            await _send_reply(bot, msg, photo_bytes=out_b)
        elif cmd == ".palette":
            out_b = await asyncio.to_thread(make_palette_card, raw_img)
            await _send_reply(bot, msg, photo_bytes=out_b)
        elif cmd == ".ascii":
            art = await asyncio.to_thread(make_ascii_art, raw_img)
            await _send_reply(bot, msg, text=f"<pre>{html.escape(art)}</pre>")
        elif cmd == ".noexif":
            out_b = await asyncio.to_thread(strip_exif, raw_img)
            await _send_reply(bot, msg, doc_bytes=out_b, doc_name="clean_noexif.png", text="EXIF-метаданные удалены.")
        return True

    return False