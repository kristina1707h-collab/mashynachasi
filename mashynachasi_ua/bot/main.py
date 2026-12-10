import asyncio
import logging

from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    BotCommand, BotCommandScopeAllChatAdministrators, BotCommandScopeAllGroupChats,
    BotCommandScopeAllPrivateChats, BotCommandScopeChat, BotCommandScopeDefault, ErrorEvent,
    MenuButtonCommands,
)
from aiohttp import web

from . import admin, admin_base, admin_misc, admin_tests, admin_users, db, scheduler, student  # noqa: F401
from .auth import admin_ids
from .config import BOT_TOKEN, PORT

logger = logging.getLogger("bot")


class ClearOnCommand(BaseMiddleware):
    """Будь-яка /команда скидає незавершений діалог (майстер створення тощо)."""

    async def __call__(self, handler, event, data):
        if event.text and event.text.startswith("/") and data.get("state"):
            await data["state"].clear()
        return await handler(event, data)


class Touch(BaseMiddleware):
    """Позначає активність учня (для статистики та нагадувань)."""

    async def __call__(self, handler, event, data):
        u = getattr(event, "from_user", None)
        if u:
            try:
                await db.x("UPDATE users SET last_active=now() WHERE id=$1", u.id)
            except Exception:
                logger.warning("touch failed")
        return await handler(event, data)


async def health(request):
    return web.Response(text="ok")


async def denied(cb):
    await cb.answer("⛔ Немає доступу", show_alert=True)


async def fallback(m):
    await m.answer("Натисніть /start, щоб відкрити меню.")


def build_fallback_router():
    r = Router()
    r.callback_query.register(denied, F.data.startswith("a:"))
    r.message.register(fallback)
    return r


async def setup_menu(bot):
    """Прибирає ВСІ зайві команди з меню Telegram (у тому числі задані раніше через @BotFather)
    і залишає лише /start. Решта розділів відкривається кнопками всередині бота."""
    scopes = [BotCommandScopeDefault(), BotCommandScopeAllPrivateChats(),
              BotCommandScopeAllGroupChats(), BotCommandScopeAllChatAdministrators()]
    try:
        scopes += [BotCommandScopeChat(chat_id=a) for a in await admin_ids()]
    except Exception:
        logger.warning("admin scopes skipped")
    for scope in scopes:
        for lang in (None, "uk", "ru", "en"):
            try:
                await bot.delete_my_commands(scope=scope, language_code=lang)
            except Exception:
                pass  # напр. адмін ще не відкривав чат із ботом — це нормально
    try:
        await bot.set_my_commands([BotCommand(command="start", description="Головне меню")],
                                  scope=BotCommandScopeDefault())
        await bot.set_chat_menu_button(menu_button=MenuButtonCommands())
    except Exception:
        logger.warning("menu setup failed")


async def on_error(event: ErrorEvent):
    logger.exception("Unhandled error", exc_info=event.exception)
    cb = event.update.callback_query
    if cb:
        try:
            await cb.answer("⚠️ Щось пішло не так. Спробуйте ще раз.", show_alert=True)
        except Exception:
            pass
    return True


async def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN не задано")
    await db.init()
    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    await setup_menu(bot)
    dp = Dispatcher(storage=MemoryStorage())
    dp.message.outer_middleware(ClearOnCommand())
    dp.message.outer_middleware(Touch())
    dp.callback_query.outer_middleware(Touch())
    dp.include_router(admin_base.router)
    dp.include_router(student.router)
    dp.include_router(build_fallback_router())  # строго останнім
    dp.errors.register(on_error)

    app = web.Application()
    app.router.add_get("/health", health)
    app.router.add_get("/", health)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()

    scheduler.start(bot)
    await bot.delete_webhook(drop_pending_updates=False)
    logger.info("Бота запущено")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
