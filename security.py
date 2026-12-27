import asyncio
import base64
import hashlib
import html
import io
import logging
import re
import ssl
import tarfile
import time
import zipfile
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

import aiohttp
from aiogram import Bot
from aiogram.types import Message

import config
import database as db
from config import ABUSECH_AUTH_KEY, VT_API_KEY

openphish_urls: set[str] = set()
openphish_domains: set[str] = set()
abusech_domains: set[str] = set()
rdap_cache: dict[str, tuple[float, Optional[int], str]] = {}
geo_cache: dict[str, tuple[float, str, bool]] = {}

BIDI_CONTROL_CHARS = {
    "\u202e", "\u202d", "\u202a", "\u202b", "\u202c",
    "\u2066", "\u2067", "\u2068", "\u2069", "\u200e", "\u200f",
}

ZERO_WIDTH_CHARS = re.compile(r"[\u200b\u200c\u200d\ufeff\u00ad\u2060\u180e]")

CYR_TO_LAT = str.maketrans({
    "а": "a", "е": "e", "ё": "e", "о": "o", "р": "p", "с": "c",
    "у": "y", "х": "x", "к": "k", "м": "m", "т": "t", "в": "b",
    "н": "h", "і": "i", "ї": "i",
})

TRACKING_PARAMS = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "fbclid", "yclid", "gclid", "si"}

DANGEROUS_EXTENSIONS = {
    ".exe", ".bat", ".cmd", ".scr", ".vbs", ".vbe", ".js", ".jse",
    ".ps1", ".apk", ".msi", ".iso", ".img", ".lnk", ".hta", ".com",
    ".pif", ".reg", ".dll", ".jar", ".wsf", ".cpl", ".docm", ".xlsm", ".pptm",
}

SHORTENER_DOMAINS = {
    "bit.ly", "clck.ru", "tinyurl.com", "t.co", "goo.gl", "cutt.ly",
    "is.gd", "v.gd", "rb.gy", "shorturl.at", "vk.cc", "cli.co", "rebrand.ly",
}

SAFE_MEDIA_OR_DOC_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".pdf", ".txt", ".mp3", ".mp4", ".ogg"}
OFFICE_EXTS = (".docx", ".xlsx", ".pptx", ".docm", ".xlsm", ".pptm", ".odt")
SAFE_XML_DOMAINS = {"schemas.openxmlformats.org", "schemas.microsoft.com", "www.w3.org", "purl.org"}

TG_SCAM_KEYWORDS = (
    "airdrop", "wallet connect", "seed phrase", "claim prize", "free telegram premium",
    "telegram gift", "verify your account", "support_tg", "tg_support",
)

CRYPTO_DRAINER_MARKERS = (
    "seed phrase", "recovery phrase", "сид фраз", "фраза восстановления",
    "private key", "приватный ключ", "connect wallet", "approve usdt", "wallet drainer",
)

PROTECTED_BRANDS = {
    "telegram": {"telegram.org", "t.me", "telegram.me"},
    "fragment": {"fragment.com"},
    "binance": {"binance.com", "binance.me"},
    "bybit": {"bybit.com"},
    "okx": {"okx.com"},
    "coinbase": {"coinbase.com"},
    "tonkeeper": {"tonkeeper.com"},
    "metamask": {"metamask.io"},
    "steamcommunity": {"steamcommunity.com"},
    "steampowered": {"steampowered.com"},
    "sberbank": {"sberbank.ru"},
    "tbank": {"tbank.ru"},
    "gosuslugi": {"gosuslugi.ru"},
    "paypal": {"paypal.com"},
}

TWO_PART_TLDS = {"co.uk", "org.uk", "com.ua", "com.ru", "net.ru", "org.ru", "co.jp", "com.br"}


def clear_runtime_caches():
    rdap_cache.clear()
    geo_cache.clear()


async def update_threat_feeds():
    global openphish_urls, openphish_domains, abusech_domains
    async with aiohttp.ClientSession() as session:
        try:
            async with session.get("https://openphish.com/feed.txt", timeout=aiohttp.ClientTimeout(total=15)) as resp:
                if resp.status == 200:
                    text = await resp.text()
                    urls, domains = set(), set()
                    for line in text.splitlines():
                        line = line.strip()
                        if line.startswith("http"):
                            urls.add(line.lower())
                            p = urlparse(line)
                            if p.netloc:
                                domains.add(p.netloc.lower().split(":")[0])
                    openphish_urls, openphish_domains = urls, domains
                    logging.info(f"OpenPhish обновлен: {len(openphish_urls)} URL / {len(openphish_domains)} доменов.")
        except Exception as e:
            logging.warning(f"Ошибка OpenPhish: {e}")

        if ABUSECH_AUTH_KEY:
            new_abuse = set()
            for furl in (
                f"https://urlhaus-api.abuse.ch/v2/files/exports/{ABUSECH_AUTH_KEY}/hostfile.txt",
                f"https://threatfox-api.abuse.ch/v2/files/exports/{ABUSECH_AUTH_KEY}/hostfile.txt",
            ):
                try:
                    async with session.get(furl, timeout=aiohttp.ClientTimeout(total=20)) as resp:
                        if resp.status == 200:
                            for line in (await resp.text()).splitlines():
                                line = line.strip()
                                if line and not line.startswith("#"):
                                    dom = line.split()[-1].lower()
                                    if dom and dom != "localhost":
                                        new_abuse.add(dom)
                except Exception as e:
                    logging.warning(f"Ошибка abuse.ch фида: {e}")
            if new_abuse:
                abusech_domains = new_abuse
                logging.info(f"Abuse.ch фид обновлен: {len(abusech_domains)} доменов.")


async def feed_updater_loop():
    while True:
        await update_threat_feeds()
        await asyncio.sleep(6 * 3600)


def normalize_obfuscated_text(text: str) -> str:
    cleaned = ZERO_WIDTH_CHARS.sub("", text).lower()
    cleaned = cleaned.replace("[.]", ".").replace("(.)", ".").replace("[dot]", ".")
    cleaned = cleaned.replace("hxxps://", "https://").replace("hxxp://", "http://")
    return cleaned


def strip_tracking_params(url: str) -> str:
    try:
        p = urlparse(url)
        if not p.query:
            return url
        q = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if k.lower() not in TRACKING_PARAMS]
        return urlunparse((p.scheme, p.netloc, p.path, p.params, urlencode(q), p.fragment))
    except Exception:
        return url


def extract_urls(msg: Message) -> list[str]:
    urls = []
    raw_text = msg.text or msg.caption or ""
    norm_text = normalize_obfuscated_text(raw_text)
    for ent in (msg.entities or msg.caption_entities or []):
        if ent.type == "url":
            urls.append(raw_text[ent.offset : ent.offset + ent.length])
        elif ent.type == "text_link" and ent.url:
            urls.append(ent.url)
    for src in (raw_text, norm_text):
        urls.extend(re.findall(r"(?:https?://|www\.)[^\s<>\"']+", src, re.IGNORECASE))

    normalized = []
    for u in urls:
        u = u.strip().rstrip(".,;!?)")
        if not u.lower().startswith(("http://", "https://")):
            u = "http://" + u
        if u not in normalized:
            normalized.append(u)
    return normalized


def has_links_or_files(msg: Message) -> bool:
    return bool(msg.document or extract_urls(msg))


def levenshtein(s1: str, s2: str) -> int:
    if len(s1) < len(s2):
        return levenshtein(s2, s1)
    if not s2:
        return len(s1)
    prev = list(range(len(s2) + 1))
    for i, c1 in enumerate(s1):
        curr = [i + 1]
        for j, c2 in enumerate(s2):
            curr.append(min(prev[j + 1] + 1, curr[j] + 1, prev[j] + (c1 != c2)))
        prev = curr
    return prev[-1]


def get_apex_domain(domain: str) -> str:
    clean = domain.split(":")[0].lower().strip(".")
    parts = clean.split(".")
    if len(parts) <= 2:
        return clean
    if ".".join(parts[-2:]) in TWO_PART_TLDS:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def decode_idn(domain: str) -> str:
    try:
        return domain.encode("ascii").decode("idna")
    except Exception:
        return domain


def normalize_homoglyphs(label: str) -> str:
    s = label.lower().translate(CYR_TO_LAT)
    return s.replace("1", "l").replace("0", "o").replace("3", "e").replace("rn", "m").replace("vv", "w")


def check_domain_heuristics(domain: str) -> Optional[str]:
    clean = domain.split(":")[0].lower()
    decoded = decode_idn(clean)
    if clean.startswith("xn--") or ".xn--" in clean:
        return f"Подозрительный Punycode-домен ({clean} -> {decoded})"
    if re.search(r"[а-яА-ЯёЁ]", decoded) and re.search(r"[a-zA-Z]", decoded):
        return f"Подмена букв в домене (кириллица+латиница: {decoded})"
    if re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", clean):
        return f"Ссылка ведет напрямую на IP-адрес ({clean})"

    apex = get_apex_domain(decoded)
    main_label = normalize_homoglyphs(apex.split(".")[0])
    for brand, official_set in PROTECTED_BRANDS.items():
        if apex in official_set:
            continue
        if brand in main_label and apex not in official_set:
            return f"Возможный фишинг под бренд {brand} ({decoded})"
        if len(main_label) >= 5 and levenshtein(main_label, brand) in (1, 2):
            return f"Тайпосквоттинг (подделка под {brand}: {decoded})"
    return None


async def get_rdap_age_days(session: aiohttp.ClientSession, domain: str) -> tuple[Optional[int], str]:
    apex = get_apex_domain(domain)
    now = time.time()
    cached = rdap_cache.get(apex)
    if cached and (now - cached[0]) < 86400:
        return cached[1], cached[2]

    try:
        async with session.get(f"https://rdap.org/domain/{apex}", timeout=aiohttp.ClientTimeout(total=2.5)) as resp:
            if resp.status == 200:
                data = await resp.json()
                for ev in data.get("events", []):
                    if ev.get("eventAction") == "registration":
                        raw_date = ev.get("eventDate", "")[:10]
                        dt = datetime.strptime(raw_date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
                        age_days = (datetime.now(timezone.utc) - dt).days
                        if len(rdap_cache) > 500:
                            rdap_cache.clear()
                        rdap_cache[apex] = (now, age_days, raw_date)
                        return age_days, raw_date
    except Exception:
        pass
    rdap_cache[apex] = (now, None, "неизвестно")
    return None, "неизвестно"


async def get_geoip_info(session: aiohttp.ClientSession, ip: str) -> tuple[str, bool]:
    if ip in ("не определен", "127.0.0.1"):
        return "неизвестно", False
    now = time.time()
    cached = geo_cache.get(ip)
    if cached and (now - cached[0]) < 86400:
        return cached[1], cached[2]
    try:
        url = f"http://ip-api.com/json/{ip}?fields=status,country,city,isp,hosting,proxy"
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=2.0)) as resp:
            if resp.status == 200:
                d = await resp.json()
                if d.get("status") == "success":
                    flags = []
                    if d.get("hosting"):
                        flags.append("VPS/Hosting")
                    if d.get("proxy"):
                        flags.append("VPN/Proxy")
                    is_risky = bool(flags)
                    flag_s = f" [!] [{', '.join(flags)}]" if flags else ""
                    info = f"{d.get('country', '?')}, {d.get('city', '?')} | {d.get('isp', '?')}{flag_s}"
                    if len(geo_cache) > 500:
                        geo_cache.clear()
                    geo_cache[ip] = (now, info, is_risky)
                    return info, is_risky
    except Exception:
        pass
    return "неизвестно", False


async def get_ssl_cert_info(domain: str) -> str:
    clean = domain.split(":")[0].lower()
    if not clean or re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", clean):
        return "нет (IP-адрес)"
    try:
        ctx = ssl.create_default_context()
        _, writer = await asyncio.wait_for(asyncio.open_connection(clean, 443, ssl=ctx), timeout=2.5)
        ssl_obj = writer.get_extra_info("ssl_object")
        cert = ssl_obj.getpeercert() if ssl_obj else {}
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
        if not cert:
            return "не удалось прочитать"
        issuer_parts = dict(x[0] for x in cert.get("issuer", []))
        org = issuer_parts.get("organizationName") or issuer_parts.get("commonName") or "Unknown CA"
        exp = cert.get("notAfter", "?")
        return f"{org} (до {exp})"
    except ssl.SSLCertVerificationError:
        return "[!] Невалидный или самоподписанный SSL"
    except Exception:
        return "HTTPS недоступен / таймаут"


async def fetch_page_preview(session: aiohttp.ClientSession, url: str) -> tuple[str, bool]:
    """Безопасная песочница: читает до 16 КБ HTML для получения Title и проверки формы пароля."""
    try:
        async with session.get(url, allow_redirects=True, timeout=aiohttp.ClientTimeout(total=3.0)) as resp:
            ctype = resp.headers.get("Content-Type", "").lower()
            if resp.status != 200 or "text/html" not in ctype:
                return f"HTTP {resp.status} ({ctype.split(';')[0] or 'binary'})", False
            raw = (await resp.content.read(16384)).decode("utf-8", errors="ignore")
            m = re.search(r"<title[^>]*>(.*?)</title>", raw, re.IGNORECASE | re.DOTALL)
            title = re.sub(r"\s+", " ", m.group(1)).strip()[:90] if m else "без заголовка"
            has_pass = bool(re.search(r'<input[^>]+type=["\']?password', raw, re.IGNORECASE))
            return title, has_pass
    except Exception:
        return "страница недоступна", False


async def resolve_redirect_chain(session: aiohttp.ClientSession, url: str) -> list[str]:
    chain = [url]
    cur = url
    for _ in range(4):
        try:
            async with session.get(cur, allow_redirects=False, timeout=aiohttp.ClientTimeout(total=2.5)) as resp:
                loc = resp.headers.get("Location")
                if resp.status in (301, 302, 303, 307, 308) and loc:
                    nxt = urljoin(cur, loc)
                    if nxt.startswith(("http://", "https://", "tg://")) and nxt not in chain:
                        chain.append(nxt)
                        if nxt.startswith("tg://"):
                            break
                        cur = nxt
                        continue
                ctype = resp.headers.get("Content-Type", "").lower()
                if resp.status == 200 and "text/html" in ctype:
                    chunk = (await resp.content.read(16384)).decode("utf-8", errors="ignore")
                    m = re.search(r'<meta[^>]+http-equiv=["\']refresh["\'][^>]+url=([^"\'>\s]+)', chunk, re.IGNORECASE)
                    if m:
                        nxt = urljoin(cur, m.group(1).strip("'\""))
                        if nxt not in chain:
                            chain.append(nxt)
                            cur = nxt
                            continue
                break
        except Exception:
            break
    return chain


async def assess_url_threat(session: aiohttp.ClientSession, url: str, custom_domains: set[str]) -> tuple[int, Optional[str]]:
    if any(ch in url for ch in BIDI_CONTROL_CHARS):
        return 95, "Обнаружены скрытые Bidi/RTLO символы в ссылке"

    raw_parsed = urlparse(url)
    if raw_parsed.username is not None or "@" in raw_parsed.netloc:
        return 90, f"Маскировка URL через символ @ ({raw_parsed.netloc})"

    chain = await resolve_redirect_chain(session, url)
    final_url = strip_tracking_params(chain[-1])
    if final_url.lower().startswith("tg://"):
        return 60, f"Скрытый редирект в Telegram-протокол ({final_url[:80]})"

    parsed = urlparse(final_url)
    domain = (parsed.hostname or parsed.netloc.split(":")[0]).lower()

    for bad_dom in custom_domains:
        if domain == bad_dom or domain.endswith("." + bad_dom):
            return 100, f"Домен в черном списке команды ({domain})"

    heur = check_domain_heuristics(domain)
    if heur:
        return 85, heur

    if chain[-1].lower() in openphish_urls or final_url.lower() in openphish_urls or domain in openphish_domains:
        return 100, f"Фишинг по базе OpenPhish ({domain})"

    if domain in abusech_domains:
        return 100, f"Вредоносный домен в URLhaus/ThreatFox ({domain})"

    for ext in DANGEROUS_EXTENSIONS:
        if parsed.path.lower().endswith(ext):
            return 90, f"Прямая ссылка на опасный файл ({ext})"

    risk_score = 0
    reasons = []
    if len(chain) >= 3 or urlparse(url).netloc.lower().split(":")[0] in SHORTENER_DOMAINS:
        risk_score += 15
        reasons.append(f"редирект ({len(chain)} хопа)")

    age_days, reg_date = await get_rdap_age_days(session, domain)
    if age_days is not None:
        if age_days < 14:
            risk_score += 55
            reasons.append(f"свежий домен {age_days} дн. ({reg_date})")
        elif age_days < 30:
            risk_score += 25
            reasons.append(f"молодой домен {age_days} дн.")

    if ABUSECH_AUTH_KEY:
        try:
            async with session.post(
                "https://urlhaus-api.abuse.ch/v1/url/",
                data={"url": final_url},
                headers={"Auth-Key": ABUSECH_AUTH_KEY},
                timeout=aiohttp.ClientTimeout(total=4),
            ) as resp:
                if resp.status == 200 and (await resp.json()).get("query_status") == "ok":
                    return 100, f"Угроза в URLhaus API ({domain})"
        except Exception:
            pass

    if VT_API_KEY:
        try:
            url_id = base64.urlsafe_b64encode(final_url.encode()).decode().strip("=")
            async with session.get(
                f"https://www.virustotal.com/api/v3/urls/{url_id}",
                headers={"x-apikey": VT_API_KEY},
                timeout=aiohttp.ClientTimeout(total=5),
            ) as resp:
                if resp.status == 200:
                    stats = (await resp.json()).get("data", {}).get("attributes", {}).get("last_analysis_stats", {})
                    mal = stats.get("malicious", 0)
                    sus = stats.get("suspicious", 0)
                    if mal > 0 or sus >= 2:
                        return 100, f"VirusTotal детект ({mal} вредоносн.) - {domain}"
        except Exception:
            pass

    if risk_score >= 50:
        return min(100, risk_score), f"Высокий риск ({min(100, risk_score)}/100): {', '.join(reasons)} ({domain})"
    if reasons:
        return risk_score, f"Подозрительно ({risk_score}/100): {', '.join(reasons)}"
    return 0, None


async def check_url_threat(session: aiohttp.ClientSession, url: str, custom_domains: set[str]) -> Optional[str]:
    score, reason = await assess_url_threat(session, url, custom_domains)
    return reason if score >= 50 else None


def inspect_magic_bytes(filename: str, raw_bytes: bytes) -> Optional[str]:
    if not raw_bytes:
        return None
    head = raw_bytes[:16]
    ext = "." + filename.lower().rsplit(".", 1)[-1] if "." in filename else ""
    if head.startswith(b"MZ"):
        return f"Маскировка Windows-программы (MZ) под {filename}"
    if head.startswith(b"\x7fELF"):
        return f"Маскировка Linux-бинарника (ELF) под {filename}"
    if head.startswith((b"\xca\xfe\xba\xbe", b"\xcf\xfa\xed\xfe")):
        return f"Маскировка macOS-программы под {filename}"
    if head.startswith((b"#!/bin/", b"#!/usr/")):
        return f"Маскировка shell-скрипта под {filename}"
    if head.startswith(b"\x4c\x00\x00\x00\x01\x14\x02\x00"):
        return f"Маскировка Windows-ярлыка (.lnk) под {filename}"
    if ext in SAFE_MEDIA_OR_DOC_EXTS and head.startswith((b"PK\x03\x04", b"Rar!\x1a\x07", b"7z\xbc\xaf\x27\x1c")):
        return f"Скрытый архив/APK под видом {filename}"
    return None


def inspect_office_bytes(filename: str, raw_bytes: bytes) -> tuple[Optional[str], list[str]]:
    if not filename.endswith(OFFICE_EXTS):
        return None, []
    extracted_urls = []
    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            if sum(i.file_size for i in zf.infolist()) > config.MAX_ZIP_UNCOMPRESSED:
                return f"Аномальный размер распаковки Office-файла ({filename})", []
            for info in zf.infolist():
                low = info.filename.lower()
                if "vbaproject.bin" in low:
                    return f"Опасный Office-документ ({filename}: обнаружен VBA-макрос)", []
                if "oleobject" in low or "activex" in low:
                    return f"Опасный Office-документ ({filename}: встроенный OLE/ActiveX-объект)", []
                if "externallinks" in low:
                    return f"Подозрительный Office-документ ({filename}: внешняя инъекция данных)", []
                if low.endswith(".rels"):
                    xml_data = zf.read(info.filename).decode("utf-8", errors="ignore")
                    for target in re.findall(r'Target=["\'](https?://[^"\']+)["\']', xml_data, re.IGNORECASE):
                        dom = urlparse(target).netloc.lower().split(":")[0]
                        if dom not in SAFE_XML_DOMAINS:
                            extracted_urls.append(target)
    except zipfile.BadZipFile:
        pass
    except Exception as e:
        logging.warning(f"Ошибка сканера Office: {e}")
    return None, extracted_urls


def inspect_archives_in_memory(filename: str, raw_bytes: bytes, depth: int = 0) -> Optional[str]:
    if filename.endswith(OFFICE_EXTS) or depth > 2:
        return None
    if filename.endswith(".zip") or raw_bytes[:4] == b"PK\x03\x04":
        try:
            with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
                total_uncompressed = sum(i.file_size for i in zf.infolist())
                if total_uncompressed > config.MAX_ZIP_UNCOMPRESSED:
                    return f"Потенциальная ZIP-бомба ({filename}: {total_uncompressed // (1024 * 1024)} МБ)"
                for info in zf.infolist():
                    inner = info.filename.lower()
                    if any(ch in info.filename for ch in BIDI_CONTROL_CHARS):
                        return f"RTLO-подмена имени файла внутри ZIP ({filename})"
                    if (info.flag_bits & 0x1) and db.get_bool_setting("mod_enc_zip", True):
                        return f"Зашифрованный ZIP-архив ({filename} -> {info.filename})"
                    for ext in DANGEROUS_EXTENSIONS:
                        if inner.endswith(ext):
                            return f"Опасный файл внутри ZIP ({filename} -> {info.filename})"
                    if inner.endswith(".zip") and info.file_size <= 4 * 1024 * 1024 and depth < 2:
                        nested_err = inspect_archives_in_memory(inner, zf.read(info.filename), depth + 1)
                        if nested_err:
                            return nested_err
        except zipfile.BadZipFile:
            pass
    elif filename.endswith((".tar", ".tar.gz", ".tgz")):
        try:
            with tarfile.open(fileobj=io.BytesIO(raw_bytes)) as tf:
                for member in tf.getmembers():
                    for ext in DANGEROUS_EXTENSIONS:
                        if member.name.lower().endswith(ext):
                            return f"Опасный файл внутри TAR ({filename} -> {member.name})"
        except Exception:
            pass
    return None


def inspect_pdf_and_web_bytes(filename: str, raw_bytes: bytes) -> tuple[Optional[str], list[str]]:
    extracted_urls = []
    if filename.endswith(".pdf") or raw_bytes[:4] == b"%PDF":
        for sig in (b"/JavaScript", b"/JS ", b"/Launch", b"/OpenAction", b"/EmbeddedFile"):
            if sig in raw_bytes:
                return f"Подозрительный PDF ({filename}: активный элемент {sig.decode(errors='ignore')})", []
        for match in re.findall(rb"/URI\s*\((https?://[^)]+)\)", raw_bytes):
            extracted_urls.append(match.decode("utf-8", errors="ignore"))

    elif filename.endswith((".html", ".htm", ".svg")):
        text = raw_bytes[:150_000].decode("utf-8", errors="ignore").lower()
        for pat in ("<script", "eval(", "atob(", "window.location", "document.cookie", "onload=", "onerror=", "<form", "data:text/html;base64", "javascript:"):
            if pat in text:
                return f"Опасный HTML/SVG файл ({filename}: обнаружено '{pat}')", []
        for match in re.findall(r'(?:href|xlink:href)=["\'](https?://[^"\']+)["\']', text):
            extracted_urls.append(match)

    elif filename.endswith(".url"):
        text = raw_bytes[:20_000].decode("utf-8", errors="ignore")
        for match in re.findall(r"URL\s*=\s*(https?://[^\r\n]+)", text, re.IGNORECASE):
            extracted_urls.append(match.strip())
    return None, extracted_urls


async def check_file_threat(bot: Bot, session: aiohttp.ClientSession, msg: Message, custom_domains: set[str]) -> Optional[str]:
    if not msg.document:
        return None
    raw_fname = msg.document.file_name or "unknown"
    if any(ch in raw_fname for ch in BIDI_CONTROL_CHARS):
        return f"Атака подменой имени файла через RTLO Unicode ({raw_fname})"

    fname = raw_fname.lower()
    for ext in DANGEROUS_EXTENSIONS:
        if fname.endswith(ext):
            return f"Запрещенное расширение файла ({raw_fname})"

    if (msg.document.file_size or 0) > config.MAX_FILE_SCAN_BYTES:
        return None

    buf = io.BytesIO()
    try:
        await bot.download(msg.document, destination=buf)
        raw_data = buf.getvalue()

        for check_fn in (inspect_magic_bytes, inspect_archives_in_memory):
            err = check_fn(fname, raw_data)
            if err:
                return err

        off_err, off_urls = inspect_office_bytes(fname, raw_data)
        if off_err:
            return off_err
        for ourl in off_urls[:5]:
            u_err = await check_url_threat(session, ourl, custom_domains)
            if u_err:
                return f"Внешняя угроза в Office-документе ({raw_fname}): {u_err}"

        web_err, web_urls = inspect_pdf_and_web_bytes(fname, raw_data)
        if web_err:
            return web_err
        for wurl in web_urls[:5]:
            u_err = await check_url_threat(session, wurl, custom_domains)
            if u_err:
                return f"Угроза внутри ссылки в файле ({raw_fname}): {u_err}"

        sha256 = hashlib.sha256(raw_data).hexdigest()
        if ABUSECH_AUTH_KEY:
            async with session.post(
                "https://mb-api.abuse.ch/api/v1/",
                data={"query": "get_info", "hash": sha256},
                headers={"Auth-Key": ABUSECH_AUTH_KEY},
                timeout=aiohttp.ClientTimeout(total=5),
            ) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    if data.get("query_status") == "ok":
                        sig = data.get("data", [{}])[0].get("signature", "Malware")
                        return f"Вирус в MalwareBazaar ({sig}, SHA256: {sha256[:12]}...)"

        if VT_API_KEY:
            async with session.get(
                f"https://www.virustotal.com/api/v3/files/{sha256}",
                headers={"x-apikey": VT_API_KEY},
                timeout=aiohttp.ClientTimeout(total=5),
            ) as resp:
                if resp.status == 200:
                    stats = (await resp.json()).get("data", {}).get("attributes", {}).get("last_analysis_stats", {})
                    if stats.get("malicious", 0) > 0:
                        return f"VirusTotal: файл вредоносный ({stats.get('malicious')} антивирусов)"
    except Exception as e:
        logging.warning(f"Ошибка анализа файла: {e}")
    finally:
        buf.close()
    return None


def check_dox_markers(raw_text: str) -> list[str]:
    if not raw_text:
        return []
    low = normalize_obfuscated_text(raw_text)
    hits = []
    for _, marker in db.get_dox_markers():
        if marker and marker in low:
            hits.append(f"Упомянут личный анти-докс маркер ({marker[:4]}***)")
    return hits


def check_text_scam_and_stopwords(msg: Message, custom_domains: set[str]) -> list[str]:
    findings = []
    raw_text = msg.text or msg.caption or ""
    if any(ch in raw_text for ch in BIDI_CONTROL_CHARS):
        findings.append("В тексте обнаружены скрытые RTLO/Bidi-символы подмены")

    findings.extend(check_dox_markers(raw_text))

    norm_lower = normalize_obfuscated_text(raw_text)
    lat_folded = norm_lower.translate(CYR_TO_LAT)
    variants = (raw_text.lower(), norm_lower, lat_folded)

    if raw_text:
        for _, word in db.get_stop_words():
            w_norm = normalize_obfuscated_text(word)
            if any(w_norm in v for v in variants[:2]):
                findings.append(f"Сработало стоп-слово: '{word}'")
        if "t.me/" in norm_lower or "tg://" in norm_lower:
            for kw in TG_SCAM_KEYWORDS:
                if kw in norm_lower or kw in lat_folded:
                    findings.append(f"Telegram-скам (ссылка + '{kw}')")
                    break
        if db.get_bool_setting("mod_crypto_guard", True):
            for pat in CRYPTO_DRAINER_MARKERS:
                if pat in norm_lower or pat in lat_folded:
                    findings.append(f"Крипто-скам паттерн: '{pat}'")
                    break

    fwd = msg.forward_origin
    if fwd:
        fwd_chat = getattr(fwd, "chat", None)
        fwd_uname = (getattr(fwd_chat, "username", None) or "").lower()
        if fwd_uname and (fwd_uname in custom_domains or f"t.me/{fwd_uname}" in custom_domains):
            findings.append(f"Пересылка из канала в ЧС (@{fwd_uname})")

    return findings


async def inspect_message_security(bot: Bot, msg: Message) -> list[str]:
    custom_domains = {d for _, d in db.get_blacklist_domains()}
    threats = check_text_scam_and_stopwords(msg, custom_domains)
    urls = extract_urls(msg)

    async with aiohttp.ClientSession() as session:
        for url in urls[:5]:
            res = await check_url_threat(session, url, custom_domains)
            if res:
                threats.append(res)
        f_res = await check_file_threat(bot, session, msg, custom_domains)
        if f_res:
            threats.append(f_res)
    return threats


async def full_osint_scan(target: str) -> str:
    url = target.strip()
    if not url.lower().startswith(("http://", "https://")):
        url = "http://" + url
    custom_domains = {d for _, d in db.get_blacklist_domains()}

    async with aiohttp.ClientSession() as session:
        chain = await resolve_redirect_chain(session, url)
        final_url = chain[-1]
        parsed = urlparse(final_url)
        domain = (parsed.hostname or parsed.netloc.split(":")[0]).lower()
        decoded_domain = decode_idn(domain)

        try:
            loop = asyncio.get_running_loop()
            infos = await loop.getaddrinfo(domain, None)
            ip = infos[0][4][0] if infos else "не определен"
        except Exception:
            ip = "не определен"

        geo_info, is_risky_infra = await get_geoip_info(session, ip)
        age_days, reg_date = await get_rdap_age_days(session, domain)
        ssl_info = await get_ssl_cert_info(domain)
        page_title, has_pass_form = await fetch_page_preview(session, final_url)
        score, reason = await assess_url_threat(session, final_url, custom_domains)

    if is_risky_infra and score < 100:
        score = min(100, score + 20)
    if has_pass_form and score < 100:
        score = min(100, score + 20)

    age_str = f"{age_days} дн. ({reg_date})" if age_days is not None else "неизвестен"
    if score >= 50:
        status = f"[!] <b>УГРОЗА (Риск {score}/100):</b> {html.escape(reason or 'опасный ресурс')}"
    elif score >= 20:
        status = f"[?] <b>ПОДОЗРИТЕЛЬНО (Риск {score}/100):</b> {html.escape(reason or 'VPS/VPN, форма пароля или молодой домен')}"
    else:
        status = "[OK] <b>Угроз в базах не найдено (Риск 0/100)</b>"

    dom_display = f"{domain} ({decoded_domain})" if decoded_domain != domain else domain
    hops = " -> ".join(html.escape(c) for c in chain)
    pass_note = " [!] Есть форма ввода пароля" if has_pass_form else ""
    return (
        f"<b>OSINT-отчет XHronos:</b>\n\n"
        f"- Домен: <code>{html.escape(dom_display)}</code>\n"
        f"- Заголовок (Preview): <b>{html.escape(page_title)}</b>{pass_note}\n"
        f"- IP-адрес: <code>{ip}</code>\n"
        f"- GeoIP / Провайдер: <b>{html.escape(geo_info)}</b>\n"
        f"- SSL-сертификат: <b>{html.escape(ssl_info)}</b>\n"
        f"- Возраст домена (RDAP): <b>{age_str}</b>\n"
        f"- Цепочка переходов ({len(chain)}): {hops}\n"
        f"- Вердикт: {status}"
    )