"""Стікерпак «Машина часів від GOTit»: каталог із 13 стікерів, прив'язка до подій бота й автостворення паку.

Як це працює:
  • PNG лежать у assets/stickers/ (512×512, прозорий фон).
  • /makepack (адмін) створює в Telegram справжній стікерпак із цих файлів від імені бота
    (назва виду mashyna_chasiv_gotit_by_<бот>) і зберігає file_id у базі — вручну через @Stickers нічого робити не треба.
  • Кожна подія в боті (привітання, новий блок, тест, домашка…) має стікер за замовчуванням (EVENT_STICKER).
  • /setsticker <подія> + будь-який стікер — перевизначає стікер для однієї події; /stickers off — вимкнути всі.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import FSInputFile, InputSticker

from .services import get_setting, set_setting

log = logging.getLogger("machina.stickers")

ASSETS = Path(__file__).resolve().parent.parent / "assets"
PACK_SLUG = "mashyna_chasiv_gotit"
PACK_TITLE = "Машина часів від GOTit"


@dataclass(frozen=True)
class Sticker:
    key: str
    file: str
    emoji: str
    use: str


# порядок = порядок у паку
CATALOG: tuple[Sticker, ...] = (
    Sticker("hi_there", "01_Hi_there.png", "👋", "привітання, старт тижня"),
    Sticker("lets_go", "02_Lets_go.png", "🚀", "новий урок / блок відкрито"),
    Sticker("oops", "03_Oops.png", "😅", "розбір помилок, «щось не так»"),
    Sticker("wait_what", "04_Wait_what.png", "😳", "незрозуміла відповідь, невідомий код"),
    Sticker("you_got_it", "05_You_got_it.png", "👍", "правильно / прийнято"),
    Sticker("mission_complete", "06_Mission_complete.png", "🏆", "тест блоку пройдено"),
    Sticker("keep_going", "07_Keep_going.png", "💪", "підтримка, коли важко"),
    Sticker("proud_of_you", "08_Proud_of_you.png", "🥰", "після складної домашки, відгуку"),
    Sticker("you_rock", "09_You_rock.png", "🤘", "класна робота"),
    Sticker("domashka_chekaie", "10_Domashka_chekaie.png", "⏰", "нагадування про домашку"),
    Sticker("save_this", "11_Save_this.png", "📌", "шпаргалка, таблиця"),
    Sticker("your_turn", "12_Your_turn.png", "👉", "тепер твоя черга"),
    Sticker("we_got_you", "13_We_got_you.png", "🤝", "підтримка, фінал курсу"),
)
BY_KEY = {s.key: s for s in CATALOG}

# подія в боті → ключ стікера за замовчуванням
EVENT_STICKER: dict[str, str] = {
    "guest": "hi_there",          # неоплачений відкрив бота
    "welcome": "hi_there",        # доступ активовано
    "no_code": "wait_what",       # невідомий код
    "code_used": "oops",          # код уже використано
    "block_open": "lets_go",      # новий блок відкрито
    "lesson_end": "your_turn",    # після матеріалів уроку: тепер ти
    "lesson_done": "you_got_it",  # натиснув «Я зробив(-ла)»
    "cheat": "save_this",         # шпаргалка / таблиця часів
    "answers": "oops",            # розбір (помилки — це нормально)
    "quiz_high": "mission_complete",
    "quiz_mid": "keep_going",
    "quiz_low": "we_got_you",
    "hw_pick": "domashka_chekaie",
    "hw_got": "proud_of_you",     # домашку прийнято
    "hw_reply": "you_rock",       # куратор відповів на домашку
    "support_sent": "we_got_you",
    "feedback_thanks": "proud_of_you",
    "inactive": "keep_going",     # 3 дні без активності
    "call": "your_turn",          # час для дзвінка
    "bonus": "mission_complete",  # бонусний тиждень
    "expired": "we_got_you",      # доступ завершився
    "error": "oops",              # технічна помилка
    "unknown": "wait_what",       # студент написав щось не те
}

# підписи для /setsticker та /stickers
EVENT_LABELS: dict[str, str] = {
    "guest": "неоплачений відкрив бота",
    "welcome": "після активації доступу",
    "no_code": "код не знайдено",
    "code_used": "код уже використано",
    "block_open": "новий блок відкрито",
    "lesson_end": "наприкінці матеріалів уроку",
    "lesson_done": "«Я зробив(-ла)»",
    "cheat": "шпаргалка і таблиця часів",
    "answers": "розбір уроку",
    "quiz_high": "тест ≥ 80 %",
    "quiz_mid": "тест 50–79 %",
    "quiz_low": "тест < 50 %",
    "hw_pick": "відкрив «Надіслати домашку»",
    "hw_got": "домашку прийнято",
    "hw_reply": "куратор відповів на домашку",
    "support_sent": "питання в підтримку надіслано",
    "feedback_thanks": "дякуємо за відгук",
    "inactive": "3 дні без активності",
    "call": "час для дзвінка",
    "bonus": "бонусний тиждень",
    "expired": "доступ завершився",
    "error": "технічна помилка",
    "unknown": "бот не зрозумів повідомлення",
}
assert set(EVENT_STICKER) == set(EVENT_LABELS)
assert all(k in BY_KEY for k in EVENT_STICKER.values())


def pack_name(bot_username: str) -> str:
    """Telegram вимагає, щоб назва паку, створеного ботом, закінчувалась на _by_<username бота>."""
    return f"{PACK_SLUG}_by_{bot_username}".lower()


def pack_url(name: str) -> str:
    return f"https://t.me/addstickers/{name}"


async def resolve(session, event: str) -> str:
    """file_id стікера для події: ручний /setsticker → стікер із паку → порожньо."""
    if await get_setting(session, "stickers_off") == "1":
        return ""
    fid = await get_setting(session, f"sticker:{event}")
    if fid:
        return fid
    key = EVENT_STICKER.get(event)
    return await get_setting(session, f"pack:{key}") if key else ""


async def pack_status(session) -> tuple[int, str]:
    """(скільки стікерів із паку вже підключено, назва паку)."""
    n = 0
    for s in CATALOG:
        if await get_setting(session, f"pack:{s.key}"):
            n += 1
    return n, await get_setting(session, "pack:name")


async def sync_pack(bot: Bot, session, name: str) -> int:
    """Зчитує пак з Telegram і запам'ятовує file_id кожного стікера (за порядком у каталозі)."""
    st = await bot.get_sticker_set(name)
    got = 0
    for spec, tg in zip(CATALOG, st.stickers):
        await set_setting(session, f"pack:{spec.key}", tg.file_id)
        got += 1
    await set_setting(session, "pack:name", name)
    return got


async def create_pack(bot: Bot, session, owner_id: int) -> tuple[str, int, str]:
    """Створює пак (якщо його ще немає) і підключає стікери. Повертає (назва, кількість, статус)."""
    me = await bot.get_me()
    name = pack_name(me.username or "")
    try:
        await bot.get_sticker_set(name)
        exists = True
    except TelegramBadRequest:
        exists = False
    if exists:
        return name, await sync_pack(bot, session, name), "already"
    items = [InputSticker(sticker=FSInputFile(ASSETS / "stickers" / s.file), format="static", emoji_list=[s.emoji])
             for s in CATALOG]
    await bot.create_new_sticker_set(user_id=owner_id, name=name, title=PACK_TITLE, stickers=items,
                                     sticker_type="regular")
    n = await sync_pack(bot, session, name)
    icon = ASSETS / "icon_100.png"
    if icon.exists():
        try:
            await bot.set_sticker_set_thumbnail(name=name, user_id=owner_id, format="static",
                                                thumbnail=FSInputFile(icon))
        except (TelegramBadRequest, TelegramForbiddenError) as e:
            log.warning("thumbnail not set: %s", e)
    return name, n, "created"


async def startup_sync(bot: Bot, session) -> None:
    """При кожному старті: якщо пак уже існує — підтягнути file_id (корисно після перенесення бази).
    Якщо його ще нема — створюємо від імені першого адміна, який уже писав боту (мовчки, без паніки при відмові)."""
    from .config import settings
    try:
        me = await bot.get_me()
        name = pack_name(me.username or "")
        try:
            await sync_pack(bot, session, name)
            return
        except TelegramBadRequest:
            pass
        for uid in settings.ADMIN_IDS:
            try:
                await create_pack(bot, session, uid)
                log.info("Sticker pack created for owner %s", uid)
                return
            except (TelegramBadRequest, TelegramForbiddenError) as e:
                log.info("Sticker pack not created for %s: %s", uid, e)
    except Exception:
        log.exception("sticker startup sync failed")
