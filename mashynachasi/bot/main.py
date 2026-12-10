import asyncio
import logging

from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import ErrorEvent
from aiohttp import web

from . import admin, admin_base, admin_misc, admin_tests, admin_users, db, scheduler, student  # noqa: F401
from .config import BOT_TOKEN, PORT

logger = logging.getLogger("bot")


class ClearOnCommand(BaseMiddleware):
    """Любая /команда сбрасывает незавершённый диалог (мастер создания и т.п.)."""

    async def __call__(self, handler, event, data):
        if event.text and event.text.startswith("/") and data.get("state"):
            await data["state"].clear()
        return await handler(event, data)


class Touch(BaseMiddleware):
    """Отмечает активность ученика (для статистики и напоминаний)."""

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
    await cb.answer("⛔ Нет доступа", show_alert=True)


async def fallback(m):
    await m.answer("Нажмите /start, чтобы открыть меню.")


def build_fallback_router():
    r = Router()
    r.callback_query.register(denied, F.data.startswith("a:"))
    r.message.register(fallback)
    return r


async def on_error(event: ErrorEvent):
    logger.exception("Unhandled error", exc_info=event.exception)
    cb = event.update.callback_query
    if cb:
        try:
            await cb.answer("⚠️ Что-то пошло не так. Попробуйте ещё раз.", show_alert=True)
        except Exception:
            pass
    return True


async def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN не задан")
    await db.init()
    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher(storage=MemoryStorage())
    dp.message.outer_middleware(ClearOnCommand())
    dp.message.outer_middleware(Touch())
    dp.callback_query.outer_middleware(Touch())
    dp.include_router(admin_base.router)
    dp.include_router(student.router)
    dp.include_router(build_fallback_router())  # строго последним
    dp.errors.register(on_error)

    app = web.Application()
    app.router.add_get("/health", health)
    app.router.add_get("/", health)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()

    scheduler.start(bot)
    await bot.delete_webhook(drop_pending_updates=False)
    logger.info("Бот запущен")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
