# -*- coding: utf-8 -*-
"""Бот курсу «Машина часів» (GOTit). aiogram 3 + SQLite + aiohttp (вебхук оплати).

Як це працює (коротко):
  оплата -> менеджерка пише боту /add @нік | Ім'я | пакет -> студент у базі
  -> студент відкриває бота (одне загальне посилання), бот впізнає його за @ніком -> онбординг 0.1–0.7 -> урок 1 -> квіз у кінці уроку -> шпаргалка
  -> за розкладом (10:00 за Києвом): розбір, урок 2, розбір, тест блоку, Level up, наступний блок.
"""
import asyncio
import csv
import html
import io
import json
import logging
import os
import random
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from aiohttp import web
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (BufferedInputFile, CallbackQuery, FSInputFile, InlineKeyboardButton,
                           InlineKeyboardMarkup, KeyboardButton, Message, PollAnswer,
                           ReplyKeyboardMarkup)

import texts as T
from content import Content
from db import DB, iso, now_utc, parse

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("machina")

BOT_TOKEN = os.environ["BOT_TOKEN"]
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",") if x}
# Username-allowlist is a fallback for deployments where Telegram numeric IDs were not configured.
ADMIN_USERNAMES = {x.lstrip("@").lower() for x in os.getenv(
    "ADMIN_USERNAMES", "msmonyaha,gotitschool").replace(" ", "").split(",") if x}
DATA_DIR = os.getenv("DATA_DIR", "./data")
PORT = int(os.getenv("PORT", "8080"))
ACCESS_DAYS = int(os.getenv("ACCESS_DAYS", "90"))
SEND_HOUR = int(os.getenv("SEND_HOUR", "10"))          # година відкриття за Києвом
KYIV = ZoneInfo("Europe/Kyiv")

os.makedirs(DATA_DIR, exist_ok=True)
DATABASE_URL = os.getenv("DATABASE_URL", "")
db = DB(os.path.join(DATA_DIR, "machina.db"), DATABASE_URL or None)
content = Content()
# protect_content=True для всіх повідомлень: заборона пересилання й збереження
bot = Bot(BOT_TOKEN, default=DefaultBotProperties(protect_content=True, parse_mode=ParseMode.HTML))
router = Router()
admin_pending_media = {}   # admin_id -> ключ медіа, який чекаємо
lesson_builder = {}        # admin_id -> {lesson, kind, count}
admin_pending_test = set() # admins currently composing/pasting a custom lesson test
course_material_flow = {}  # admin_id -> upload/title/replace state for visual course editor
course_title_flow = {}     # admin_id -> material id awaiting a new title


# ------------------------------------------------------------------ допоміжне
def kb(*rows):
    """kb([("Текст", "cb")], [("Текст2", "cb2")])"""
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t, callback_data=d) for t, d in row] for row in rows])


async def say(chat_id, text, markup=None):
    try:
        return await bot.send_message(chat_id, text, reply_markup=markup)
    except Exception as e:  # студент міг заблокувати бота
        log.warning("send fail %s: %s", chat_id, e)


media_cache = {}   # key -> (kind, file_id): щоб не ходити в базу на кожне повідомлення
STICKER_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "stickers")


def media_row(key):
    r = media_cache.get(key)
    if r is None:
        row = db.get_media(key)
        if row:
            r = media_cache[key] = (row["kind"], row["file_id"])
    return r


async def send_media(chat_id, key, missing_text=None):
    r = media_row(key)
    try:
        if r:
            kind, fid = r
            if kind == "video":
                await bot.send_video(chat_id, fid, supports_streaming=True)
            elif kind == "sticker":
                await bot.send_sticker(chat_id, fid)
            elif kind == "photo":
                await bot.send_photo(chat_id, fid)
            else:
                await bot.send_document(chat_id, fid)
            return True
        if key.startswith("sticker:"):      # фірмові фіолетові стікери з assets/
            path = os.path.join(STICKER_DIR, key.split(":", 1)[1] + ".webp")
            if os.path.exists(path):
                msg = await bot.send_sticker(chat_id, FSInputFile(path))
                if msg and msg.sticker:     # запам'ятовуємо file_id — наступні відправки миттєві
                    media_cache[key] = ("sticker", msg.sticker.file_id)
                    db.set_media(key, msg.sticker.file_id, "sticker")
                return True
            return False
    except Exception as e:
        log.warning("media %s fail: %s", key, e)
        return False
    if missing_text:
        await say(chat_id, missing_text)
    return False


def esc(s):
    return html.escape(str(s or ""))


def bar(score, total, n=10):
    k = round(n * score / total) if total else 0
    return "▰" * k + "▱" * (n - k)


def reply_kb():
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=T.KB_LESSONS), KeyboardButton(text=T.KB_PROGRESS)],
                  [KeyboardButton(text=T.KB_SUPPORT)]],
        resize_keyboard=True, is_persistent=True)


async def show_kb(chat_id):
    await say(chat_id, T.KB_HINT, reply_kb())


def pkg_label(code):
    return T.PACKAGES.get(code, code)


def fmt_date(s):
    return parse(s).astimezone(KYIV).strftime("%d.%m.%Y")


def has_support(stu):
    return stu["package"] in ("curator", "valeria")


def course_day(stu, now=None):
    now = now or datetime.now(KYIV)
    return (now.date() - parse(stu["paid_at"]).astimezone(KYIV).date()).days + 1


def is_active(stu):
    return parse(stu["access_until"]) > now_utc()


async def gate(user_id, chat_id):
    """Повертає студента, якщо доступ є, інакше надсилає відповідне повідомлення."""
    stu = db.by_tg(user_id)
    if not stu:
        await say(chat_id, "Натисни /start 💜")
        return None
    if not is_active(stu):
        await say(chat_id, T.EXPIRED)
        return None
    return stu


async def link_for(token):
    me = await bot.get_me()
    return f"https://t.me/{me.username}?start={token}"


# ------------------------------------------------------------------ онбординг 0.1–0.7
async def send_onboarding_start(chat_id, stu):
    await say(chat_id, T.ONB_0_1.format(package=pkg_label(stu["package"]), date=fmt_date(stu["access_until"])),
              kb([(T.START_BTN, "onb")]))


async def run_onboarding(chat_id, stu):
    if not db.add_event(stu["id"], "onboarding"):
        await say(chat_id, T.MENU_TITLE, menu_markup(stu))
        return
    await send_media(chat_id, "sticker:hi")
    await say(chat_id, T.ONB_0_2)
    await asyncio.sleep(0.4)
    await say(chat_id, T.ONB_0_3)
    await send_media(chat_id, "onboarding", T.VIDEO_SOON)
    await asyncio.sleep(0.4)
    text = T.ONB_0_4.format(manager=T.MANAGER)
    if has_support(stu):
        text += T.ONB_0_4_SUPPORT
    await say(chat_id, text)
    await say(chat_id, T.ONB_0_5)
    await send_media(chat_id, "sticker:mark_hi")
    await say(chat_id, T.ONB_0_6)
    await say(chat_id, T.ONB_0_7, kb([("До уроку 1 ▶", "open1")]))
    await show_kb(chat_id)


# ------------------------------------------------------------------ materials delivery
async def send_course_material(chat_id, material):
    """Send one persisted course material using its Telegram file_id."""
    try:
        kind, fid = material["file_type"], material["file_id"]
        caption = f"📎 <b>{esc(material['title'])}</b>"
        if kind == "video":
            await bot.send_video(chat_id, fid, caption=caption, supports_streaming=True)
        elif kind == "photo":
            await bot.send_photo(chat_id, fid, caption=caption)
        elif kind == "sticker":
            await bot.send_sticker(chat_id, fid)
        else:
            await bot.send_document(chat_id, fid, caption=caption)
        return True
    except Exception as e:
        log.warning("course material %s send failed: %s", material["id"], e)
        return False


# ------------------------------------------------------------------ уроки
async def open_lesson(chat_id, stu, no, first_time=False):
    """Відкриття уроку: інтро + відео N.0 + PDF + кнопка першого пункту."""
    b, les = content.lessons[no]
    if first_time:
        db.add_event(stu["id"], f"open:{no}")
    if not les["items"]:
        await say(chat_id, T.QUIZ_EMPTY)
        return
    await say(chat_id, les["intro"])
    await send_media(chat_id, f"{no}.0", T.VIDEO_SOON)
    await send_media(chat_id, f"pdf:{no}", T.FILE_SOON)
    # Materials added through the visual course editor (lesson-level).
    for material in db.course_materials(no, "lesson"):
        await send_course_material(chat_id, material)
    # Legacy materials added through the original lesson builder remain supported.
    for row in db.all_media():
        key = row["key"]
        if key.startswith(f"lesson:{no}:"):
            await send_media(chat_id, key)
    first = les["items"][0]["id"]
    await say(chat_id, T.READY, kb([(T.GO_BTN.format(item=first), f"i:{first}")]))


def lesson_open(stu, no):
    return db.has_event(stu["id"], f"open:{no}")


@router.callback_query(F.data == "open1")
async def cb_open1(c: CallbackQuery):
    await c.answer()
    stu = await gate(c.from_user.id, c.message.chat.id)
    if stu:
        first_time = not lesson_open(stu, 1)
        await open_lesson(c.message.chat.id, stu, 1, first_time)


@router.callback_query(F.data.startswith("L:"))
async def cb_lesson(c: CallbackQuery):
    await c.answer()
    stu = await gate(c.from_user.id, c.message.chat.id)
    if not stu:
        return
    no = int(c.data[2:])
    if not lesson_open(stu, no):
        await say(c.message.chat.id, T.LOCKED)
        return
    await open_lesson(c.message.chat.id, stu, no)


@router.callback_query(F.data.startswith("i:"))
async def cb_item(c: CallbackQuery):
    await c.answer()
    chat = c.message.chat.id
    stu = await gate(c.from_user.id, chat)
    if not stu:
        return
    found = content.find_item(c.data[2:])
    if not found:
        return
    b, les, i = found
    if not lesson_open(stu, les["no"]):
        await say(chat, T.LOCKED)
        return
    it = les["items"][i]
    db.add_event(stu["id"], f"item:{it['id']}")
    await say(chat, it["text"])
    await send_media(chat, it["id"], T.VIDEO_SOON)
    for material in db.course_materials(les["no"], it["id"]):
        await send_course_material(chat, material)
    if i + 1 < len(les["items"]):
        nxt = les["items"][i + 1]["id"]
        await say(chat, it["mission"], kb([(T.NEXT_BTN.format(item=nxt), f"i:{nxt}")]))
    else:
        await say(chat, it["mission"], kb([(T.TO_QUIZ_BTN, f"q:{les['no']}")]))


# ------------------------------------------------------------------ квіз-рушій
def prepare_questions(questions):
    """Перемішує варіанти, запам'ятовує правильний."""
    out = []
    for q in questions:
        idxs = list(range(len(q["options"])))
        random.shuffle(idxs)
        out.append({"q": q["question"], "o": [q["options"][i] for i in idxs],
                    "c": idxs.index(q["correct_option_id"]), "e": q.get("explanation", "")})
    random.shuffle(out)
    return out


async def start_quiz(chat_id, stu, kind, ref, questions, intro=None):
    if not questions:
        return False
    qs = prepare_questions(questions)
    run_id = db.new_run(stu["id"], kind, str(ref), qs)
    if intro:
        await say(chat_id, intro.format(n=len(qs)))
    await send_next(chat_id, run_id)
    return True


async def send_next(chat_id, run_id):
    run = db.run(run_id)
    qs = json.loads(run["questions"])
    i = run["idx"]
    if i >= len(qs):
        await finish_run(chat_id, run)
        return
    q = qs[i]
    title = f"{i + 1}/{len(qs)} · {q['q']}"[:300]
    msg = await bot.send_poll(chat_id, title, q["o"], type="quiz", is_anonymous=False,
                              correct_option_id=q["c"],
                              explanation=(q["e"][:200] or None))
    db.add_poll(msg.poll.id, run_id)


@router.poll_answer()
async def on_poll_answer(pa: PollAnswer):
    run = db.run_by_poll(pa.poll_id)
    if not run or run["done"]:
        return
    qs = json.loads(run["questions"])
    i = run["idx"]
    if i >= len(qs) or not pa.option_ids:
        return
    score = run["score"] + (1 if pa.option_ids[0] == qs[i]["c"] else 0)
    db.update_run(run["id"], i + 1, score)
    stu = db.by_id(run["student_id"])
    await asyncio.sleep(0.7)
    await send_next(stu["tg_id"], run["id"])


def emoji_for(score, total):
    r = score / total if total else 0
    return "🏆" if r >= 0.9 else "🎉" if r >= 0.7 else "💪"


async def finish_run(chat_id, run):
    db.finish_run(run["id"])
    stu = db.by_id(run["student_id"])
    qs = json.loads(run["questions"])
    total, score = len(qs), run["score"]
    kind, ref = run["kind"], run["ref"]

    if kind in ("lesson", "lesson_test"):
        no = int(ref)
        b, les = content.lessons[no]
        await say(chat_id, T.LESSON_RESULT.format(score=score, total=total, emoji=emoji_for(score, total), bar=bar(score, total)))
        if kind == "lesson":
            await finish_lesson(chat_id, stu, les)
        else:
            await say(chat_id, "🧭 Тест після уроку завершено. Молодець! 💜")
    elif kind == "levelup":
        await say(chat_id, T.LESSON_RESULT.format(score=score, total=total, emoji=emoji_for(score, total), bar=bar(score, total)))
        await say(chat_id, T.MENU_TITLE, menu_markup(stu))
    elif kind == "test":
        await finish_test(chat_id, stu, int(ref), score, total)


async def finish_lesson(chat_id, stu, les):
    no = les["no"]
    db.add_event(stu["id"], f"lesson_done:{no}")
    await say(chat_id, les["finish"])
    await send_media(chat_id, f"cheat:{no}", T.FILE_SOON)
    await send_media(chat_id, "sticker:proud")
    # Optional teacher-authored assessment is sent immediately after lesson 1.
    custom = db.get_lesson_test(no)
    if custom:
        await say(chat_id, "📝 <b>Підсумковий тест до уроку!</b> Перевіримо, що вже вдалося опанувати.",
                  kb([("Почати тест ▶", f"customtest:{no}")]))
    if has_support(stu):
        await say(chat_id, T.HOMEWORK_SUPPORT)
    else:
        await say(chat_id, T.ONB_0_9)


@router.callback_query(F.data.startswith("q:"))
async def cb_lesson_quiz(c: CallbackQuery):
    await c.answer()
    chat = c.message.chat.id
    stu = await gate(c.from_user.id, chat)
    if not stu:
        return
    no = int(c.data[2:])
    if not lesson_open(stu, no):
        await say(chat, T.LOCKED)
        return
    b, les = content.lessons[no]
    ok = await start_quiz(chat, stu, "lesson", no, content.lesson_quiz(les), T.QUIZ_INTRO)
    if not ok:
        await say(chat, T.QUIZ_EMPTY)
        await finish_lesson(chat, stu, les)


# ------------------------------------------------------------------ тест блоку і Level up
async def invite_test(chat_id, b):
    n = len(content.test_quiz(b))
    await say(chat_id, T.TEST_INVITE.format(b=b["block"], n=n, pass_=b["pass"]),
              kb([(T.TEST_START_BTN, f"t:{b['block']}")]))


@router.callback_query(F.data.startswith("t:"))
async def cb_test(c: CallbackQuery):
    await c.answer()
    chat = c.message.chat.id
    stu = await gate(c.from_user.id, chat)
    if not stu:
        return
    bn = int(c.data[2:])
    b = content.block(bn)
    if not b or not db.has_event(stu["id"], f"test:{bn}"):
        await say(chat, T.TEST_LOCKED)
        return
    runs = db.finished_runs(stu["id"], "test", bn)
    if runs and not db.has_event(stu["id"], f"levelup:{bn}"):
        last = parse(runs[-1]["finished_at"])
        wait = timedelta(hours=1) - (now_utc() - last)
        if wait.total_seconds() > 0:
            await say(chat, T.TEST_WAIT.format(minutes=int(wait.total_seconds() // 60) + 1))
            return
    await start_quiz(chat, stu, "test", bn, content.test_quiz(b))


def levelup_markup(b):
    return kb(*[[(f"Level up {les['levelup']['id']} ▶", f"lu:{les['no']}")] for les in b["lessons"]])


async def finish_test(chat_id, stu, bn, score, total):
    b = content.block(bn)
    attempts = len(db.finished_runs(stu["id"], "test", bn))
    passed = score >= b["pass"]
    already = db.has_event(stu["id"], f"levelup:{bn}")
    if passed or attempts >= 2 or already:
        text = T.TEST_PASS if passed else T.TEST_SECOND
        db.add_event(stu["id"], f"levelup:{bn}")
        await say(chat_id, text.format(score=score, total=total), levelup_markup(b))
        await send_media(chat_id, "sticker:yay")
    else:
        await say(chat_id, T.TEST_FAIL.format(score=score, total=total))
        await send_media(chat_id, "sticker:wegotyou")
    if not has_support(stu):
        await say(chat_id, T.ONB_0_9)


@router.callback_query(F.data.startswith("lu:"))
async def cb_levelup(c: CallbackQuery):
    await c.answer()
    chat = c.message.chat.id
    stu = await gate(c.from_user.id, chat)
    if not stu:
        return
    no = int(c.data[3:])
    b, les = content.lessons[no]
    if not db.has_event(stu["id"], f"levelup:{b['block']}"):
        await say(chat, T.LEVELUP_LOCKED)
        return
    lu = les["levelup"]
    await say(chat, lu["text"])
    await send_media(chat, lu["id"], T.VIDEO_SOON)
    await say(chat, lu["mission"], kb([("Квіз ▶", f"qlu:{no}")]))


@router.callback_query(F.data.startswith("qlu:"))
async def cb_levelup_quiz(c: CallbackQuery):
    await c.answer()
    chat = c.message.chat.id
    stu = await gate(c.from_user.id, chat)
    if not stu:
        return
    no = int(c.data[4:])
    b, les = content.lessons[no]
    if not db.has_event(stu["id"], f"levelup:{b['block']}"):
        await say(chat, T.LEVELUP_LOCKED)
        return
    ok = await start_quiz(chat, stu, "levelup", no, content.levelup_quiz(les), T.QUIZ_INTRO)
    if not ok:
        await say(chat, T.QUIZ_EMPTY)


# ------------------------------------------------------------------ меню
def menu_markup(stu):
    rows = []
    for no, (b, les) in sorted(content.lessons.items()):
        if lesson_open(stu, no):
            rows.append([(f"Урок {no} — {les['title']}", f"L:{no}")])
    for b in content.ready_blocks():
        if db.has_event(stu["id"], f"test:{b['block']}"):
            rows.append([(f"Тест блоку {b['block']}", f"t:{b['block']}")])
        if db.has_event(stu["id"], f"levelup:{b['block']}"):
            for les in b["lessons"]:
                rows.append([(f"Level up {les['levelup']['id']}", f"lu:{les['no']}")])
    return kb(*rows) if rows else None


@router.message(Command("menu"))
async def cmd_menu(m: Message):
    stu = await gate(m.from_user.id, m.chat.id)
    if stu:
        await say(m.chat.id, T.MENU_TITLE, menu_markup(stu))


@router.message(Command("progress"))
async def cmd_progress(m: Message):
    stu = await gate(m.from_user.id, m.chat.id)
    if not stu:
        return
    lines = [f"Доступ до {fmt_date(stu['access_until'])} · пакет «{pkg_label(stu['package'])}»"]
    for no, (b, les) in sorted(content.lessons.items()):
        if lesson_open(stu, no):
            done = "✅" if db.has_event(stu["id"], f"lesson_done:{no}") else "▫️"
            runs = db.finished_runs(stu["id"], "lesson", no)
            best = max((r["score"] for r in runs), default=None)
            q = f" · квіз {best}/{len(json.loads(runs[-1]['questions']))}" if runs else ""
            lines.append(f"{done} Урок {no} — {les['title']}{q}")
    await say(m.chat.id, "\n".join(lines))


@router.message(F.text == T.KB_LESSONS)
async def kb_lessons(m: Message):
    await cmd_menu(m)


@router.message(F.text == T.KB_PROGRESS)
async def kb_progress(m: Message):
    await cmd_progress(m)


@router.message(F.text == T.KB_SUPPORT)
async def kb_support(m: Message):
    await say(m.chat.id, T.SUPPORT)


# ------------------------------------------------------------------ /start
@router.message(CommandStart())
async def cmd_start(m: Message, command: CommandObject):
    uid, chat = m.from_user.id, m.chat.id
    token = (command.args or "").strip()
    stu = db.by_tg(uid)
    if stu:
        if not is_active(stu):
            await say(chat, T.EXPIRED)
        elif db.has_event(stu["id"], "onboarding"):
            await show_kb(chat)
            await say(chat, T.MENU_TITLE, menu_markup(stu))
        else:
            await send_onboarding_start(chat, stu)
        return
    row = db.by_username(m.from_user.username)
    if row and row["tg_id"] is None:       # менеджерка додала за @ніком
        db.bind(row["id"], uid, m.from_user.username, m.from_user.full_name)
        await send_onboarding_start(chat, db.by_id(row["id"]))
        return
    if token:
        row = db.by_token(token)
        if row and row["tg_id"] is None:
            db.bind(row["id"], uid, m.from_user.username, m.from_user.full_name)
            await send_onboarding_start(chat, db.by_id(row["id"]))
        else:
            await say(chat, T.BAD_TOKEN)
        return
    # бот видається лише тим, хто оплатив, тому будь-хто, хто відкрив бота, стає студентом (пакет self)
    sid, _ = db.create_student(m.from_user.full_name, m.from_user.username, "self",
                               tg_id=uid, days=ACCESS_DAYS)
    await send_onboarding_start(chat, db.by_id(sid))


@router.callback_query(F.data == "onb")
async def cb_onb(c: CallbackQuery):
    await c.answer()
    stu = await gate(c.from_user.id, c.message.chat.id)
    if stu:
        await run_onboarding(c.message.chat.id, stu)


# ------------------------------------------------------------------ планувальник
def collect_due():
    """Рахує, що вже пора надіслати. Працює в окремому потоці, одним запитом тягне всі події —
    тому бот не «підвисає», навіть коли студентів багато."""
    now = datetime.now(KYIV)
    evs, times = {}, {}
    for r in db.all_events():
        evs.setdefault(r["student_id"], set()).add(r["key"])
        times[(r["student_id"], r["key"])] = parse(r["ts"])
    out = []
    for stu in db.bound_students():
        sid, chat = stu["id"], stu["tg_id"]
        have = evs.get(sid, set())
        until = parse(stu["access_until"])
        if now_utc() > until:
            continue
        if now_utc() > until - timedelta(days=7) and "expwarn" not in have and db.add_event(sid, "expwarn"):
            out.append(("warn", chat, stu, None, T.EXPIRY_WARN.format(date=fmt_date(stu["access_until"]))))
        if "onboarding" not in have:
            continue
        day = course_day(stu, now)
        for b in content.ready_blocks():
            n = b["block"]
            s = 7 * (n - 1) + 1
            la, lb = b["lessons"][0], b["lessons"][1]
            plan = []
            if n > 1:
                plan.append((s, f"open:{la['no']}"))
            plan += [(s + 1, f"razbir:{la['no']}"), (s + 2, f"open:{lb['no']}"),
                     (s + 3, f"razbir:{lb['no']}"), (s + 4, f"test:{n}"), (s + 5, f"blockend:{n}")]
            for d, key in plan:
                due = day > d or (day == d and now.hour >= SEND_HOUR)
                if due and key not in have and db.add_event(sid, key):
                    out.append(("fire", chat, stu, b, key))
        for les_no in content.lessons:
            t = times.get((sid, f"open:{les_no}"))
            if (t and now_utc() - t > timedelta(hours=24) and f"lesson_done:{les_no}" not in have
                    and f"remind:{les_no}" not in have and db.add_event(sid, f"remind:{les_no}")):
                out.append(("remind", chat, stu, None, T.REMIND_UNFINISHED))
    return out


async def tick():
    actions = await asyncio.to_thread(collect_due)
    for kind, chat, stu, b, payload in actions:
        if kind == "fire":
            await fire(chat, stu, b, payload)
        elif kind == "remind":
            await send_media(chat, "sticker:tensa")
            await say(chat, payload)
        else:
            await say(chat, payload)
        await asyncio.sleep(0.05)


async def fire(chat, stu, b, key):
    kind, _, arg = key.partition(":")
    if kind == "open":
        await open_lesson(chat, stu, int(arg))
    elif kind == "razbir":
        await send_media(chat, "sticker:gotit")
        await say(chat, T.RAZBIR.format(n=arg))
        await send_media(chat, f"razbir:{arg}", T.FILE_SOON)
    elif kind == "test":
        await invite_test(chat, b)
    elif kind == "blockend":
        nxt = content.block(b["block"] + 1)
        await send_media(chat, "sticker:wegotyou")
        if nxt and nxt.get("ready"):
            await say(chat, T.BLOCK_END.format(b=b["block"], days=2))
        elif not nxt:
            await say(chat, T.COURSE_END)
        else:
            await say(chat, T.BLOCK_END.format(b=b["block"], days=2))


async def scheduler():
    while True:
        try:
            await tick()
        except Exception:
            log.exception("tick failed")
        await asyncio.sleep(60)


# ------------------------------------------------------------------ адмінка
def is_admin(m: Message):
    username = (m.from_user.username or "").lstrip("@").lower()
    return m.from_user.id in ADMIN_IDS or username in ADMIN_USERNAMES


def parse_pkg(s):
    return T.PACKAGE_ALIASES.get((s or "self").strip().lower())


# ------------------------------------------------------------------ кнопкова адмінпанель курсу

def admin_user(user):
    username = (getattr(user, "username", None) or "").lstrip("@").lower()
    return user.id in ADMIN_IDS or username in ADMIN_USERNAMES


def lesson_topics(no):
    _, lesson = content.lessons[no]
    rows = [(it["id"], it.get("title", it["id"])) for it in lesson.get("items", [])]
    level = lesson.get("levelup")
    if level:
        rows.append((level["id"], level.get("title", level["id"])))
    return rows


def kind_label(kind):
    return {"video":"🎬 Відео", "presentation":"📊 Презентація", "pdf":"📄 PDF / конспект",
            "quiz":"🧩 Квіз", "test":"📝 Тест", "project":"🗂 Проєкт", "link":"🔗 Посилання", "extra":"📎 Інший файл"}.get(kind, kind)


async def show_course_home(chat_id):
    await say(chat_id, "💜 <b>Машина часів · Адмінпанель</b>\n\nТут можна повернутися до будь-якого уроку, підтеми та матеріалу. Усі зміни зберігаються автоматично.",
              kb([[ ("📚 Уроки та підтеми", "ca:lessons")],
                  [("📎 Усі матеріали", "ca:all")],
                  [("📤 Завантажити медіа уроків", "ca:legacykeys")],
                  [("🧩 Підсумкові тести", "ca:tests")],
                  [("👩‍🎓 Учні", "ca:students"), ("📊 Статистика", "ca:stats")],
                  [("⚙️ Налаштування", "ca:settings")],
                  [("↻ Останні зміни", "ca:recent")],
                  [("▶️ Продовжити редагування", "ca:continue")]]))


async def show_course_lessons(chat_id):
    rows=[]
    for no, (_, lesson) in sorted(content.lessons.items()):
        count=sum(len(db.course_materials(no, tid)) for tid, _ in lesson_topics(no)) + len(db.course_materials(no, "lesson"))
        rows.append([(f"Урок {no:02d} · {lesson.get('title','Без назви')} · {count} матеріалів", f"ca:lesson:{no}")])
    rows.append([("➕ Додати матеріали до уроку", "ca:all")])
    rows.append([("⬅️ Головне меню", "ca:home")])
    await say(chat_id, "📚 <b>Уроки курсу</b>\nОбери урок, який хочеш відкрити:", kb(*rows))


async def show_course_lesson(chat_id, no):
    if no not in content.lessons: return await show_course_lessons(chat_id)
    _, lesson=content.lessons[no]
    mats=db.course_materials(no, "lesson")
    rows=[]
    rows.append([(f"📁 Матеріали всього уроку ({len(mats)})", f"ca:topic:{no}:lesson")])
    for tid, title in lesson_topics(no):
        n=len(db.course_materials(no, tid))
        rows.append([(f"{tid} · {title} · {n} файлів", f"ca:topic:{no}:{tid}")])
    test="✅ Додано" if db.get_lesson_test(no) else "➕ Не додано"
    rows.append([(f"🧩 Підсумковий тест: {test}", f"ca:test:{no}")])
    rows.append([("⬅️ До списку уроків", "ca:lessons")])
    await say(chat_id, f"📖 <b>Урок {no:02d} · {esc(lesson.get('title',''))}</b>\n\nПідтеми та матеріали. У поточній структурі уроку 7 частин: 6 основних + Level up.", kb(*rows))


async def show_course_topic(chat_id, no, topic_id):
    _, lesson=content.lessons[no]
    if topic_id == "lesson": title="Матеріали всього уроку"
    else: title=next((t for tid,t in lesson_topics(no) if tid==topic_id), topic_id)
    mats=db.course_materials(no, topic_id, include_archived=True)
    rows=[]
    for m in mats:
        status="🗄️ Архів" if m["archived"] else "📎"
        rows.append([(f"{status} {m['title']} · {kind_label(m['kind'])}", f"ca:mat:{m['id']}")])
    rows.append([("➕ Додати відео", f"ca:addkind:{no}:{topic_id}:video"), ("➕ Презентацію", f"ca:addkind:{no}:{topic_id}:presentation")])
    rows.append([("➕ PDF / файл", f"ca:addkind:{no}:{topic_id}:pdf"), ("➕ Квіз / тест", f"ca:addkind:{no}:{topic_id}:quiz")])
    rows.append([("🗂 Додати проєкт", f"ca:addkind:{no}:{topic_id}:project")])
    rows.append([("🔗 Посилання / інше", f"ca:addkind:{no}:{topic_id}:extra")])
    rows.append([("⬅️ До уроку", f"ca:lesson:{no}")])
    await say(chat_id, f"📂 <b>Урок {no:02d} → {esc(topic_id)} · {esc(title)}</b>\n\nНатисни на матеріал, щоб редагувати його, або додай новий. Видалення одного файлу не зачіпає інші.", kb(*rows))


async def show_course_material(chat_id, material_id):
    m=db.course_material(material_id)
    if not m: return await say(chat_id, "Матеріал не знайдено або його вже видалено.", kb([[("⬅️ До уроків", "ca:lessons")]]))
    status="В архіві" if m["archived"] else "Активний"
    await say(chat_id, f"📎 <b>{esc(m['title'])}</b>\nУрок: {m['lesson_no']:02d}\nПідтема: {esc(m['topic_id'] or '—')}\nТип: {kind_label(m['kind'])}\nСтатус: {status}\n\nОбери дію:",
              kb([[("👁 Переглянути / надіслати мені", f"ca:preview:{material_id}")],
                  [("✏️ Змінити назву", f"ca:rename:{material_id}")],
                  [("🔄 Замінити файл", f"ca:replace:{material_id}")],
                  [("🗄️ В архів" if not m["archived"] else "♻️ Відновити", f"ca:archive:{material_id}")],
                  [("🗑 Видалити назавжди", f"ca:delete:{material_id}")],
                  [("⬅️ Назад до підтеми", f"ca:topic:{m['lesson_no']}:{m['topic_id'] or 'lesson'}")]]))


@router.callback_query(F.data.startswith("ca:"))
async def course_admin_callback(c: CallbackQuery):
    await c.answer()
    if not admin_user(c.from_user): return
    chat=c.message.chat.id
    parts=c.data.split(":")
    action=parts[1]
    if action=="home": return await show_course_home(chat)
    if action=="lessons": return await show_course_lessons(chat)
    if action=="lesson": return await show_course_lesson(chat, int(parts[2]))
    if action=="topic": return await show_course_topic(chat, int(parts[2]), parts[3])
    if action=="legacykeys":
        keys = ["onboarding", "1.0", "pdf:1", "cheat:1", "razbir:1",
                "2.0", "pdf:2", "cheat:2", "razbir:2",
                "3.0", "pdf:3", "cheat:3", "razbir:3",
                "sticker:hi", "sticker:mark_hi", "sticker:proud", "sticker:yay",
                "sticker:gotit", "sticker:tensa", "sticker:wegotyou"]
        for no, (_, les) in sorted(content.lessons.items()):
            keys.extend(it["id"] for it in les.get("items", []))
            if les.get("levelup"):
                keys.append(les["levelup"]["id"])
        rows=[]
        for key in dict.fromkeys(keys):
            current=db.get_media(key)
            label=("✅ " if current else "⬆️ ")+key
            rows.append([(label, "ca:legacyupload:"+key)])
        rows.append([("⬅️ Головне меню", "ca:home")])
        return await say(chat,"📤 <b>Завантаження медіа</b>\nОбери ключ. Після натискання надішли файл — нове завантаження замінить файл для цього ключа.",kb(*rows))
    if action=="legacyupload":
        key=":".join(parts[2:])
        admin_pending_media[c.from_user.id]=key
        return await say(chat,f"📤 <b>Завантаження для {esc(key)}</b>\nНадішли відео, фото, стікер або документ. Поточний файл цього ключа буде замінено.\n/cancel — скасувати.",kb([[ ("⬅️ До списку завантажень", "ca:legacykeys") ],[("🏠 Адмінменю","ca:home")]]))
    if action=="students":
        rows=db.all_students()
        buttons=[]
        for st in rows[:40]:
            status="✅" if st["tg_id"] else "⏳"
            buttons.append([(f"{status} #{st['id']} · {st['name'] or 'Без імені'}",f"ca:student:{st['id']}")])
        buttons.append([(f"➕ Додати учня (через /add)","ca:studenthelp")])
        buttons.append([("📥 Експорт CSV (через /export)","ca:exporthelp")])
        buttons.append([("⬅️ Головне меню","ca:home")])
        return await say(chat,f"👩‍🎓 <b>Учні</b>\nУсього: {len(rows)}\nПоказано перші {min(40,len(rows))}. Натисни на учня для деталей.",kb(*buttons))
    if action=="student":
        st=db.by_id(int(parts[2]))
        if not st: return await say(chat,"Учня не знайдено.",kb([[ ("⬅️ До учнів","ca:students") ]]))
        done, tests=student_summary(st)
        return await say(chat,f"👤 <b>Учень #{st['id']}</b>\nІм’я: {esc(st['name'])}\nUsername: @{esc(st['username'] or '—')}\nПакет: {esc(pkg_label(st['package']))}\nTelegram: {st['tg_id'] or 'ще не підключився'}\nДоступ до: {fmt_date(st['access_until'])}\nЗавершені уроки: {', '.join(done) or '—'}\nТести: {esc(tests or '—')}",kb([[ ("⬅️ До списку учнів","ca:students") ],[("🏠 Головне меню","ca:home")]]))
    if action=="studenthelp":
        return await say(chat,"Щоб додати учня, надішли команду у форматі:\n/add @username | Ім’я | self\nПакети: self, curator, valeria. Команда доступна лише адміністраторам.",kb([[ ("⬅️ До учнів","ca:students") ]]))
    if action=="exporthelp":
        return await say(chat,"Для отримання CSV-таблиці надішли /export. Для короткої статистики — натисни кнопку нижче.",kb([[ ("📊 Статистика","ca:stats") ],[("⬅️ До учнів","ca:students")]]))
    if action=="stats":
        rows=db.all_students(); connected=sum(1 for x in rows if x["tg_id"])
        packages={}
        for x in rows: packages[x["package"]]=packages.get(x["package"],0)+1
        breakdown="\n".join(f"· {esc(pkg_label(k))}: {v}" for k,v in packages.items()) or "· Поки немає учнів"
        return await say(chat,f"📊 <b>Статистика курсу</b>\nУсього учнів: {len(rows)}\nПідключилися до бота: {connected}\nОчікують першого входу: {len(rows)-connected}\n\n<b>Пакети</b>\n{breakdown}",kb([[ ("👩‍🎓 До учнів","ca:students") ],[("⬅️ Головне меню","ca:home")]]))
    if action=="settings":
        return await say(chat,"⚙️ <b>Налаштування та довідка</b>\n\n• Завантаження матеріалів — через кнопки адмінпанелі.\n• Редагування назви/файлу — відкрий матеріал у відповідній підтеми.\n• Підсумкові тести — окремий конструктор у меню тестів.\n• Скасувати поточне завантаження або введення — /cancel.\n• Токен і числові ID адміністраторів зберігаються у змінних середовища BOT_TOKEN та ADMIN_IDS.\n• Рекомендовано використовувати PostgreSQL через DATABASE_URL для збереження даних на хостингу.",kb([[ ("📤 Завантаження медіа","ca:legacykeys") ],[("🧩 Тести","ca:tests") ],[("⬅️ Головне меню","ca:home")]]))
    if action=="all":
        rows=[]
        for no,(_,les) in sorted(content.lessons.items()):
            for tid,title in [("lesson","Матеріали уроку")]+lesson_topics(no):
                n=len(db.course_materials(no,tid))
                if n: rows.append([(f"Урок {no:02d} · {tid} · {title} ({n})",f"ca:topic:{no}:{tid}")])
        rows.append([("⬅️ Головне меню","ca:home")])
        return await say(chat,"📎 <b>Усі матеріали курсу</b>\nОбери потрібний розділ:",kb(*rows))
    if action=="continue":
        recent=db.q("SELECT id FROM course_materials ORDER BY updated_at DESC LIMIT 1", one=True)
        if recent:
            return await show_course_material(chat, recent["id"])
        return await show_course_lessons(chat)
    if action=="recent":
        rows=[]
        recent=db.q("SELECT * FROM course_materials ORDER BY updated_at DESC LIMIT 12")
        for m in recent:
            rows.append([(f"Урок {m['lesson_no']:02d} · {m['title']}", f"ca:mat:{m['id']}")])
        rows.append([("⬅️ Головне меню", "ca:home")])
        return await say(chat, "↻ <b>Останні змінені матеріали</b>", kb(*rows))
    if action=="tests":
        rows=[]
        for no,(_,les) in sorted(content.lessons.items()):
            rows.append([(f"Урок {no:02d} · {'Тест є' if db.get_lesson_test(no) else 'Тест не додано'}",f"ca:test:{no}")])
        rows.append([("⬅️ Головне меню","ca:home")])
        return await say(chat,"🧩 <b>Підсумкові тести</b>",kb(*rows))
    if action=="test":
        no=int(parts[2]); questions=db.get_lesson_test(no) or []
        return await say(chat,f"🧩 <b>Тест уроку {no:02d}</b>\nПитань: {len(questions)}\n\nМожна імпортувати/замінити тест командою /lesson_test {no}. Старий тест буде замінено лише після успішного імпорту.",kb([[("✏️ Додати / замінити тест",f"ca:teststart:{no}")],[("⬅️ До уроку",f"ca:lesson:{no}")]]))
    if action=="teststart":
        no=int(parts[2]); admin_pending_test.add(c.from_user.id); lesson_builder[c.from_user.id]={"lesson":no,"kind":"test","count":0}
        return await say(chat,"Надішли тест текстом або .txt-файлом. Після перевірки форматування бот збереже його для цього уроку.\n\nФормат: питання, A)–D), Correct: B, за бажанням Explanation: ...\nМіж питаннями — порожній рядок.\n\n/cancel — скасувати.")
    if action=="addkind":
        no=int(parts[2]); topic=parts[3]; kind=parts[4]
        course_material_flow[c.from_user.id]={"mode":"add","lesson":no,"topic":topic,"kind":kind}
        course_title_flow[c.from_user.id]={"mode":"new","lesson":no,"topic":topic,"kind":kind}
        return await say(chat,f"➕ <b>Додавання матеріалу</b>\nУрок {no:02d} → {esc(topic)}\nТип: {kind_label(kind)}\n\nНапиши назву, яку побачить студент. Наступним повідомленням надішлеш файл.\n/cancel — скасувати.")
    if action=="mat": return await show_course_material(chat,int(parts[2]))
    if action=="preview":
        m=db.course_material(int(parts[2]));
        if m: await send_course_material(chat,m)
        return await show_course_material(chat,int(parts[2]))
    if action=="rename":
        mid=int(parts[2]); course_title_flow[c.from_user.id]={"mode":"rename","material_id":mid}
        return await say(chat,"✏️ Надішли нову назву матеріалу одним повідомленням.\n/cancel — скасувати.")
    if action=="replace":
        mid=int(parts[2]); course_material_flow[c.from_user.id]={"mode":"replace","material_id":mid}
        return await say(chat,"🔄 Надішли новий файл. Поточний матеріал буде замінено, інші файли не зміняться.\n/cancel — скасувати.")
    if action=="archive":
        mid=int(parts[2]); m=db.course_material(mid)
        if m: db.update_course_material(mid,archived=0 if m["archived"] else 1)
        return await show_course_material(chat,mid)
    if action=="delete":
        mid=int(parts[2]); m=db.course_material(mid)
        if not m: return await say(chat,"Цей матеріал уже видалено.")
        return await say(chat,f"⚠️ <b>Підтверди видалення</b>\nБуде видалено тільки «{esc(m['title'])}». Інші матеріали та прогрес студентів не зміняться.",kb([[("🗑 Так, видалити",f"ca:deleteyes:{mid}")],[("Ні, повернутися",f"ca:mat:{mid}")]]))
    if action=="deleteyes":
        mid=int(parts[2]); m=db.course_material(mid)
        if m:
            no,topic=m["lesson_no"],m["topic_id"] or "lesson"; db.delete_course_material(mid)
            await say(chat,"🗑 Матеріал видалено. Інші файли залишилися без змін.")
            return await show_course_topic(chat,no,topic)


@router.message(F.text, lambda m: admin_user(m.from_user) and m.from_user.id in course_title_flow)
async def course_admin_text_input(m: Message):
    if not admin_user(m.from_user) or m.from_user.id not in course_title_flow: return
    if (m.text or "").startswith("/"): return
    state=course_title_flow.pop(m.from_user.id)
    if state["mode"]=="rename":
        mid=state["material_id"]
        if db.course_material(mid): db.update_course_material(mid,title=m.text.strip()[:180])
        return await show_course_material(m.chat.id,mid)
    state["title"]=m.text.strip()[:180] or "Матеріал без назви"
    course_material_flow[m.from_user.id]=state
    await say(m.chat.id,f"📤 Тепер надішли файл для «{esc(state['title'])}». Підійде відео, PDF, PPTX, DOCX, зображення або документ.")


@router.message(Command("admin", "course"))
async def cmd_admin(m: Message):
    if not is_admin(m):
        return
    await show_course_home(m.chat.id)


@router.message(Command("add"))
async def cmd_add(m: Message, command: CommandObject):
    """/add @нік | Ім'я | пакет  — можна кілька рядків одразу. Дублі не створюються."""
    if not is_admin(m):
        return
    lines = [ln for ln in (command.args or "").splitlines() if ln.strip()]
    if not lines:
        await say(m.chat.id, "Формат (по одному студенту в рядку):\n/add @нік | Ім’я | пакет\n"
                             "Пакет: self, curator, valeria. Якщо ніка нема: /add - | Ім’я | пакет")
        return
    out = []
    for ln in lines:
        p = [x.strip() for x in ln.split("|")]
        username = p[0] if p[0] not in ("", "-") else None
        name = p[1] if len(p) > 1 and p[1] else (username or "—")
        pkg = parse_pkg(p[2] if len(p) > 2 else "self")
        if not pkg:
            out.append(f"⚠️ {ln} — невідомий пакет")
            continue
        old = db.by_username(username)
        if old:
            db.set_field(old["id"], "package", pkg)
            out.append(f"↩️ #{old['id']} {username} вже є — оновив пакет: {pkg_label(pkg)}")
            continue
        sid, token = db.create_student(name, username, pkg, days=ACCESS_DAYS)
        if username:
            out.append(f"✅ #{sid} {esc(name)} (@{username.lstrip('@').lower()}) · {pkg_label(pkg)}")
        else:
            out.append(f"✅ #{sid} {esc(name)} · {pkg_label(pkg)} · без ніка, надішли посилання:\n{await link_for(token)}")
    me = await bot.get_me()
    out.append(f"\nСтудент просто відкриває бота: https://t.me/{me.username}")
    await say(m.chat.id, "\n".join(out))


@router.message(Command("students"))
async def cmd_students(m: Message):
    if not is_admin(m):
        return
    rows = db.all_students()
    if not rows:
        await say(m.chat.id, "Поки порожньо.")
        return
    lines = []
    for s in rows:
        st = "✅" if s["tg_id"] else "⏳"
        lines.append(f"{st} #{s['id']} {esc(s['name']) or '—'} {('@' + s['username']) if s['username'] else ''} "
                     f"· {pkg_label(s['package'])} · день {course_day(s)} · до {fmt_date(s['access_until'])}")
    chunk = ""
    for ln in lines:
        if len(chunk) + len(ln) > 3800:
            await say(m.chat.id, chunk)
            chunk = ""
        chunk += ln + "\n"
    await say(m.chat.id, chunk)
    await say(m.chat.id, "✅ = відкрив бота, ⏳ = ще не натиснув посилання")


def student_summary(s):
    ev = {e["key"] for e in db.events(s["id"])}
    lessons_done = sorted(k.split(":")[1] for k in ev if k.startswith("lesson_done:"))
    best_test = {}
    for r in db.finished_runs(s["id"], "test"):
        best_test[r["ref"]] = max(best_test.get(r["ref"], 0), r["score"])
    return lessons_done, best_test


@router.message(Command("student"))
async def cmd_student(m: Message, command: CommandObject):
    if not is_admin(m):
        return
    try:
        s = db.by_id(int(command.args))
    except (TypeError, ValueError):
        s = None
    if not s:
        await say(m.chat.id, "Формат: /student ID")
        return
    done, tests = student_summary(s)
    link = await link_for(s["token"]) if not s["tg_id"] else "—"
    await say(m.chat.id, (
        f"#{s['id']} {esc(s['name'])} @{s['username'] or '—'}\nПакет: {pkg_label(s['package'])}\n"
        f"Куратор: {s['curator'] or '—'}\nОплата: {fmt_date(s['paid_at'])} · доступ до {fmt_date(s['access_until'])}\n"
        f"Telegram ID: {s['tg_id'] or 'ще не підключився'}\nЗавершені уроки: {', '.join(done) or '—'}\n"
        f"Тести (кращий бал): {tests or '—'}\nПосилання: {link}"))


@router.message(Command("export"))
async def cmd_export(m: Message):
    if not is_admin(m):
        return
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["id", "name", "username", "email", "package", "curator", "tg_id", "paid_at",
                "access_until", "day", "lessons_done", "best_test", "note"])
    for s in db.all_students():
        done, tests = student_summary(s)
        w.writerow([s["id"], s["name"], s["username"], s["email"], pkg_label(s["package"]), s["curator"],
                    s["tg_id"], s["paid_at"], s["access_until"], course_day(s), " ".join(done),
                    json.dumps(tests, ensure_ascii=False), s["note"]])
    data = ("\ufeff" + buf.getvalue()).encode("utf-8")
    await bot.send_document(m.chat.id, BufferedInputFile(data, "students.csv"))


@router.message(Command("stats"))
async def cmd_stats(m: Message):
    if not is_admin(m):
        return
    rows = db.all_students()
    by_pkg = {}
    for s in rows:
        by_pkg[s["package"]] = by_pkg.get(s["package"], 0) + 1
    connected = sum(1 for s in rows if s["tg_id"])
    pk = ", ".join(f"{pkg_label(k)}: {v}" for k, v in by_pkg.items()) or "—"
    await say(m.chat.id, f"Усього: {len(rows)} · підключились: {connected}\n{pk}")


@router.message(Command("extend"))
async def cmd_extend(m: Message, command: CommandObject):
    if not is_admin(m):
        return
    try:
        sid, days = (command.args or "").split()
        s = db.by_id(int(sid))
        new = parse(s["access_until"]) + timedelta(days=int(days))
    except Exception:
        await say(m.chat.id, "Формат: /extend ID днів")
        return
    db.set_field(s["id"], "access_until", iso(new))
    await say(m.chat.id, f"Доступ #{s['id']} до {fmt_date(iso(new))}")


@router.message(Command("setpackage"))
async def cmd_setpackage(m: Message, command: CommandObject):
    if not is_admin(m):
        return
    try:
        sid, pk = (command.args or "").split(maxsplit=1)
        pkg = parse_pkg(pk)
        assert pkg and db.by_id(int(sid))
    except Exception:
        await say(m.chat.id, "Формат: /setpackage ID self|curator|valeria")
        return
    db.set_field(int(sid), "package", pkg)
    await say(m.chat.id, f"#{sid}: {pkg_label(pkg)}")


@router.message(Command("setcurator"))
async def cmd_setcurator(m: Message, command: CommandObject):
    if not is_admin(m):
        return
    try:
        sid, name = (command.args or "").split(maxsplit=1)
        assert db.by_id(int(sid))
    except Exception:
        await say(m.chat.id, "Формат: /setcurator ID ім’я")
        return
    db.set_field(int(sid), "curator", name)
    await say(m.chat.id, "Збережено.")


@router.message(Command("grouptext"))
async def cmd_grouptext(m: Message):
    if is_admin(m):
        await say(m.chat.id, T.ONB_0_8)


@router.message(Command("media"))
async def cmd_media(m: Message):
    if not is_admin(m):
        return
    have = ", ".join(f"{r['key']}" for r in db.all_media()) or "—"
    keys = ["onboarding", "sticker:hi", "sticker:mark_hi", "sticker:proud", "sticker:yay"]
    for no, (b, les) in sorted(content.lessons.items()):
        keys += [f"{no}.0", f"pdf:{no}"] + [it["id"] for it in les["items"]]
        keys += [les["levelup"]["id"], f"cheat:{no}", f"razbir:{no}"]
    missing = [k for k in keys if not db.get_media(k)]
    await say(m.chat.id, f"Завантажено: {have}\n\nЩе немає:\n{', '.join(missing) or '—'}\n\n"
                         "Додати: /setmedia КЛЮЧ, потім надішли файл.")


@router.message(Command("setmedia", "upload"))
async def cmd_setmedia(m: Message, command: CommandObject):
    if not is_admin(m):
        return
    key = (command.args or "").strip()
    if not key:
        await say(m.chat.id, "Формат: /setmedia 1.1 — і далі надішли відео/файл")
        return
    admin_pending_media[m.from_user.id] = key
    await say(m.chat.id, f"Чекаю файл для ключа «{key}»…")


@router.message(F.video | F.document | F.sticker | F.photo | F.video_note | F.animation)
async def on_admin_media(m: Message):
    if not is_admin(m):
        return
    # Upload/replacement started from the visual course editor.
    flow = course_material_flow.get(m.from_user.id)
    if flow:
        if m.video:
            file_type, fid = "video", m.video.file_id
        elif m.photo:
            file_type, fid = "photo", m.photo[-1].file_id
        elif m.sticker:
            file_type, fid = "sticker", m.sticker.file_id
        elif m.document:
            file_type, fid = "document", m.document.file_id
        elif m.animation:
            file_type, fid = "document", m.animation.file_id
        elif m.video_note:
            file_type, fid = "video", m.video_note.file_id
        else:
            return await say(m.chat.id, "Цей тип вкладення не підтримується. Надішли відео або файл-документ.")
        if flow["mode"] == "replace":
            mid=flow["material_id"]
            db.update_course_material(mid,file_id=fid,file_type=file_type)
            material=db.course_material(mid)
            course_material_flow.pop(m.from_user.id,None)
            await say(m.chat.id,"✅ Файл замінено. Назва та прив’язка до уроку збережені.")
            return await show_course_material(m.chat.id,mid)
        title=flow.get("title") or (m.document.file_name if m.document else None) or kind_label(flow["kind"])
        mid=db.add_course_material(flow["lesson"],flow["topic"],flow["kind"],title,fid,file_type)
        course_material_flow.pop(m.from_user.id,None)
        await say(m.chat.id, f"✅ <b>Матеріал збережено!</b>\nУрок {flow['lesson']:02d} → {esc(flow['topic'])}\n{esc(title)}")
        return await show_course_topic(m.chat.id,flow["lesson"],flow["topic"])

    builder = lesson_builder.get(m.from_user.id)
    if builder and builder.get("kind") == "test" and m.document:
        filename = (m.document.file_name or "").lower()
        if not filename.endswith(".txt"):
            await say(m.chat.id, "Для автоматичного перетворення на тест наразі надішли .txt або встав питання текстом у повідомлення. PDF/DOCX можна додати як матеріал уроку через /lessonbuilder.")
            return
        try:
            file = await bot.get_file(m.document.file_id)
            buf = io.BytesIO()
            await bot.download_file(file.file_path, destination=buf)
            raw = buf.getvalue().decode("utf-8-sig")
            questions = parse_teacher_test(raw)
        except Exception as e:
            log.exception("lesson test file parse failed: %s", e)
            await say(m.chat.id, "Не вдалося прочитати файл. Збережи його як звичайний UTF-8 .txt і надішли ще раз.")
            return
        if not questions:
            await say(m.chat.id, "Не знайшла питань у файлі. Перевір шаблон A)–D) та Correct: B.")
            return
        db.set_lesson_test(builder["lesson"], questions)
        admin_pending_test.discard(m.from_user.id)
        lesson_builder.pop(m.from_user.id, None)
        await say(m.chat.id, f"🎉 Готово! Імпортовано {len(questions)} питань для уроку {builder['lesson']}.")
        return
    if builder and builder.get("kind") not in (None, "test"):
        no, kind = builder["lesson"], builder["kind"]
        if m.video:
            media_kind, fid, ext = "video", m.video.file_id, "video"
        elif m.photo:
            media_kind, fid, ext = "photo", m.photo[-1].file_id, "photo"
        elif m.document:
            media_kind, fid = "document", m.document.file_id
            ext = (m.document.file_name or "file").rsplit(".", 1)[-1].lower()
        elif m.animation:
            media_kind, fid, ext = "document", m.animation.file_id, "animation"
        elif m.sticker:
            media_kind, fid, ext = "sticker", m.sticker.file_id, "sticker"
        else:
            media_kind, fid, ext = "video", m.video_note.file_id, "video"
        n = builder.get("count", 0) + 1
        key = f"lesson:{no}:{kind}:{n}"
        db.set_media(key, fid, media_kind)
        builder["count"] = n
        await say(m.chat.id, f"✅ Матеріал збережено: {kind} #{n}. Можеш додати ще або завершити.",
                  kb([[("Додати ще один матеріал", "lb:again"), ("Завершити", "lb:skip")]]))
        return
    key = admin_pending_media.pop(m.from_user.id, None)
    if not key:
        return
    if m.video:
        kind, fid = "video", m.video.file_id
    elif m.sticker:
        kind, fid = "sticker", m.sticker.file_id
    elif m.photo:
        kind, fid = "photo", m.photo[-1].file_id
    elif m.document:
        kind, fid = "document", m.document.file_id
    elif m.animation:
        kind, fid = "document", m.animation.file_id
    else:
        kind, fid = "video", m.video_note.file_id
    db.set_media(key, fid, kind)
    await say(m.chat.id, f"✅ «{key}» збережено ({kind}).")


def parse_teacher_test(raw: str):
    """Імпорт тесту: питання, 2–10 варіантів A)–J), Correct: літера або точний текст."""
    import re
    chunks = re.split(r"\n\s*\n+", raw.strip())
    result = []
    for chunk in chunks:
        lines = [x.strip() for x in chunk.splitlines() if x.strip()]
        if len(lines) < 4:
            continue
        question = re.sub(r"^(?:\d+[.)]\s*)", "", lines[0]).strip()
        opts = []
        correct_token = None
        explanation = ""
        for line in lines[1:]:
            m = re.match(r"^([A-J])[).:]\s*(.+)$", line, re.I)
            if m:
                opts.append((m.group(1).upper(), m.group(2).strip()))
                continue
            m = re.match(r"^(?:correct|правильна відповідь|відповідь)\s*:\s*(.+)$", line, re.I)
            if m:
                correct_token = m.group(1).strip()
                continue
            m = re.match(r"^(?:explanation|пояснення)\s*:\s*(.*)$", line, re.I)
            if m:
                explanation = m.group(1).strip()
        if not (2 <= len(opts) <= 10) or not correct_token:
            continue
        correct = None
        if re.fullmatch(r"[A-J]", correct_token, re.I):
            letter = correct_token.upper()
            correct = next((i for i, item in enumerate(opts) if item[0] == letter), None)
        if correct is None:
            normalized = re.sub(r"\s+", " ", correct_token).casefold()
            matches = [i for i, item in enumerate(opts)
                       if re.sub(r"\s+", " ", item[1]).casefold() == normalized]
            if len(matches) == 1:
                correct = matches[0]
        if question and correct is not None:
            result.append({"question": question, "options": [x[1] for x in opts],
                           "correct_option_id": correct, "explanation": explanation})
    return result


@router.message(Command("lessonbuilder"))
async def cmd_lessonbuilder(m: Message, command: CommandObject):
    if not is_admin(m):
        return
    try:
        no = int((command.args or "").strip())
        if no not in content.lessons:
            raise ValueError()
    except ValueError:
        await say(m.chat.id, "Формат: /lessonbuilder 1 (номер наявного уроку)")
        return
    lesson_builder[m.from_user.id] = {"lesson": no, "kind": None, "count": 0}
    await say(m.chat.id, f"🧩 <b>Матеріали до уроку {no}</b>\nОбери, що хочеш додати. Після кожного файлу можна додати ще або завершити.",
              kb([[("Презентація", "lb:presentation"), ("PDF / конспект", "lb:pdf")],
                  [("Відео", "lb:video"), ("Квіз", "lb:quiz")],
                  [("Додатковий файл", "lb:extra")], [("Пропустити / завершити", "lb:skip")]]))


@router.callback_query(F.data.startswith("lb:"))
async def cb_lessonbuilder(c: CallbackQuery):
    await c.answer()
    if c.from_user.id not in ADMIN_IDS and (c.from_user.username or "").lower().lstrip("@") not in ADMIN_USERNAMES:
        return
    state = lesson_builder.get(c.from_user.id)
    if not state:
        await say(c.message.chat.id, "Спочатку запусти /lessonbuilder НОМЕР")
        return
    action = c.data.split(":", 1)[1]
    if action == "skip":
        lesson_builder.pop(c.from_user.id, None)
        await say(c.message.chat.id, "✅ Налаштування матеріалів завершено. Урок і наявний контент не змінено.")
        return
    if action == "again":
        state["kind"] = None
        await say(c.message.chat.id, "Що додаємо далі?", kb([[("Презентація", "lb:presentation"), ("PDF", "lb:pdf")],
            [("Відео", "lb:video"), ("Квіз", "lb:quiz")], [("Додатковий файл", "lb:extra")], [("Пропустити / завершити", "lb:skip")]]))
        return
    state["kind"] = action
    labels = {"presentation": "презентацію (PDF або PPTX)", "pdf": "PDF / конспект", "video": "відео", "quiz": "файл квізу (.txt або JSON)", "extra": "додатковий файл"}
    await say(c.message.chat.id, f"Надішли {labels[action]}. Після завантаження зможеш додати ще один матеріал або завершити.",
              kb([[("Додати ще один матеріал", "lb:again"), ("Завершити", "lb:skip")]]))


@router.callback_query(F.data == "lb:again")
async def cb_lessonbuilder_again(c: CallbackQuery):
    await c.answer()
    if c.from_user.id not in lesson_builder:
        return
    state = lesson_builder[c.from_user.id]
    state["kind"] = None
    await say(c.message.chat.id, "Що додаємо далі?", kb([[("Презентація", "lb:presentation"), ("PDF", "lb:pdf")],
        [("Відео", "lb:video"), ("Квіз", "lb:quiz")], [("Додатковий файл", "lb:extra")], [("Пропустити / завершити", "lb:skip")]]))


@router.message(Command("lesson_test"))
async def cmd_lesson_test(m: Message, command: CommandObject):
    if not is_admin(m):
        return
    try:
        no = int((command.args or "").strip())
        if no not in content.lessons:
            raise ValueError()
    except ValueError:
        await say(m.chat.id, "Формат: /lesson_test 1")
        return
    admin_pending_test.add(m.from_user.id)
    lesson_builder[m.from_user.id] = {"lesson": no, "kind": "test", "count": 0}
    await say(m.chat.id, "Надішли тест одним повідомленням або .txt-файлом.\n\nФормат кожного питання:\nПитання\nA) Варіант 1\nB) Варіант 2\nC) Варіант 3\nD) Варіант 4\nCorrect: B\nExplanation: коротке пояснення\n\nМіж питаннями — порожній рядок. Правильна відповідь обов'язкова.")


@router.callback_query(F.data.startswith("customtest:"))
async def cb_custom_test(c: CallbackQuery):
    await c.answer()
    stu = await gate(c.from_user.id, c.message.chat.id)
    if not stu:
        return
    no = int(c.data.split(":", 1)[1])
    if not lesson_open(stu, no):
        await say(c.message.chat.id, T.LOCKED)
        return
    questions = db.get_lesson_test(no)
    if not questions:
        await say(c.message.chat.id, "Тест ще не додано.")
        return
    await start_quiz(c.message.chat.id, stu, "lesson_test", no, questions,
                     "📝 <b>Підсумковий тест</b>\n{n} питань. Обирай правильну відповідь!")


@router.message(Command("testme"))
async def cmd_testme(m: Message, command: CommandObject):
    if not is_admin(m):
        return
    pkg = parse_pkg(command.args or "self") or "self"
    old = db.by_tg(m.from_user.id)
    if old:
        db.delete_student(old["id"])
    sid, _ = db.create_student(m.from_user.full_name, m.from_user.username, pkg, tg_id=m.from_user.id,
                               days=ACCESS_DAYS)
    await send_onboarding_start(m.chat.id, db.by_id(sid))


@router.message(Command("shift"))
async def cmd_shift(m: Message, command: CommandObject):
    if not is_admin(m):
        return
    stu = db.by_tg(m.from_user.id)
    try:
        n = int(command.args)
        assert stu
    except Exception:
        await say(m.chat.id, "Спочатку /testme, потім /shift N (скільки днів прокрутити вперед).")
        return
    db.set_field(stu["id"], "paid_at", iso(parse(stu["paid_at"]) - timedelta(days=n)))
    await say(m.chat.id, f"Прокрутив розклад на {n} дн. Події прийдуть протягом хвилини.")


@router.message(Command("resetme"))
async def cmd_resetme(m: Message):
    if not is_admin(m):
        return
    stu = db.by_tg(m.from_user.id)
    if stu:
        db.delete_student(stu["id"])
    await say(m.chat.id, "Скинуто. Натисни /start, щоб пройти як новий студент.")


@router.message(F.text)
async def on_admin_test_text(m: Message):
    if not is_admin(m) or m.from_user.id not in admin_pending_test:
        return
    if (m.text or "").startswith("/"):
        return
    state = lesson_builder.get(m.from_user.id, {})
    no = state.get("lesson")
    questions = parse_teacher_test(m.text or "")
    if not questions:
        await say(m.chat.id, "Не вдалося розпізнати питання. Перевір формат A)–D) та рядок Correct: B. Надішли тест ще раз або /cancel.")
        return
    db.set_lesson_test(no, questions)
    admin_pending_test.discard(m.from_user.id)
    lesson_builder.pop(m.from_user.id, None)
    await say(m.chat.id, f"🎉 Готово! Збережено {len(questions)} питань для уроку {no}. Після завершення уроку студент побачить кнопку підсумкового тесту, а бот автоматично перевірятиме відповіді.")


@router.message(Command("cancel"))
async def cmd_cancel_admin_flow(m: Message):
    if not is_admin(m):
        return
    admin_pending_test.discard(m.from_user.id)
    lesson_builder.pop(m.from_user.id, None)
    admin_pending_media.pop(m.from_user.id, None)
    course_material_flow.pop(m.from_user.id, None)
    course_title_flow.pop(m.from_user.id, None)
    await say(m.chat.id, "Дію скасовано. Наявні уроки та дані студентів не змінено.")


async def health(_):
    return web.Response(text="ok")


async def main():
    app = web.Application()
    app.router.add_get("/", health)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()
    dp = Dispatcher()
    dp.include_router(router)
    asyncio.create_task(scheduler())
    await bot.delete_webhook(drop_pending_updates=False)
    log.info("Бот запущено")
    await dp.start_polling(bot, allowed_updates=["message", "callback_query", "poll_answer"])


if __name__ == "__main__":
    asyncio.run(main())
