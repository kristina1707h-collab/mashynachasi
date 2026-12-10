import re

from aiogram import F, Router
from aiogram.filters import Command

from .auth import IsAdmin
from .ui import kb, show

router = Router()
router.message.filter(IsAdmin())
router.callback_query.filter(IsAdmin())
ROUTES = {}
CANCEL = kb([("❌ Отмена", "a:menu")])


def route(name, keep=False):
    def d(f):
        ROUTES[name] = (f, keep)
        return f
    return d


@router.message(Command("admin"))
async def cmd_admin(m, state):
    await state.clear()
    await admin_menu(m, state)


@route("menu")
async def admin_menu(ev, state):
    text = "<b>МАШИНА ЧАСІВ</b>\n⚙️ <b>Админ-панель</b>\nУправление образовательной платформой"
    await show(ev, text, kb(
        [("📚 Уроки", "a:ls:0"), ("📂 Разделы", "a:pt:0")],
        [("📤 Загрузка", "a:up:0"), ("📝 Тесты", "a:tests:0")],
        [("👥 Ученики", "a:users:0"), ("📊 Статистика", "a:stats")],
        [("⚙️ Настройки", "a:set"), ("🔔 Уведомления", "a:notif")],
        [("💾 Резервные копии", "a:backup"), ("🛡️ Администраторы", "a:adm")],
        [("↩️ Вернуться в главное меню", "s:menu")],
    ))


@route("noop", keep=True)
async def noop(cb, state):
    await cb.answer()


@router.callback_query(F.data.startswith("a:"))
async def entry(cb, state):
    p = cb.data.split(":")
    fn, keep = ROUTES.get(p[1], (None, None))
    if not fn:
        return await cb.answer("Раздел не найден")
    if not keep:
        await state.clear()
    args = [int(x) if re.fullmatch(r"-?\d+", x) else x for x in p[2:]]
    await fn(cb, state, *args)
