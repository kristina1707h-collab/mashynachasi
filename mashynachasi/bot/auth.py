from aiogram.filters import BaseFilter

from . import db
from .config import MAIN_ADMINS


async def is_admin(uid: int) -> bool:
    if uid in MAIN_ADMINS:
        return True
    return bool(await db.qv("SELECT 1 FROM admins WHERE id=$1", uid))


async def admin_ids():
    rows = await db.q("SELECT id FROM admins")
    return sorted(MAIN_ADMINS | {r["id"] for r in rows})


class IsAdmin(BaseFilter):
    """Проверка прав при КАЖДОМ административном действии, только по числовому ID."""

    async def __call__(self, event) -> bool:
        u = getattr(event, "from_user", None)
        return bool(u) and await is_admin(u.id)
