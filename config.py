import os
from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.getenv("DATA_DIR") or ("/app/data" if os.path.isdir("/app/data") else ".")
os.makedirs(DATA_DIR, exist_ok=True)

# Ищем .env в отдельной папке secret/, на постоянном диске Bothost или в корне
ENV_CANDIDATES = [
    os.path.join(BASE_DIR, "secret", ".env"),
    os.path.join(DATA_DIR, "secret", ".env"),
    os.path.join(DATA_DIR, ".env"),
    os.path.join(BASE_DIR, ".env"),
]
for env_path in ENV_CANDIDATES:
    if os.path.isfile(env_path):
        load_dotenv(env_path)
        break


def _read_secret_file(filename: str) -> str:
    for folder in (os.path.join(BASE_DIR, "secret"), os.path.join(DATA_DIR, "secret")):
        path = os.path.join(folder, filename)
        if os.path.isfile(path):
            with open(path, "r", encoding="utf-8") as f:
                return f.read().strip()
    return ""


VERSION = "v3.1"

BOT_TOKEN = (os.getenv("BOT_TOKEN") or _read_secret_file("token.txt")).strip()
OWNER_ID = int((os.getenv("OWNER_ID") or _read_secret_file("owner_id.txt") or "0").strip())
LOG_CHANNEL_ID = int((os.getenv("LOG_CHANNEL_ID") or _read_secret_file("log_channel.txt") or "0").strip() or "0")

VT_API_KEY = (os.getenv("VT_API_KEY") or _read_secret_file("vt_key.txt")).strip()
ABUSECH_AUTH_KEY = (os.getenv("ABUSECH_AUTH_KEY") or _read_secret_file("abusech_key.txt")).strip()

DEFAULT_OFFLINE_TIMEOUT = int(os.getenv("OFFLINE_TIMEOUT", "180"))
DEFAULT_MIN_MSG1_TIME = float(os.getenv("MIN_MSG1_TIME", "2.5"))
DEFAULT_MSG2_DISPLAY_TIME = float(os.getenv("MSG2_DISPLAY_TIME", "4.0"))
DEFAULT_COOLDOWN_SECONDS = int(os.getenv("COOLDOWN_SECONDS", "90"))
FLOOD_LIMIT = int(os.getenv("FLOOD_LIMIT", "6"))

DB_PATH = os.path.join(DATA_DIR, "xhronos_v24.db")