import asyncio
import logging
import signal
import sys

from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramConflictError
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    BotCommand, BotCommandScopeAllChatAdministrators, BotCommandScopeAllGroupChats,
    BotCommandScopeAllPrivateChats, BotCommandScopeChat, BotCommandScopeDefault, ErrorEvent,
    MenuButtonCommands,
)
from aiohttp import web

from . import admin, admin_base, admin_misc, admin_tests, admin_users, config, db, scheduler, student  # noqa: F401
from .auth import admin_ids
from .config import BOT_TOKEN, PORT
from .instance_lock import InstanceLock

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


class ConflictNotice(BaseRequestMiddleware):
    """Пояснює TelegramConflictError у логах (aiogram сам повторює спробу з паузою)."""

    def __init__(self):
        self._last = 0.0

    async def __call__(self, make_request, bot, method):
        try:
            return await make_request(bot, method)
        except TelegramConflictError:
            now = asyncio.get_running_loop().time()
            if now - self._last > 60:
                self._last = now
                logger.error(
                    "TelegramConflictError: цей токен вже читає ІНШИЙ процес (локальний запуск, старий "
                    "сервіс Render, інший хостинг або вебхук). Зупиніть його — цей екземпляр лише чекає.")
            raise


def build_dispatcher() -> Dispatcher:
    dp = Dispatcher(storage=MemoryStorage())
    dp.message.outer_middleware(ClearOnCommand())
    dp.message.outer_middleware(Touch())
    dp.callback_query.outer_middleware(Touch())
    dp.include_router(admin_base.router)
    dp.include_router(student.router)
    dp.include_router(build_fallback_router())  # строго останнім
    dp.errors.register(on_error)
    return dp


async def start_health_server() -> web.AppRunner:
    app = web.Application()
    app.router.add_get("/health", health)
    app.router.add_get("/", health)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()
    return runner


async def poll_forever(dp: Dispatcher, bot: Bot, stop: asyncio.Event) -> None:
    """Polling з повторними спробами: тимчасова помилка мережі/Telegram не повинна валити сервіс.
    Блокування в PostgreSQL при цьому утримується, тож дубль polling не виникає."""
    delay = 5.0
    while not stop.is_set():
        started = asyncio.get_running_loop().time()
        try:
            await dp.start_polling(bot, handle_signals=False, close_bot_session=False)
            return  # штатна зупинка через dp.stop_polling()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error("Polling перервано: %r — повтор через %.0f с", e, delay)
        if asyncio.get_running_loop().time() - started > 120:
            delay = 5.0  # працював довго — це не «петля збоїв»
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay)
        except asyncio.TimeoutError:
            pass
        delay = min(delay * 2, 60.0)


async def run() -> int:
    """Порядок запуску важливий:
    1) /health піднімається ПЕРШИМ — Render перемикає трафік і зупиняє стару копію лише після
       успішної перевірки здоров'я;
    2) екземпляр чекає блокування в PostgreSQL, доки стара копія не завершиться;
    3) лише після цього створюється Bot і стартує polling (одна копія на токен)."""
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # Windows
            pass

    runner = await start_health_server()
    lock = InstanceLock()
    bot = dp = polling = watchdog = stopper = None
    code = 0
    try:
        if not await lock.acquire(stop):
            return 0  # зупинка під час очікування блокування

        await db.init()
        bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
        bot.session.middleware(ConflictNotice())
        dp = build_dispatcher()

        try:
            await bot.delete_webhook(drop_pending_updates=False)
        except Exception:
            logger.warning("delete_webhook не вдалося — продовжую")
        await setup_menu(bot)
        scheduler.start(bot)

        logger.info("Бота запущено")
        polling = asyncio.create_task(poll_forever(dp, bot, stop), name="polling")
        watchdog = asyncio.create_task(lock.watch(stop), name="lock-watchdog")
        stopper = asyncio.create_task(stop.wait(), name="stop")

        done, _ = await asyncio.wait({polling, watchdog, stopper}, return_when=asyncio.FIRST_COMPLETED)
        if not stop.is_set() and (polling in done or watchdog in done):
            code = 1  # polling завершився сам або втрачено блокування — Render перезапустить сервіс
        return code
    finally:
        stop.set()
        logger.info("Зупинка…")
        if dp is not None and polling is not None and not polling.done():
            try:
                await dp.stop_polling()
            except Exception:
                pass
            try:
                await asyncio.wait_for(polling, timeout=20)
            except Exception:
                polling.cancel()
        for t in (watchdog, stopper):
            if t is not None and not t.done():
                t.cancel()
        try:
            if scheduler.sched.running:
                scheduler.sched.shutdown(wait=False)
        except Exception:
            pass
        if bot is not None:
            try:
                await bot.session.close()
            except Exception:
                pass
        await db.close()
        await lock.release()  # звільняє блокування — наступна копія може стартувати
        await runner.cleanup()
        logger.info("Зупинено")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    problems = config.validate()
    if problems:
        for p in problems:
            logger.critical("Конфігурація: %s", p)
        sys.exit(2)
    sys.exit(asyncio.run(run()))


if __name__ == "__main__":
    main()
