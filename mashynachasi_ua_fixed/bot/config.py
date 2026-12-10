import logging
import os

logger = logging.getLogger(__name__)


def _clean(value: str) -> str:
    """Прибирає пробіли, переноси рядків і випадкові лапки, які часто потрапляють
    у змінні середовища при копіюванні (напр. BOT_TOKEN="123:ABC")."""
    return (value or "").strip().strip("\"'").strip()


BOT_TOKEN = _clean(os.getenv("BOT_TOKEN", ""))
DATABASE_URL = _clean(os.getenv("DATABASE_URL", ""))

# Головні адміністратори (числові Telegram ID). Права перевіряються лише за ID.
_DEFAULT_ADMINS = "2008825228,1140859731"


def _parse_ids(raw: str) -> set:
    ids = set()
    for part in raw.replace(";", ",").replace(" ", "").split(","):
        if not part:
            continue
        try:
            ids.add(int(part))
        except ValueError:
            logger.warning("MAIN_ADMIN_IDS: пропущено некоректне значення %r", part)
    return ids


MAIN_ADMINS = _parse_ids(_clean(os.getenv("MAIN_ADMIN_IDS", "")) or _DEFAULT_ADMINS)

try:
    PORT = int(os.getenv("PORT", "10000"))
except ValueError:
    PORT = 10000


def validate() -> list:
    """Повертає список критичних проблем конфігурації (порожній — все гаразд)."""
    problems = []
    if not BOT_TOKEN:
        problems.append("BOT_TOKEN не задано (Render → Environment).")
    elif ":" not in BOT_TOKEN or " " in BOT_TOKEN:
        problems.append("BOT_TOKEN має неправильний формат (очікується 123456:ABC...).")
    if not DATABASE_URL:
        problems.append("DATABASE_URL не задано (використайте Internal Database URL з Render).")
    elif not DATABASE_URL.startswith(("postgres://", "postgresql://")):
        problems.append("DATABASE_URL має починатися з postgres:// або postgresql://.")
    if not MAIN_ADMINS:
        problems.append("MAIN_ADMIN_IDS порожній — не буде жодного адміністратора.")
    return problems
