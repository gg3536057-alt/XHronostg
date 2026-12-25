import asyncio
import base64
import hashlib
import html
import io
import logging
import re
import socket
import tarfile
import time
import zipfile
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urlparse

import aiohttp
from aiogram import Bot
from aiogram.types import Message

import database as db
from config import ABUSECH_AUTH_KEY, VT_API_KEY

openphish_urls: set[str] = set()
openphish_domains: set[str] = set()
abusech_domains: set[str] = set()
rdap_cache: dict[str, tuple[float, Optional[int], str]] = {}
geo_cache: dict[str, tuple[float, str]] = {}

BIDI_CONTROL_CHARS = {
    "\u202e", "\u202d", "\u202a", "\u202b", "\u202c",
    "\u2066", "\u2067", "\u2068", "\u2069", "\u200e", "\u200f",
}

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


def extract_urls(msg: Message) -> list[str]:
    urls = []
    text = msg.text or msg.caption or ""
    for ent in (msg.entities or msg.caption_entities or []):
        if ent.type == "url":
            urls.append(text[ent.offset : ent.offset + ent.length])
        elif ent.type == "text_link" and ent.url:
            urls.append(ent.url)
    urls.extend(re.findall(r"(?:https?://|www\.)[^\s<>\"']+", text, re.IGNORECASE))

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


def check_domain_heuristics(domain: str) -> Optional[str]:
    clean = domain.split(":")[0].lower()
    if clean.startswith("xn--") or ".xn--" in clean:
        return f"Подозрительный Punycode-домен ({clean})"
    if re.search(r"[а-яА-ЯёЁ]", clean) and re.search(r"[a-zA-Z]", clean):
        return f"Подмена букв в домене (кириллица+латиница: {clean})"
    if re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", clean):
        return f"Ссылка ведет напрямую на IP-адрес ({clean})"

    apex = get_apex_domain(clean)
    main_label = apex.split(".")[0].replace("1", "l").replace("0", "o")
    for brand, official_set in PROTECTED_BRANDS.items():
        if apex in official_set:
            continue
        if brand in clean and apex not in official_set:
            return f"Возможный фишинг под бренд {brand} ({clean})"
        if len(main_label) >= 5 and levenshtein(main_label, brand) in (1, 2):
            return f"Тайпосквоттинг (подделка под {brand}: {clean})"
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
                        rdap_cache[apex] = (now, age_days, raw_date)
                        return age_days, raw_date
    except Exception:
        pass
    rdap_cache[apex] = (now, None, "неизвестно")
    return None, "неизвестно"


async def get_geoip_info(session: aiohttp.ClientSession, ip: str) -> str:
    if ip in ("не определен", "127.0.0.1"):
        return "неизвестно"
    now = time.time()
    cached = geo_cache.get(ip)
    if cached and (now - cached[0]) < 86400:
        return cached[1]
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
                    flag_s = f" ⚠️ [{', '.join(flags)}]" if flags else ""
                    info = f"{d.get('country', '?')}, {d.get('city', '?')} | {d.get('isp', '?')}{flag_s}"
                    geo_cache[ip] = (now, info)
                    return info
    except Exception:
        pass
    return "неизвестно"


async def resolve_redirect_chain(session: aiohttp.ClientSession, url: str) -> list[str]:
    chain = [url]
    cur = url
    for _ in range(4):
        dom = urlparse(cur).netloc.lower().split(":")[0]
        if dom not in SHORTENER_DOMAINS and len(chain) > 1:
            break
        try:
            async with session.head(cur, allow_redirects=False, timeout=aiohttp.ClientTimeout(total=2.5)) as resp:
                loc = resp.headers.get("Location")
                if loc and loc.startswith("http") and loc not in chain:
                    chain.append(loc)
                    cur = loc
                else:
                    break
        except Exception:
            break
    return chain


async def check_url_threat(session: aiohttp.ClientSession, url: str, custom_domains: set[str]) -> Optional[str]:
    if any(ch in url for ch in BIDI_CONTROL_CHARS):
        return "Обнаружены скрытые Bidi/RTLO символы в ссылке!"

    raw_parsed = urlparse(url)
    if raw_parsed.username is not None or "@" in raw_parsed.netloc:
        return f"Маскировка URL через символ @ ({raw_parsed.netloc})"

    chain = await resolve_redirect_chain(session, url)
    final_url = chain[-1]
    parsed = urlparse(final_url)
    domain = (parsed.hostname or parsed.netloc.split(":")[0]).lower()

    for bad_dom in custom_domains:
        if domain == bad_dom or domain.endswith("." + bad_dom):
            return f"Домен в черном списке команды ({domain})"

    heur = check_domain_heuristics(domain)
    if heur:
        return heur

    if final_url.lower() in openphish_urls or domain in openphish_domains:
        return f"Фишинг по базе OpenPhish ({domain})"

    if domain in abusech_domains:
        return f"Вредоносный домен в URLhaus/ThreatFox ({domain})"

    for ext in DANGEROUS_EXTENSIONS:
        if parsed.path.lower().endswith(ext):
            return f"Прямая ссылка на опасный файл ({ext})"

    age_days, reg_date = await get_rdap_age_days(session, domain)
    if age_days is not None and age_days < 14:
        return f"Свежий домен ({age_days} дн., {reg_date}) — высокий риск фишинга ({domain})"

    if ABUSECH_AUTH_KEY:
        try:
            async with session.post(
                "https://urlhaus-api.abuse.ch/v1/url/",
                data={"url": final_url},
                headers={"Auth-Key": ABUSECH_AUTH_KEY},
                timeout=aiohttp.ClientTimeout(total=4),
            ) as resp:
                if resp.status == 200 and (await resp.json()).get("query_status") == "ok":
                    return f"Угроза в URLhaus API ({domain})"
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
                    if stats.get("malicious", 0) > 0 or stats.get("suspicious", 0) >= 2:
                        return f"VirusTotal детект ({stats.get('malicious', 0)} вредоносн.) — {domain}"
        except Exception:
            pass
    return None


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
    if ext in SAFE_MEDIA_OR_DOC_EXTS and head.startswith(b"PK\x03\x04"):
        return f"Скрытый ZIP/APK-архив под видом {filename}"
    return None


def inspect_office_bytes(filename: str, raw_bytes: bytes) -> tuple[Optional[str], list[str]]:
    """Сканирует .docx/.xlsx/.pptx на VBA-макросы, OLE/ActiveX и внешние .rels-ссылки."""
    if not filename.endswith(OFFICE_EXTS):
        return None, []
    extracted_urls = []
    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            for info in zf.infolist():
                low = info.filename.lower()
                if "vbaproject.bin" in low:
                    return f"Опасный Office-документ ({filename}: обнаружен VBA-макрос!)", []
                if "oleobject" in low or "activex" in low:
                    return f"Опасный Office-документ ({filename}: встроенный OLE/ActiveX-объект!)", []
                if "externallinks" in low:
                    return f"Подозрительный Office-документ ({filename}: внешняя инъекция данных!)", []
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


def inspect_archives_in_memory(filename: str, raw_bytes: bytes) -> Optional[str]:
    if filename.endswith(OFFICE_EXTS):
        return None
    if filename.endswith(".zip") or raw_bytes[:4] == b"PK\x03\x04":
        try:
            with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
                for info in zf.infolist():
                    inner = info.filename.lower()
                    if any(ch in info.filename for ch in BIDI_CONTROL_CHARS):
                        return f"RTLO-подмена имени файла внутри ZIP ({filename})"
                    if (info.flag_bits & 0x1) and db.get_bool_setting("mod_enc_zip", True):
                        return f"Зашифрованный ZIP-архив ({filename} -> {info.filename})"
                    for ext in DANGEROUS_EXTENSIONS:
                        if inner.endswith(ext):
                            return f"Опасный файл внутри ZIP ({filename} -> {info.filename})"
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
        text = raw_bytes[:200_000].decode("utf-8", errors="ignore").lower()
        for pat in ("<script", "eval(", "atob(", "window.location", "document.cookie", "onload=", "onerror=", "<form"):
            if pat in text:
                return f"Опасный HTML/SVG файл ({filename}: обнаружено «{pat}»)", []
    return None, extracted_urls


async def check_file_threat(bot: Bot, session: aiohttp.ClientSession, msg: Message, custom_domains: set[str]) -> Optional[str]:
    if not msg.document:
        return None
    raw_fname = msg.document.file_name or "unknown"
    if any(ch in raw_fname for ch in BIDI_CONTROL_CHARS):
        return f"Атака подменой имени файла через RTLO Unicode! ({raw_fname})"

    fname = raw_fname.lower()
    for ext in DANGEROUS_EXTENSIONS:
        if fname.endswith(ext):
            return f"Запрещенное расширение файла ({raw_fname})"

    if (msg.document.file_size or 0) > 20 * 1024 * 1024:
        return None

    try:
        buf = io.BytesIO()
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

        pdf_err, pdf_urls = inspect_pdf_and_web_bytes(fname, raw_data)
        if pdf_err:
            return pdf_err
        for purl in pdf_urls[:5]:
            u_err = await check_url_threat(session, purl, custom_domains)
            if u_err:
                return f"Угроза внутри ссылки в PDF ({raw_fname}): {u_err}"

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
                        return f"VirusTotal: файл вредоносный ({stats.get('malicious')} антивирусов)!"
    except Exception as e:
        logging.warning(f"Ошибка анализа файла: {e}")
    return None


def check_text_scam_and_stopwords(msg: Message, custom_domains: set[str]) -> list[str]:
    findings = []
    raw_text = msg.text or msg.caption or ""
    if any(ch in raw_text for ch in BIDI_CONTROL_CHARS):
        findings.append("В тексте обнаружены скрытые RTLO/Bidi-символы подмены")

    text_lower = raw_text.lower()
    if text_lower:
        for _, word in db.get_stop_words():
            if word in text_lower:
                findings.append(f"Сработало стоп-слово: «{word}»")
        if "t.me/" in text_lower or "tg://" in text_lower:
            for kw in TG_SCAM_KEYWORDS:
                if kw in text_lower:
                    findings.append(f"Telegram-скам (ссылка + «{kw}»)")
                    break
        if db.get_bool_setting("mod_crypto_guard", True):
            for pat in CRYPTO_DRAINER_MARKERS:
                if pat in text_lower:
                    findings.append(f"Крипто-скам паттерн: «{pat}»")
                    break

    # Проверка источника пересылки (Forward Scan)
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
        try:
            ip = socket.gethostbyname(domain)
        except Exception:
            ip = "не определен"

        geo_info = await get_geoip_info(session, ip)
        age_days, reg_date = await get_rdap_age_days(session, domain)
        threat = await check_url_threat(session, final_url, custom_domains)

    age_str = f"{age_days} дн. ({reg_date})" if age_days is not None else "неизвестен"
    status = f"🚨 <b>УГРОЗА:</b> {html.escape(threat)}" if threat else "✅ <b>Угроз в базах не найдено</b>"
    hops = " → ".join(html.escape(c) for c in chain)
    return (
        f"🔎 <b>OSINT-отчет XHronos:</b>\n\n"
        f"• Домен: <code>{html.escape(domain)}</code>\n"
        f"• IP-адрес: <code>{ip}</code>\n"
        f"• GeoIP / Провайдер: <b>{html.escape(geo_info)}</b>\n"
        f"• Возраст домена (RDAP): <b>{age_str}</b>\n"
        f"• Цепочка переходов ({len(chain)}): {hops}\n"
        f"• Вердикт: {status}"
    )