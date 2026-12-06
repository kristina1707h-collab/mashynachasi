"""Команди менеджерки / Валерії / кураторів. Повний список — /admin."""
import csv
import io
import json
import re
from datetime import datetime, timedelta

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import BufferedInputFile, CallbackQuery, Message, ReactionTypeEmoji
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import delete, select

from .. import texts as T
from ..common import IsAdmin, IsStaff, RelayReply, access_state, apply_commands, main_menu, safe_send, send_sticker_for
from ..config import settings
from ..course import BLOCKS, LESSONS, PACKAGES, QUIZZES, access_end, day_number, has_support, open_blocks, package_title, status_of
from ..db import ContentItem, Relay, Setting, Staff, Student, utcnow
from ..services import (build_stats, deep_link, esc, find_students, fmt_date, get_setting, issue_student,
                        seats_limit, seats_taken, set_setting, staff_name, student_card, admin_ids)
from .. import stickers as SK
from .guest import bind_and_welcome

router = Router()
PKGS = "|".join(PACKAGES)


class Issue(StatesGroup):
    info = State()


class Upload(StatesGroup):
    files = State()
    catname = State()


class Broadcast(StatesGroup):
    confirm = State()


class SetText(StatesGroup):
    value = State()


class SetSticker(StatesGroup):
    wait = State()


HELP = (
    "⚙️ <b>Додатково</b> (усе основне — кнопками в /admin)\n\n"
    "<b>Доступи</b>\n/issue [self|curator|valeria] [Імʼя @instagram] — видати код після оплати\n"
    "/students [пакет] — список · /student &lt;id|імʼя|@нік&gt; — картка · /stats — цифри\n"
    "/set &lt;id&gt; &lt;поле&gt; &lt;значення&gt; — name, instagram, amount, country, tz, source, upsell, notes, curator, package, calls, paid_at\n"
    "/extend &lt;id&gt; &lt;днів&gt; · /block &lt;id&gt; · /unblock &lt;id&gt; · /calldone &lt;id&gt; · /export — CSV таблиця студентів\n"
    "/seats [число] — місця «З Валерією»\n\n"
    "<b>Контент</b>\n/upload — потім кидай файли <i>MCh_Урок01_….pdf</i> (імʼя → урок і тип автоматично)\n"
    "/upload &lt;блок&gt; &lt;урок&gt; &lt;lesson|video|audio|exercises|answers|table&gt; — вручну · /done — вийти\n"
    "/content [урок] — список · /delcontent &lt;id&gt;\n\n"
    "<b>Стиль і стікери</b>\n/texts — усі тексти · /settext &lt;ключ&gt; · /resettext &lt;ключ&gt;\n"
    "/makepack — створити стікерпак «Машина часів від GOTit» і підключити 13 стікерів до подій\n"
    "/stickers [on|off|test] — статус, вимкнути/увімкнути, показати всі · /setsticker &lt;подія&gt; — свій стікер для події\n\n"
    "<b>Команда</b>\n/staff · /addstaff &lt;tg_id&gt; &lt;manager|curator|valeria&gt; &lt;імʼя&gt; [admin] · /rmstaff &lt;tg_id&gt;\n\n"
    "<b>Тестування</b>\n/setup — перевірка готовності · /testas &lt;self|curator|valeria&gt; — стати оплаченим студентом · /guest — повернутись у вигляд «не оплатив»\n"
    "/shift &lt;id&gt; &lt;днів&gt; — «перемотати» час, щоб побачити нові блоки й автоповідомлення\n"
    "/broadcast [all|self|curator|valeria] текст — розсилка студентам"
)


def panel_kb():
    kb = InlineKeyboardBuilder()
    for t, d in [("🆕 Видати доступ", "adm:issue"), ("👥 Студенти", "adm:students"),
                 ("📚 Уроки та матеріали", "adm:content"), ("📊 Статистика", "adm:stats"),
                 ("✅ Готовність до старту", "adm:setup"), ("🎨 Стікери", "adm:stickers"), ("⚙️ Додатково", "adm:help")]:
        kb.button(text=t, callback_data=d)
    kb.adjust(2, 2, 2, 1)
    return kb.as_markup()


@router.message(Command("admin", "help"), IsStaff())
async def admin_help(message: Message, staff: Staff):
    if staff.is_admin:
        await message.answer("🛠 <b>Панель «Машини часів»</b>\nОбирай дію 👇", reply_markup=panel_kb())
    else:
        await message.answer("Ти куратор 💜 Домашки приходять сюди. Щоб відповісти студенту — просто зроби <b>реплай</b> "
                             "на його повідомлення (текст, голосове чи файл).")


STUDENTS_PAGE_SIZE = 12


async def _students_kb(session, page: int = 0):
    from sqlalchemy import func
    total = int(await session.scalar(select(func.count()).select_from(Student).where(Student.is_test == False)) or 0)  # noqa: E712
    pages = max(1, (total + STUDENTS_PAGE_SIZE - 1) // STUDENTS_PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    rows = (await session.execute(select(Student).where(Student.is_test == False)  # noqa: E712
                                  .order_by(Student.id.desc()).offset(page * STUDENTS_PAGE_SIZE)
                                  .limit(STUDENTS_PAGE_SIZE))).scalars().all()
    now = utcnow()
    kb = InlineKeyboardBuilder()
    for r in rows:
        stt = "⏳ не активовано" if not r.tg_id else status_of(r.paid_at, now, r.extra_days, r.blocked)
        kb.button(text=f"{PACKAGES[r.package]['emoji']} {r.display} · {stt}"[:60], callback_data=f"stu:{r.id}")
    if page > 0:
        kb.button(text="⬅️ Назад", callback_data=f"stp:{page-1}")
    if page + 1 < pages:
        kb.button(text="Далі ➡️", callback_data=f"stp:{page+1}")
    kb.adjust(1)
    return rows, kb.as_markup(), page, pages, total


@router.callback_query(F.data.startswith("stp:"), IsAdmin())
async def cb_students_page(cb: CallbackQuery, session):
    page = int(cb.data.split(":")[1])
    rows, kb, page, pages, total = await _students_kb(session, page)
    await cb.answer()
    await cb.message.edit_text(f"👥 <b>Студенти</b> · {total} загалом · сторінка {page+1}/{pages}\nНатисни на студента:", reply_markup=kb)


def _card_kb(st: Student):
    kb = InlineKeyboardBuilder()
    kb.button(text="➕ +30 днів доступу", callback_data=f"sa:ext:{st.id}")
    kb.button(text="✅ Розблокувати" if st.blocked else "🚫 Заблокувати", callback_data=f"sa:blk:{st.id}")
    if has_support(st.package):
        kb.button(text="📞 Дзвінок проведено (+1)", callback_data=f"sa:call:{st.id}")
    kb.adjust(1)
    return kb.as_markup()


@router.callback_query(F.data.startswith("stu:"), IsAdmin())
async def cb_student(cb: CallbackQuery, session):
    st = await session.get(Student, int(cb.data.split(":")[1]))
    await cb.answer()
    if st:
        await cb.message.answer(await student_card(session, st), reply_markup=_card_kb(st))


@router.callback_query(F.data.startswith("sa:"), IsAdmin())
async def cb_student_action(cb: CallbackQuery, session):
    _, act, sid = cb.data.split(":")
    st = await session.get(Student, int(sid))
    if not st:
        return await cb.answer("Не знайшла", show_alert=True)
    if act == "ext":
        st.extra_days += 30
    elif act == "blk":
        st.blocked = not st.blocked
    elif act == "call":
        st.calls_used += 1
    await cb.answer("Готово ✅")
    await cb.message.edit_text(await student_card(session, st), reply_markup=_card_kb(st))


async def _coverage(session) -> str:
    c = await _counts(session)
    labels = {**SLOT_LABEL, **await _cats(session)}
    lines = ["📥 <b>Контент</b>"]
    for n in range(1, LESSONS + 1):
        parts = [f"{labels.get(k, k).split(' ')[0]}{v}" for (l, k), v in sorted(c.items()) if l == n]
        lines.append(f"Блок {(n + 1) // 2} · заняття {(n - 1) % 2 + 1}: " + (" ".join(parts) or "▫️ порожньо"))
    for b in range(1, BLOCKS + 1):
        lines.append(f"🧪 Тест {b}: {len(QUIZZES.get(str(b)) or [])} питань")
    lines.append(f"Таблиця часів: {'✅' if c.get((0, 'table')) else '▫️'}")
    lines.append("\nДодати/змінити: /upload · список: /content")
    return "\n".join(lines)


async def _readiness(session) -> str:
    ok = lambda c: "✅" if c else "⚠️"  # noqa: E731
    rows = (await session.execute(select(ContentItem))).scalars().all()
    have = {}
    for r in rows:
        have.setdefault(r.lesson, set()).add(r.kind)
    staff = (await session.execute(select(Staff))).scalars().all()
    from ..course import QUIZZES
    from ..db import Setting
    n_pack, pack_nm = await SK.pack_status(session)
    b1 = all("lesson" in have.get(n, set()) for n in (1, 2))
    lines = ["✅ <b>Готовність до старту</b>", "",
             f"{ok(settings.DIRECT_URL)} Кнопка «Як отримати доступ» (DIRECT_URL)",
             f"{ok(any(s.role == 'valeria' for s in staff))} Валерія додана як <code>valeria</code> (/addstaff) — для пакета «З Валерією»",
             f"{ok(any(s.role == 'curator' for s in staff))} Є хоча б один куратор (/addstaff) — для пакета «З куратором»",
             f"{ok(b1)} Блок 1: PDF уроків 1–2 завантажені (до першої оплати!)",
             f"{ok(sum(1 for n in range(1, LESSONS + 1) if 'lesson' in have.get(n, set())) == LESSONS)} Усі {LESSONS} уроків мають PDF "
             f"({sum(1 for n in range(1, LESSONS + 1) if 'lesson' in have.get(n, set()))}/{LESSONS})",
             f"{ok(sum(1 for n in range(1, LESSONS + 1) if 'cheatsheet' in have.get(n, set())) == LESSONS)} Шпаргалки після уроків "
             f"({sum(1 for n in range(1, LESSONS + 1) if 'cheatsheet' in have.get(n, set()))}/{LESSONS})",
             f"{ok(sum(1 for n in range(1, LESSONS + 1) if 'answers' in have.get(n, set())) == LESSONS)} Розбори уроків — приходять наступного дня "
             f"({sum(1 for n in range(1, LESSONS + 1) if 'answers' in have.get(n, set()))}/{LESSONS})",
             f"{ok('table' in have.get(0, set()))} Шаблон таблиці часів",
             f"{ok(len(QUIZZES) >= BLOCKS)} Тести блоків (/upload → 🧪) ({len(QUIZZES)}/{BLOCKS})",
             f"{ok(settings.CALL_BOOKING_URL)} Календар дзвінків (CALL_BOOKING_URL; без нього — запит текстом)",
             f"{ok(settings.EXTEND_URL and settings.WORKBOOK_URL)} Посилання «Ще більше» (EXTEND_URL, WORKBOOK_URL, GRAMMAR_URL)",
             f"{ok(settings.FEEDBACK_URL)} Форма відгуку (FEEDBACK_URL; без неї відгук збирається в боті)",
             f"{ok(settings.PAYMENT_WEBHOOK_SECRET)} Вебхук оплати (PAYMENT_WEBHOOK_SECRET)",
             f"{ok(n_pack == len(SK.CATALOG))} Стікерпак підключено: {n_pack}/{len(SK.CATALOG)} (/makepack)",
             "", "Далі: протестуй обидва вигляди (👀 / 🧪 у /admin), зроби тестову покупку кожного пакета."]
    return "\n".join(lines)


@router.message(Command("setup"), IsAdmin())
async def cmd_setup(message: Message, session):
    await message.answer(await _readiness(session))


@router.callback_query(F.data.startswith("adm:"), IsAdmin())
async def cb_panel(cb: CallbackQuery, session, bot: Bot, state: FSMContext):
    act = cb.data[4:]
    await cb.answer()
    m = cb.message
    if act == "issue":
        kb = InlineKeyboardBuilder()
        for k in PACKAGES:
            kb.button(text=package_title(k), callback_data=f"iss:{k}")
        kb.adjust(1)
        await m.answer("Який пакет оплатили?", reply_markup=kb.as_markup())
    elif act == "students":
        rows, kb, page, pages, total = await _students_kb(session)
        await m.answer(f"👥 <b>Студенти</b> · {total} загалом · сторінка 1/{pages}\nНатисни на студента:" if rows else "Поки нікого. Видай перший доступ 🆕",
                       reply_markup=kb if rows else None)
    elif act == "upload":
        await _start_wizard(m, session, state)
    elif act == "stats":
        await m.answer(await build_stats(session))
    elif act == "content":
        await _start_wizard(m, session, state)
    elif act == "setup":
        await m.answer(await _readiness(session))
    elif act == "stickers":
        await m.answer(await _stickers_text(session))
    elif act == "help":
        await m.answer(HELP)
    elif act == "test":
        kb = InlineKeyboardBuilder()
        kb.button(text="👀 Як неоплачений", callback_data="tst:guest")
        for k in PACKAGES:
            kb.button(text=f"{package_title(k)} (оплачений)", callback_data=f"tst:{k}")
        kb.button(text="⏩ Перемотати +7 днів (наступний блок)", callback_data="tst:shift")
        kb.adjust(1)
        await m.answer("🧪 <b>Перевірка бота</b>\nОбери, у якій ролі хочеш побачити бота:", reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("tst:"), IsAdmin())
async def cb_testas(cb: CallbackQuery, session, bot: Bot):
    await cb.answer()
    what = cb.data.split(":")[1]
    if what == "guest":
        await _guest_mode(cb.from_user.id, session)
        from aiogram.types import ReplyKeyboardRemove
        return await cb.message.answer("Тепер ти для бота — людина, що не оплатила. Напиши /start 👇",
                                       reply_markup=ReplyKeyboardRemove())
    if what == "shift":
        st = (await session.execute(select(Student).where(Student.tg_id == cb.from_user.id, Student.is_test == True))  # noqa: E712
              ).scalars().first()
        if not st:
            return await cb.message.answer("Спочатку стань оплаченим студентом (кнопка вище) 🙂")
        st.paid_at -= timedelta(days=7)
        return await cb.message.answer(f"⏩ Тепер у тебе день {day_number(st.paid_at, utcnow())}. "
                                       "Нове автоповідомлення прийде за ≤5 хв, блоки вже відкриті в «📚 Мої уроки».")
    await _testas(bot, session, cb.message.chat.id, cb.from_user, what)


# ───────── видача доступів ─────────
def _parse_info(text: str) -> tuple[str, str]:
    ig = re.search(r"@[\w.]+", text)
    insta = ig.group(0) if ig else ""
    name = re.sub(r"@[\w.]+", "", text).strip(" ,-—")
    return name, insta


async def _do_issue(message: Message, session, bot: Bot, pkg: str, info: str) -> None:
    name, insta = _parse_info(info)
    st = await issue_student(session, pkg, name=name, instagram=insta, source="manual")
    await session.commit()
    link = deep_link(st.code)
    cur = esc(await staff_name(session, st.curator_tg_id)) if has_support(pkg) else "—"
    await message.answer(
        f"✅ Код видано · #{st.id} · {package_title(pkg)} · {st.amount} грн\n👩‍🏫 куратор: {cur}\n"
        f"Код: <code>{st.code}</code>\n\n<b>Скопіюй і надішли в Direct:</b>\n"
        f"<code>You DID it! 🎉 Оплату отримали. Ось твій квиток у «Машину часів» → {link}</code>")
    if pkg == "valeria":
        lim, taken = await seats_limit(session), await seats_taken(session)
        if taken >= lim:
            for a in await admin_ids(session):
                await safe_send(bot, a, f"⚠️ Місця «З Валерією»: {taken}/{lim}. Вимкни посилання Pay на цей пакет!")


@router.message(Command("issue"), IsAdmin())
async def cmd_issue(message: Message, command: CommandObject, session, bot: Bot, state: FSMContext):
    await state.clear()
    args = (command.args or "").split(maxsplit=1)
    if args and args[0] in PACKAGES:
        return await _do_issue(message, session, bot, args[0], args[1] if len(args) > 1 else "")
    kb = InlineKeyboardBuilder()
    for k in PACKAGES:
        kb.button(text=package_title(k), callback_data=f"iss:{k}")
    kb.adjust(1)
    await message.answer("Який пакет оплатили?", reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("iss:"), IsAdmin())
async def cb_issue(cb: CallbackQuery, state: FSMContext):
    await state.set_state(Issue.info)
    await state.update_data(pkg=cb.data.split(":")[1])
    await cb.message.answer("Напиши імʼя та @instagram одним повідомленням (або «-», щоб пропустити):")
    await cb.answer()


@router.message(Issue.info, IsAdmin())
async def issue_info(message: Message, session, bot: Bot, state: FSMContext):
    pkg = (await state.get_data())["pkg"]
    await state.clear()
    await _do_issue(message, session, bot, pkg, "" if (message.text or "").strip() == "-" else (message.text or ""))


# ───────── тестування ─────────
async def _guest_mode(uid: int, session) -> None:
    from sqlalchemy import update
    await session.execute(update(Student).where(Student.tg_id == uid, Student.is_test == True)  # noqa: E712
                          .values(tg_id=None))


async def _testas(bot: Bot, session, chat_id: int, user, pkg: str) -> None:
    from sqlalchemy import update
    from ..services import mark_sent
    st = await issue_student(session, pkg, name=user.first_name or "Тест", is_test=True, source="test")
    st.curator_tg_id = user.id if has_support(pkg) else None  # домашки й запити прийдуть тобі
    # Не відв'язуємо реальний профіль: тестовий запис новіший і буде обраний middleware.
    # Після /guest тестовий запис відв'яжеться, а реальний профіль автоматично повернеться.
    st.tg_id, st.tg_username = user.id, user.username or ""
    st.first_name, st.activated_at, st.last_active_at = user.first_name or "", utcnow(), utcnow()
    await mark_sent(session, st.id, "block_open:1")
    await session.commit()
    await bot.send_message(chat_id, f"🧪 Тестовий студент #{st.id} ({package_title(pkg)}). Нижче — те, що побачить оплачена людина.\n"
                                    f"/shift {st.id} 7 — відкрити наступний блок · /guest — вигляд «не оплатив».")
    await bind_and_welcome(bot, session, chat_id, user, st)


@router.message(Command("testas"), IsAdmin())
async def cmd_testas(message: Message, command: CommandObject, session, bot: Bot, state: FSMContext):
    await state.clear()
    pkg = (command.args or "").strip()
    if pkg not in PACKAGES:
        return await message.answer("Використання: /testas self | curator | valeria")
    await _testas(bot, session, message.chat.id, message.from_user, pkg)


@router.message(Command("guest"), IsStaff())
async def cmd_guest(message: Message, session, state: FSMContext):
    await state.clear()
    await _guest_mode(message.from_user.id, session)
    from aiogram.types import ReplyKeyboardRemove
    await message.answer("Ок, тепер ти для бота — людина, що не оплатила. Напиши /start 👇", reply_markup=ReplyKeyboardRemove())


@router.message(Command("shift"), IsAdmin())
async def cmd_shift(message: Message, command: CommandObject, session):
    try:
        sid, days = (command.args or "").split()
        st = await session.get(Student, int(sid))
        st.paid_at -= timedelta(days=int(days))
    except Exception:
        return await message.answer("Використання: /shift <id> <днів> (мінус днів від дати оплати)")
    await message.answer(f"⏩ #{st.id}: день {day_number(st.paid_at, utcnow())}. Автоповідомлення прийдуть за ≤5 хв.")


# ───────── студенти ─────────
@router.message(Command("students"), IsAdmin())
async def cmd_students(message: Message, command: CommandObject, session):
    rows, kb, page, pages, total = await _students_kb(session)
    await message.answer(f"👥 <b>Студенти</b> · {total} загалом · сторінка 1/{pages}\nНатисни на студента:" if rows else "Поки нікого.", reply_markup=kb if rows else None)


@router.message(Command("student"), IsAdmin())
async def cmd_student(message: Message, command: CommandObject, session):
    rows = await find_students(session, command.args or "")
    if not rows:
        return await message.answer("Не знайшла 🤔")
    for r in rows[:5]:
        await message.answer(await student_card(session, r))


@router.message(Command("stats"), IsAdmin())
async def cmd_stats(message: Message, session):
    await message.answer(await build_stats(session))


@router.message(Command("seats"), IsAdmin())
async def cmd_seats(message: Message, command: CommandObject, session):
    if command.args and command.args.strip().isdigit():
        await set_setting(session, "valeria_seats", command.args.strip())
    await message.answer(f"⭐ «З Валерією»: зайнято {await seats_taken(session)} з {await seats_limit(session)}")


@router.message(Command("set"), IsAdmin())
async def cmd_set(message: Message, command: CommandObject, session):
    try:
        sid, field, value = (command.args or "").split(maxsplit=2)
        st = await session.get(Student, int(sid))
        if field in ("amount", "calls", "curator"):
            attr = {"calls": "calls_used", "curator": "curator_tg_id", "amount": "amount"}[field]
            setattr(st, attr, int(value))
        elif field == "paid_at":
            st.paid_at = datetime.fromisoformat(value)
        elif field == "package":
            assert value in PACKAGES
            st.package = value
        elif field in ("name", "instagram", "country", "tz", "source", "upsell", "notes"):
            setattr(st, field, value)
        else:
            raise ValueError
    except Exception:
        return await message.answer("Використання: /set <id> <поле> <значення>. Поля — див. /admin")
    await message.answer("✅\n" + await student_card(session, st))


@router.message(Command("extend"), IsAdmin())
async def cmd_extend(message: Message, command: CommandObject, session):
    try:
        sid, days = (command.args or "").split()
        st = await session.get(Student, int(sid))
        st.extra_days += int(days)
    except Exception:
        return await message.answer("Використання: /extend <id> <днів>")
    await message.answer(f"✅ Доступ #{st.id} тепер до {fmt_date(access_end(st.paid_at, st.extra_days))}")


@router.message(Command("block", "unblock", "calldone"), IsAdmin())
async def cmd_flags(message: Message, command: CommandObject, session):
    try:
        st = await session.get(Student, int((command.args or "").strip()))
        if command.command == "block":
            st.blocked = True
        elif command.command == "unblock":
            st.blocked = False
        else:
            st.calls_used += 1
    except Exception:
        return await message.answer(f"Використання: /{command.command} <id>")
    await message.answer("✅\n" + await student_card(session, st))


@router.message(Command("export"), IsAdmin())
async def cmd_export(message: Message, session):
    rows = (await session.execute(select(Student).where(Student.is_test == False).order_by(Student.id))).scalars().all()  # noqa: E712
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["ID", "Імʼя", "Instagram", "Telegram", "Пакет", "Сума", "Дата оплати", "Країна", "Часовий пояс",
                "Куратор", "Джерело", "Статус", "Допродажі", "Дзвінків", "Код", "Активовано"])
    now = utcnow()
    for r in rows:
        w.writerow([r.id, r.name, r.instagram, f"@{r.tg_username}" if r.tg_username else r.tg_id or "", r.package, r.amount,
                    fmt_date(r.paid_at), r.country, r.tz, await staff_name(session, r.curator_tg_id), r.source,
                    status_of(r.paid_at, now, r.extra_days, r.blocked), r.upsell, r.calls_used, r.code, "так" if r.tg_id else "ні"])
    await message.answer_document(BufferedInputFile(buf.getvalue().encode("utf-8-sig"), filename="machina_students.csv"))


# ───────── команда ─────────
@router.message(Command("staff"), IsAdmin())
async def cmd_staff(message: Message, session):
    rows = (await session.execute(select(Staff))).scalars().all()
    await message.answer("\n".join(f"{s.tg_id} · {esc(s.name)} · {s.role}{' · admin' if s.is_admin else ''}" for s in rows) or "Порожньо")


@router.message(Command("addstaff"), IsAdmin())
async def cmd_addstaff(message: Message, command: CommandObject, session, bot: Bot):
    parts = (command.args or "").split()
    try:
        tg, role = int(parts[0]), parts[1]
        assert role in ("manager", "curator", "valeria")
        is_admin = parts[-1] == "admin"
        name = " ".join(parts[2:-1] if is_admin else parts[2:])
    except Exception:
        return await message.answer("Використання: /addstaff <tg_id> <manager|curator|valeria> <імʼя> [admin]")
    row = await session.get(Staff, tg)
    if row:
        row.role, row.name, row.is_admin = role, name, is_admin
    else:
        session.add(Staff(tg_id=tg, role=role, name=name, is_admin=is_admin))
    await session.commit()
    await apply_commands(bot)
    await message.answer("✅ Додано. Людина має написати боту /start, щоб бот міг їй писати.")


@router.message(Command("rmstaff"), IsAdmin())
async def cmd_rmstaff(message: Message, command: CommandObject, session):
    try:
        await session.execute(delete(Staff).where(Staff.tg_id == int(command.args.strip())))
    except Exception:
        return await message.answer("Використання: /rmstaff <tg_id>")
    await message.answer("✅ Видалено")


# ───────── контент ─────────
def _extract(m: Message):
    if m.video:
        return "video", m.video.file_id, m.video.file_name or ""
    if m.document:
        return "document", m.document.file_id, m.document.file_name or ""
    if m.audio:
        return "audio", m.audio.file_id, m.audio.file_name or m.audio.title or ""
    if m.voice:
        return "voice", m.voice.file_id, ""
    if m.photo:
        return "photo", m.photo[-1].file_id, ""
    return None


def _auto(ftype: str, text: str):
    low = text.lower()
    if "таблиц" in low or "table" in low or "tablic" in low:
        return 0, 0, "table"
    m = re.search(r"(?:урок|urok|lesson|l)[\s_\-]*0*(\d{1,2})", low)
    if not m:
        return None
    n = int(m.group(1))
    if ftype == "video":
        kind = "video"
    elif ftype in ("audio", "voice"):
        kind = "audio"
    elif any(w in low for w in ("шпарг", "shparg", "cheat")):
        kind = "cheatsheet"
    elif any(w in low for w in ("місі", "місій", "missi", "mission")):
        kind = "missions"
    elif any(w in low for w in ("розбір", "razbir", "answer", "key")):
        kind = "answers"
    elif any(w in low for w in ("вправ", "exerc", "practice")):
        kind = "exercises"
    else:
        kind = "lesson"
    return (n + 1) // 2, n, kind


# ───────── майстер «Додати матеріали» ─────────
# 3 блоки × 2 заняття. У занятті — скільки завгодно матеріалів у кількох категоріях (базові + свої).
# Усе, що надсилаєш, додається в порядку надсилання; підпис до файлу = те, що побачить студент.
SLOTS = [("lesson", "📄 PDF уроку"), ("video", "🎬 Відео"), ("audio", "🎧 Аудіо"), ("missions", "🎯 Місії від Марка"),
         ("exercises", "✏️ Вправи"), ("answers", "🔑 Розбір (наступного дня)"), ("cheatsheet", "🧾 Шпаргалка (після «Я зробив»)")]
SLOT_LABEL = dict(SLOTS)


async def _cats(session) -> dict:
    try:
        d = json.loads(await get_setting(session, "cats", "{}") or "{}")
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


async def _save_cats(session, cats: dict) -> None:
    await set_setting(session, "cats", json.dumps(cats, ensure_ascii=False))


async def _all_slots(session) -> list:
    return SLOTS + list((await _cats(session)).items())


async def _counts(session) -> dict:
    c: dict = {}
    for r in (await session.execute(select(ContentItem))).scalars():
        c[(r.lesson, r.kind)] = c.get((r.lesson, r.kind), 0) + 1
    return c


def _files_in(c: dict, n: int) -> int:
    return sum(v for (l, _), v in c.items() if l == n)


async def _view_pick(session):
    c = await _counts(session)
    total = sum(v for (l, _), v in c.items() if l > 0)
    kb = InlineKeyboardBuilder()
    for n in range(1, LESSONS + 1):
        k = _files_in(c, n)
        kb.button(text=f"{'✅' if k else '📘'} Блок {(n + 1) // 2} · заняття {(n - 1) % 2 + 1} · {k}", callback_data=f"w:l:{n}")
    for b in range(1, BLOCKS + 1):
        k = len(QUIZZES.get(str(b)) or [])
        kb.button(text=f"{'✅' if k else '🧪'} Тест {b} · {k}", callback_data=f"w:t:{b}")
    kb.button(text=f"{'✅' if c.get((0, 'table')) else '🗂'} Таблиця часів", callback_data="w:tb")
    kb.button(text="✅ Готово", callback_data="w:done")
    kb.adjust(*([2] * (LESSONS // 2)), BLOCKS, 1, 1)
    text = (f"📥 <b>Матеріали курсу</b> · усього файлів: {total}\n\n"
            "Обери заняття (або тест) 👇 Скільки файлів кинеш — стільки й збережеться, без обмежень, "
            "у тому порядку, в якому надсилаєш.")
    return text, kb.as_markup()


async def _view_lesson(session, n: int):
    c = await _counts(session)
    slots = await _all_slots(session)
    kb = InlineKeyboardBuilder()
    lines = [f"📘 <b>Блок {(n + 1) // 2} · заняття {(n - 1) % 2 + 1}</b> (урок {n}) — що вже є", ""]
    for k, label in slots:
        cnt = c.get((n, k), 0)
        lines.append(f"{'✅' if cnt else '▫️'} {label}" + (f" · {cnt}" if cnt else ""))
        kb.button(text=f"➕ {label}"[:60], callback_data=f"w:s:{n}:{k}")
    lines += ["", "Тисни категорію й кидай файли — по одному, скільки треба. Студент отримає їх у тому порядку, в якому ти їх кинула, "
              "а підпис до файлу — це те, що він побачить."]
    kb.button(text="🆕 Нова категорія", callback_data="w:cn")
    if len(slots) > len(SLOTS):
        kb.button(text="⚙️ Мої категорії (змінити/видалити)", callback_data="w:cm")
    kb.button(text="⬅ До списку", callback_data="w:pick")
    if n < LESSONS:
        kb.button(text=f"Заняття {n + 1} ➡", callback_data=f"w:l:{n + 1}")
    kb.adjust(*([1] * len(slots)), 1, *([1] if len(slots) > len(SLOTS) else []), 2)
    return "\n".join(lines), kb.as_markup()


async def _view_slot(session, n: int, kind: str):
    labels = {**SLOT_LABEL, **await _cats(session)}
    items = (await session.execute(select(ContentItem).where(
        ContentItem.lesson == n, ContentItem.kind == kind).order_by(ContentItem.id))).scalars().all()
    kb = InlineKeyboardBuilder()
    if items:
        kb.button(text="📋 Керувати файлами (видалити / замінити / пересунути)", callback_data=f"w:fm:{n}:{kind}")
        kb.button(text="↩️ Видалити останній", callback_data=f"w:u:{n}:{kind}")
    kb.button(text="✅ Готово — назад до заняття" if n else "✅ Готово", callback_data=f"w:l:{n}" if n else "w:pick")
    kb.adjust(1)
    where = "🗂 Таблиця часів" if kind == "table" else f"Заняття {n} · {labels.get(kind, kind)}"
    lst = "\n".join(f"{i}. {esc(it.title) or '—'}" for i, it in enumerate(items[-10:], max(1, len(items) - 9)))
    note = (f"\n\nДодано: <b>{len(items)}</b> (порядок як надсилала):\n{lst}\n\nКидай наступний 👇" if items
            else "\n\nКидай перший файл — підпис, який напишеш, побачить студент.")
    return f"📤 <b>{where}</b>{note}", kb.as_markup()


def _view_test(b: int, confirm: bool = False):
    n = len(QUIZZES.get(str(b)) or [])
    kb = InlineKeyboardBuilder()
    if confirm:
        kb.button(text=f"Так, очистити ({n})", callback_data=f"w:tcy:{b}")
        kb.button(text="Скасувати", callback_data=f"w:t:{b}")
        kb.adjust(2)
        return f"🗑 Точно очистити весь тест блоку {b} ({n} питань)?", kb.as_markup()
    if n:
        kb.button(text="📋 Керувати питаннями (видалити / замінити / пересунути)", callback_data=f"w:tm:{b}:0")
        kb.button(text="↩️ Видалити останнє питання", callback_data=f"w:tu:{b}")
        kb.button(text="🗑 Очистити тест", callback_data=f"w:tc:{b}")
    kb.button(text="✅ Готово", callback_data="w:pick")
    kb.adjust(1)
    return (f"🧪 <b>Тест блоку {b}</b> · питань: <b>{n}</b>\n\n"
            "Надсилай питання по одному як <b>вікторину</b>: 📎 → «Опитування» → увімкни «Режим вікторини» і познач правильну відповідь. "
            "Скільки питань кинеш — стільки й буде, у тому порядку, в якому надсилаєш. Дописати ще можна будь-коли: просто відкрий тест і кидай далі. Закінчила — «Готово»."), kb.as_markup()



PAGE = 10


def _short(t: str, n: int = 38) -> str:
    t = " ".join((t or "—").split())
    return t if len(t) <= n else t[:n - 1] + "…"


def _view_test_manage(b: int, page: int = 0, replacing: int | None = None):
    qs = QUIZZES.get(str(b)) or []
    pages = max(1, (len(qs) + PAGE - 1) // PAGE)
    page = max(0, min(page, pages - 1))
    kb = InlineKeyboardBuilder()
    lines = [f"📋 <b>Тест {b}</b> — питань: {len(qs)}", ""]
    for i in range(page * PAGE, min(len(qs), (page + 1) * PAGE)):
        lines.append(f"{i + 1}. {esc(_short(qs[i]['q'], 60))}")
        kb.button(text=f"🔄 {i + 1}", callback_data=f"w:tr:{b}:{i}")
        kb.button(text=f"🗑 {i + 1}", callback_data=f"w:td:{b}:{i}")
        kb.button(text=f"⬆ {i + 1}" if i else "·", callback_data=f"w:tp:{b}:{i}" if i else "w:noop")
    rows = [3] * (min(len(qs), (page + 1) * PAGE) - page * PAGE)
    nav = 0
    if page > 0:
        kb.button(text="⬅", callback_data=f"w:tm:{b}:{page - 1}"); nav += 1
    if page < pages - 1:
        kb.button(text="➡", callback_data=f"w:tm:{b}:{page + 1}"); nav += 1
    kb.button(text="➕ Додати ще питання", callback_data=f"w:t:{b}")
    kb.adjust(*rows, *([nav] if nav else []), 1)
    lines += ["", "🔄 — замінити (надішли нову вікторину), 🗑 — видалити, ⬆ — підняти вище."]
    if replacing is not None:
        lines.append(f"\n✍️ <b>Заміна питання {replacing + 1}:</b> надішли нову вікторину 👇")
    return "\n".join(lines), kb.as_markup()


async def _view_files(session, n: int, kind: str):
    labels = {**SLOT_LABEL, **await _cats(session)}
    items = (await session.execute(select(ContentItem).where(
        ContentItem.lesson == n, ContentItem.kind == kind).order_by(ContentItem.id))).scalars().all()
    kb = InlineKeyboardBuilder()
    lines = [f"📋 <b>{labels.get(kind, kind)}</b> · заняття {n} — файлів: {len(items)}", ""]
    for i, it in enumerate(items[:PAGE * 3], 1):
        lines.append(f"{i}. {esc(_short(it.title, 50))}")
        kb.button(text=f"🔄 {i}", callback_data=f"w:fr:{it.id}")
        kb.button(text=f"🗑 {i}", callback_data=f"w:fd:{it.id}")
        kb.button(text=f"⬆ {i}" if i > 1 else "·", callback_data=f"w:fu:{it.id}" if i > 1 else "w:noop")
    kb.button(text="⬅ Назад до додавання", callback_data=f"w:s:{n}:{kind}")
    kb.adjust(*([3] * min(len(items), PAGE * 3)), 1)
    lines += ["", "🔄 — замінити файл (надішли новий), 🗑 — видалити, ⬆ — підняти вище в черзі."]
    return "\n".join(lines), kb.as_markup()


async def _view_cats(session, confirm: str = ""):
    cats = await _cats(session)
    kb = InlineKeyboardBuilder()
    if confirm and confirm in cats:
        n = sum(v for (_, k), v in (await _counts(session)).items() if k == confirm)
        kb.button(text="Так, видалити", callback_data=f"w:cdy:{confirm}")
        kb.button(text="Скасувати", callback_data="w:cm")
        kb.adjust(2)
        return f"🗑 Видалити категорію «{esc(cats[confirm])}» разом з усіма її файлами ({n} шт.) у всіх заняттях?", kb.as_markup()
    for k, label in cats.items():
        kb.button(text=f"✏️ {label}"[:60], callback_data=f"w:cr:{k}")
        kb.button(text="🗑", callback_data=f"w:cd:{k}")
    kb.button(text="⬅ Назад", callback_data="w:pick")
    kb.adjust(*([2] * len(cats)), 1)
    return "⚙️ <b>Мої категорії</b>\n✏️ — перейменувати, 🗑 — видалити (разом з файлами).", kb.as_markup()


async def _render(bot: Bot, session, state: FSMContext, view: str, n: int = 0, kind: str = "", **kw) -> None:
    d = await state.get_data()
    if view == "pick":
        text, kb = await _view_pick(session)
    elif view == "lesson":
        text, kb = await _view_lesson(session, n)
    elif view == "test":
        text, kb = _view_test(n, kw.get("confirm", False))
    elif view == "cats":
        text, kb = await _view_cats(session, kw.get("confirm", ""))
    elif view == "tmanage":
        text, kb = _view_test_manage(n, kw.get("page", 0), kw.get("replacing"))
    elif view == "files":
        text, kb = await _view_files(session, n, kind)
    else:
        text, kb = await _view_slot(session, n, kind)
    try:
        await bot.edit_message_text(text, chat_id=d["cid"], message_id=d["mid"], reply_markup=kb)
    except Exception:
        pass  # «message is not modified» тощо


async def _start_wizard(target: Message, session, state: FSMContext) -> None:
    text, kb = await _view_pick(session)
    m = await target.answer(text, reply_markup=kb)
    await state.set_state(Upload.files)
    await state.update_data(mid=m.message_id, cid=m.chat.id, lesson=None, slot=None, replace=False, block=None)


@router.message(Command("upload"), IsAdmin())
async def cmd_upload(message: Message, session, state: FSMContext):
    await _start_wizard(message, session, state)


@router.message(Command("done"), IsStaff())
async def cmd_done(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Готово 👌")


def _guess_kind(ftype: str, text: str, have: dict, lesson: int) -> str:
    low = text.lower()
    if ftype == "video":
        return "video"
    if ftype in ("audio", "voice"):
        return "audio"
    if any(w in low for w in ("шпарг", "shparg", "cheat")):
        return "cheatsheet"
    if any(w in low for w in ("місі", "місій", "missi", "mission")):
        return "missions"
    if any(w in low for w in ("розбір", "razbir", "answer", "key")):
        return "answers"
    if any(w in low for w in ("вправ", "exerc", "practice")):
        return "exercises"
    return "lesson"


async def _save_quiz(session, b: int, qs: list) -> None:
    if qs:
        QUIZZES[str(b)] = qs
    else:
        QUIZZES.pop(str(b), None)
    await set_setting(session, f"quiz:{b}", json.dumps(qs, ensure_ascii=False))


@router.message(Upload.files, IsAdmin(), F.poll)
async def upload_poll(message: Message, session, bot: Bot, state: FSMContext):
    d = await state.get_data()
    b = d.get("block")
    if d.get("slot") != "test" or not b:
        return await message.answer("Це питання тесту 🧪 Щоб додати його, обери «Тест …» у списку вище 👆")
    p = message.poll
    if p.type != "quiz" or p.correct_option_id is None:
        return await message.answer("Потрібна саме вікторина з позначеною правильною відповіддю 🙏 "
                                    "Створи опитування в режимі вікторини (не пересилай чуже) і надішли сюди.")
    qs = list(QUIZZES.get(str(b)) or [])
    new_q = {"q": p.question, "options": [o.text for o in p.options], "correct": p.correct_option_id,
             "explanation": p.explanation or ""}
    ri = d.get("qreplace")
    if ri is not None and 0 <= ri < len(qs):
        qs[ri] = new_q
        await state.update_data(qreplace=None)
        await _save_quiz(session, b, qs)
        await message.answer(f"🔄 Питання {ri + 1} замінено ✅")
        return await _render(bot, session, state, "tmanage", b, page=ri // PAGE)
    qs.append(new_q)
    await _save_quiz(session, b, qs)
    try:
        await message.react([ReactionTypeEmoji(emoji="👍")])
    except Exception:
        await message.answer(f"✓ Питання {len(qs)} додано")
    await _render(bot, session, state, "test", b)


@router.message(Upload.files, IsAdmin())
async def upload_file(message: Message, session, bot: Bot, state: FSMContext):
    ex = _extract(message)
    if not ex:
        return await message.answer("Це не файл 🤔 Надішли PDF, відео чи аудіо (краще <i>як файл</i>) або тисни «Готово» вище.")
    ftype, fid, fname = ex
    d = await state.get_data()
    caption = message.caption or ""
    lesson, slot = d.get("lesson"), d.get("slot")
    if slot == "test":
        return await message.answer("Тут чекаю питання-вікторини 🧪 А файли — через «⬅ До списку» → заняття.")
    c = await _counts(session)
    if slot:                                   # обрано конкретну категорію
        kind = slot
    elif lesson:                               # обрано заняття — підбираю категорію
        kind = _guess_kind(ftype, f"{fname} {caption}", c, lesson)
    else:                                      # нічого не обрано — шукаю за назвою
        res = _auto(ftype, f"{fname} {caption}")
        if not res or res[1] > LESSONS:
            return await message.answer("Не зрозуміла, до якого заняття це 🤔 Обери його кнопкою в повідомленні вище 👆")
        _, lesson, kind = res
    if kind == "table":
        lesson = 0
    fr = d.get("freplace")
    if fr:                                      # заміна одного конкретного файлу (з «Керувати файлами»)
        it = await session.get(ContentItem, int(fr))
        if it:
            it.file_id, it.file_type = fid, ftype
            it.title = (caption or it.title)[:300]
            await state.update_data(freplace=None)
            await session.flush()
            await message.answer("🔄 Файл замінено ✅")
            return await _render(bot, session, state, "files", it.lesson, it.kind)
    if d.get("replace") and slot:
        await session.execute(delete(ContentItem).where(ContentItem.lesson == lesson, ContentItem.kind == kind))
        await state.update_data(replace=False)
    labels = {**SLOT_LABEL, **await _cats(session)}
    title = caption or re.sub(r"\.[A-Za-z0-9]{2,4}$", "", fname).replace("_", " ").replace("MCh ", "").strip()
    session.add(ContentItem(block=(lesson + 1) // 2 if lesson else 0, lesson=lesson, kind=kind,
                            title=(title or labels.get(kind, "Таблиця часів"))[:300], file_id=fid, file_type=ftype))
    await session.flush()
    try:
        await message.react([ReactionTypeEmoji(emoji="👍")])
    except Exception:
        await message.answer(f"✓ Збережено: заняття {lesson} · {kind}")
    if slot:
        await _render(bot, session, state, "slot", lesson, kind)
    elif lesson:
        await _render(bot, session, state, "lesson", lesson)
    else:
        await _render(bot, session, state, "pick")


@router.message(Upload.catname, IsAdmin(), F.text)
async def upload_catname(message: Message, session, bot: Bot, state: FSMContext):
    name = (message.text or "").strip()[:40]
    if not name or name.startswith("/"):
        return await message.answer("Напиши назву категорії текстом, напр. «📊 Презентація» ✍️")
    d = await state.get_data()
    cats = await _cats(session)
    mode = d.get("catmode") or "new"
    if mode == "new":
        k = "x" + str(max([int(x[1:]) for x in cats if x[1:].isdigit()] + [0]) + 1)
        cats[k] = name
    elif mode in cats:
        cats[mode] = name
    await _save_cats(session, cats)
    await state.set_state(Upload.files)
    await state.update_data(catmode=None)
    try:
        await message.react([ReactionTypeEmoji(emoji="👍")])
    except Exception:
        pass
    if d.get("lesson"):
        await _render(bot, session, state, "lesson", d["lesson"])
    else:
        await _render(bot, session, state, "pick")


@router.message(Upload.files, IsAdmin(), F.text)
async def upload_text(message: Message):
    await message.answer("Тут чекаю файли 📎 Обери заняття кнопками вище 👆 Вийти — «Готово».")


@router.callback_query(F.data.startswith("w:"), IsAdmin())
async def cb_wizard(cb: CallbackQuery, session, bot: Bot, state: FSMContext):
    parts = cb.data.split(":")
    await cb.answer()
    if parts[1] not in ("cn", "cr"):
        await state.set_state(Upload.files)
    await state.update_data(mid=cb.message.message_id, cid=cb.message.chat.id)
    act = parts[1]
    if act == "pick":
        await state.set_state(Upload.files)
        await state.update_data(lesson=None, slot=None, replace=False, block=None, catmode=None, qreplace=None, freplace=None)
        await _render(bot, session, state, "pick")
    elif act == "l":
        n = int(parts[2])
        await state.set_state(Upload.files)
        await state.update_data(lesson=n, slot=None, replace=False, block=None)
        await _render(bot, session, state, "lesson", n)
    elif act == "s":
        n, kind = int(parts[2]), parts[3]
        await state.set_state(Upload.files)
        await state.update_data(lesson=n, slot=kind, replace=False, block=None, freplace=None)
        await _render(bot, session, state, "slot", n, kind)
    elif act == "tb":
        await state.set_state(Upload.files)
        await state.update_data(lesson=0, slot="table", replace=False, block=None)
        await _render(bot, session, state, "slot", 0, "table")
    elif act == "u":                           # видалити останній файл категорії
        n, kind = int(parts[2]), parts[3]
        last = (await session.execute(select(ContentItem).where(
            ContentItem.lesson == n, ContentItem.kind == kind).order_by(ContentItem.id.desc()).limit(1))).scalars().first()
        if last:
            await session.delete(last)
            await session.flush()
        await _render(bot, session, state, "slot", n, kind)
    elif act in ("t", "tc", "tcy", "tu"):      # тести
        b = int(parts[2])
        await state.set_state(Upload.files)
        await state.update_data(lesson=0, slot="test", replace=False, block=b, qreplace=None)
        if act == "tu":
            qs = list(QUIZZES.get(str(b)) or [])
            if qs:
                await _save_quiz(session, b, qs[:-1])
        elif act == "tcy":
            await _save_quiz(session, b, [])
        await _render(bot, session, state, "test", b, confirm=(act == "tc"))
    elif act == "noop":
        pass
    elif act == "tm":                          # керування питаннями тесту
        b, page = int(parts[2]), int(parts[3])
        await state.update_data(lesson=0, slot="test", block=b, qreplace=None)
        await _render(bot, session, state, "tmanage", b, page=page)
    elif act in ("td", "tp", "tr"):
        b, i = int(parts[2]), int(parts[3])
        qs = list(QUIZZES.get(str(b)) or [])
        if 0 <= i < len(qs):
            if act == "td":
                qs.pop(i)
                await _save_quiz(session, b, qs)
            elif act == "tp" and i > 0:
                qs[i - 1], qs[i] = qs[i], qs[i - 1]
                await _save_quiz(session, b, qs)
            elif act == "tr":
                await state.update_data(lesson=0, slot="test", block=b, qreplace=i)
        await _render(bot, session, state, "tmanage", b, page=i // PAGE, replacing=i if act == "tr" else None)
    elif act == "fm":                          # керування файлами категорії
        n, kind = int(parts[2]), parts[3]
        await state.update_data(lesson=n, slot=kind, freplace=None)
        await _render(bot, session, state, "files", n, kind)
    elif act in ("fd", "fu", "fr"):
        it = await session.get(ContentItem, int(parts[2]))
        if not it:
            return await _render(bot, session, state, "pick")
        n, kind = it.lesson, it.kind
        if act == "fd":
            await session.delete(it)
            await session.flush()
        elif act == "fu":
            prev = (await session.execute(select(ContentItem).where(
                ContentItem.lesson == n, ContentItem.kind == kind, ContentItem.id < it.id
            ).order_by(ContentItem.id.desc()).limit(1))).scalars().first()
            if prev:
                for f in ("file_id", "file_type", "title", "created_at"):
                    a_, b_ = getattr(it, f), getattr(prev, f)
                    setattr(it, f, b_); setattr(prev, f, a_)
                await session.flush()
        else:
            await state.update_data(lesson=n, slot=kind, freplace=it.id)
            await cb.message.answer(f"✍️ Надішли новий файл для заміни: «{esc(_short(it.title))}».")
        await _render(bot, session, state, "files", n, kind)
    elif act in ("cn", "cr"):                  # нова категорія / перейменувати
        await state.set_state(Upload.catname)
        await state.update_data(catmode="new" if act == "cn" else parts[2])
        await cb.message.answer("✍️ Напиши назву категорії (можна з емодзі), напр. «📊 Презентація».")
    elif act == "cm":
        await _render(bot, session, state, "cats")
    elif act == "cd":
        await _render(bot, session, state, "cats", confirm=parts[2])
    elif act == "cdy":
        k = parts[2]
        cats = await _cats(session)
        cats.pop(k, None)
        await _save_cats(session, cats)
        await session.execute(delete(ContentItem).where(ContentItem.kind == k))
        await _render(bot, session, state, "cats" if cats else "pick")
    elif act == "done":
        await state.clear()
        await cb.message.edit_text(await _coverage(session) + "\n\nГотово 👌 Повернутись: /admin")


@router.message(Command("content"), IsAdmin())
async def cmd_content(message: Message, command: CommandObject, session):
    labels = {**SLOT_LABEL, **await _cats(session)}
    q = select(ContentItem).order_by(ContentItem.lesson, ContentItem.id)
    if command.args and command.args.strip().isdigit():
        q = q.where(ContentItem.lesson == int(command.args.strip()))
    rows = (await session.execute(q)).scalars().all()
    if not rows:
        return await message.answer("Матеріалів ще немає. Додати: /upload")
    await message.answer(f"📚 <b>Матеріали</b> — усього {len(rows)}. Нічого не обмежено: що завантажено, те й зберігається.")
    for i in range(0, len(rows), 15):
        chunk = rows[i:i + 15]
        kb = InlineKeyboardBuilder()
        for r in chunk:
            kb.button(text=f"🔄 Замінити #{r.id} · урок {r.lesson} · {labels.get(r.kind, r.kind)}"[:60], callback_data=f"cedit:{r.id}")
            kb.button(text=f"🗑 Видалити #{r.id}", callback_data=f"cdel:{r.id}")
        kb.adjust(1)
        body = "\n".join(f"#{r.id} · урок {r.lesson} · {r.kind} · {esc(r.title)}" for r in chunk)
        await message.answer(body[:3800], reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("cedit:"), IsAdmin())
async def cb_edit_content(cb: CallbackQuery, session, state: FSMContext):
    cid = int(cb.data.split(":")[1])
    item = await session.get(ContentItem, cid)
    if not item:
        return await cb.answer("Матеріал не знайдено", show_alert=True)
    await state.set_state(Upload.files)
    await state.update_data(mid=cb.message.message_id, cid=cb.message.chat.id, lesson=item.lesson,
                            slot=item.kind, replace=True)
    await cb.answer()
    await cb.message.answer(f"🔄 Надішли новий файл для заміни матеріалу #{cid} — {esc(item.title)}. Старий файл буде замінено.")


@router.callback_query(F.data.startswith("cdel:"), IsAdmin())
async def cb_delete_content(cb: CallbackQuery, session):
    cid = int(cb.data.split(":")[1])
    item = await session.get(ContentItem, cid)
    if not item:
        return await cb.answer("Матеріал уже видалено", show_alert=True)
    kb = InlineKeyboardBuilder()
    kb.button(text="Так, видалити", callback_data=f"cdelyes:{cid}")
    kb.button(text="Скасувати", callback_data="cdelno")
    kb.adjust(2)
    await cb.answer()
    await cb.message.answer(f"Точно видалити матеріал #{cid} — {esc(item.title)}?", reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("cdelyes:"), IsAdmin())
async def cb_delete_content_confirm(cb: CallbackQuery, session):
    cid = int(cb.data.split(":")[1])
    item = await session.get(ContentItem, cid)
    if item:
        title = item.title
        await session.delete(item)
        await session.flush()
        await cb.message.edit_text(f"🗑 Видалено матеріал #{cid}: {esc(title)}")
    await cb.answer("Готово")


@router.callback_query(F.data == "cdelno", IsAdmin())
async def cb_delete_content_cancel(cb: CallbackQuery):
    await cb.answer("Скасовано")
    await cb.message.edit_text("Видалення скасовано.")


@router.message(Command("delcontent"), IsAdmin())
async def cmd_delcontent(message: Message, command: CommandObject, session):
    try:
        await session.execute(delete(ContentItem).where(ContentItem.id == int(command.args.strip())))
    except Exception:
        return await message.answer("Використання: /delcontent <id>")
    await message.answer("✅ Видалено")


# ───────── тексти й стікери ─────────
@router.message(Command("texts"), IsAdmin())
async def cmd_texts(message: Message):
    keys = "\n".join(f"<code>{k}</code>" for k in T.DEFAULTS)
    await message.answer(f"Ключі текстів (змінити: /settext ключ):\n{keys}"[:4000])


@router.message(Command("settext"), IsAdmin())
async def cmd_settext(message: Message, command: CommandObject, state: FSMContext):
    key = (command.args or "").strip()
    if key not in T.DEFAULTS:
        return await message.answer("Невідомий ключ. Список — /texts")
    await state.set_state(SetText.value)
    await state.update_data(key=key)
    await message.answer(f"Поточний текст:\n\n<code>{esc(T._overrides.get(key) or T.DEFAULTS[key])}</code>\n\n"
                         "Надішли новий (HTML і {плейсхолдери} можна, лише не видаляй їх). /cancel — скасувати.")


@router.message(SetText.value, IsAdmin(), F.text)
async def settext_value(message: Message, session, state: FSMContext):
    if message.text.startswith("/cancel"):
        await state.clear()
        return await message.answer(T.tx("cancelled"))
    key = (await state.get_data())["key"]
    await state.clear()
    T.put_override(key, message.html_text)
    await set_setting(session, f"text:{key}", message.html_text)
    await message.answer("✅ Збережено. Дивись у боті.")


@router.message(Command("resettext"), IsAdmin())
async def cmd_resettext(message: Message, command: CommandObject, session):
    key = (command.args or "").strip()
    T.put_override(key, None)
    from ..db import Setting
    await session.execute(delete(Setting).where(Setting.key == f"text:{key}"))
    await message.answer("✅ Повернула стандартний текст.")


@router.message(Command("setsticker"), IsAdmin())
async def cmd_setsticker(message: Message, command: CommandObject, state: FSMContext, session):
    parts = (command.args or "").split()
    ev = parts[0] if parts else ""
    if ev in T.STICKER_EVENTS and len(parts) > 1 and parts[1] == "reset":
        await session.execute(delete(Setting).where(Setting.key == f"sticker:{ev}"))
        return await message.answer("✅ Повернула стікер за замовчуванням.")
    if ev not in T.STICKER_EVENTS:
        return await message.answer("Події (у дужках — стікер за замовчуванням з паку):\n"
                                    + "\n".join(f"<code>{k}</code> — {v} ({SK.BY_KEY[SK.EVENT_STICKER[k]].emoji} {SK.EVENT_STICKER[k]})"
                                                for k, v in T.STICKER_EVENTS.items())
                                    + "\n\nПриклад: /setsticker welcome, потім надішли будь-який стікер. "
                                      "Повернути стандартний: /setsticker welcome reset")
    await state.set_state(SetSticker.wait)
    await state.update_data(ev=ev)
    await message.answer("Надішли стікер 👇 (/cancel — скасувати)")


@router.message(SetSticker.wait, IsAdmin())
async def setsticker_value(message: Message, session, state: FSMContext):
    if not message.sticker:
        await state.clear()
        return await message.answer(T.tx("cancelled"))
    ev = (await state.get_data())["ev"]
    await state.clear()
    await set_setting(session, f"sticker:{ev}", message.sticker.file_id)
    await message.answer(f"✅ Стікер для «{T.STICKER_EVENTS[ev]}» збережено.")


@router.message(Command("makepack"), IsAdmin())
async def cmd_makepack(message: Message, session, bot: Bot):
    """Створює стікерпак із assets/stickers у Telegram і підключає всі 13 стікерів до подій бота."""
    await message.answer("⏳ Створюю стікерпак…")
    try:
        name, n, status = await SK.create_pack(bot, session, message.from_user.id)
    except Exception as e:   # noqa: BLE001
        return await message.answer(
            f"⚠️ Не вийшло створити пак: <code>{esc(str(e))}</code>\n\n"
            "Запасний шлях: у @Stickers /newpack, завантаж файли з assets/stickers (як файл), "
            "потім надішли тут стікери через /setsticker &lt;подія&gt;.")
    await message.answer(
        f"{'✅ Пак створено' if status == 'created' else '🔄 Пак уже існує — стікери підключено заново'}: {n}/{len(SK.CATALOG)}\n"
        f"Посилання для студентів: {SK.pack_url(name)}\n\n"
        "Тепер стікери приходять самі: привітання, новий блок, тест, домашка, розбір. Подивитись усі: /stickers test")


@router.message(Command("stickers"), IsAdmin())
async def cmd_stickers(message: Message, command: CommandObject, session, bot: Bot):
    arg = (command.args or "").strip().lower()
    if arg in ("off", "on"):
        await set_setting(session, "stickers_off", "1" if arg == "off" else "0")
        return await message.answer("🔕 Стікери вимкнено." if arg == "off" else "🔔 Стікери ввімкнено.")
    if arg == "test":
        for s in SK.CATALOG:
            fid = await get_setting(session, f"pack:{s.key}")
            if fid:
                await bot.send_sticker(message.chat.id, fid)
        return await message.answer("Це всі стікери паку ☝️")
    await message.answer(await _stickers_text(session))


async def _stickers_text(session) -> str:
    n, name = await SK.pack_status(session)
    off = await get_setting(session, "stickers_off") == "1"
    lines = [f"🎨 <b>Стікери</b> · {'🔕 вимкнено' if off else '🔔 увімкнено'}",
             f"Пак: {SK.pack_url(name) if name else 'ще не створено — /makepack'} · підключено {n}/{len(SK.CATALOG)}", ""]
    for ev, label in T.STICKER_EVENTS.items():
        custom = await get_setting(session, f"sticker:{ev}")
        lines.append(f"{SK.BY_KEY[SK.EVENT_STICKER[ev]].emoji} <code>{ev}</code> — {label}" + (" · ✏️ свій" if custom else ""))
    lines.append("\n/makepack — створити/оновити пак · /stickers on|off · /stickers test · /setsticker &lt;подія&gt;")
    return "\n".join(lines)


# ───────── розсилка ─────────
@router.message(Command("broadcast"), IsAdmin())
async def cmd_broadcast(message: Message, command: CommandObject, session, state: FSMContext):
    parts = (command.args or "").split(maxsplit=1)
    if not parts:
        return await message.answer("Використання: /broadcast [all|self|curator|valeria] текст")
    target, text = ("all", command.args) if parts[0] not in (*PACKAGES, "all") else (parts[0], parts[1] if len(parts) > 1 else "")
    q = select(Student).where(Student.tg_id.is_not(None), Student.blocked == False, Student.is_test == False)  # noqa: E712
    if target != "all":
        q = q.where(Student.package == target)
    ids = [s.tg_id for s in (await session.execute(q)).scalars() if access_state(s) == "ok"]
    await state.set_state(Broadcast.confirm)
    await state.update_data(ids=ids, text=text)
    kb = InlineKeyboardBuilder()
    kb.button(text=f"✅ Надіслати ({len(ids)})", callback_data="bc:yes")
    kb.button(text="✖ Скасувати", callback_data="bc:no")
    await message.answer(f"Отримувачів: {len(ids)}\n\n{text}", reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("bc:"), IsAdmin())
async def cb_broadcast(cb: CallbackQuery, bot: Bot, state: FSMContext):
    data = await state.get_data()
    await state.clear()
    if cb.data == "bc:no" or not data.get("ids"):
        await cb.message.answer(T.tx("cancelled"))
        return await cb.answer()
    import asyncio
    ok = 0
    for tid in data["ids"]:
        ok += await safe_send(bot, tid, data["text"], protect_content=True)
        await asyncio.sleep(0.05)
    await cb.message.answer(f"✅ Надіслано: {ok}/{len(data['ids'])}")
    await cb.answer()


# ───────── відповідь персоналу студенту (реплай) ─────────
@router.message(RelayReply())
async def staff_reply(message: Message, relay: Relay, session, bot: Bot):
    st = await session.get(Student, relay.student_id)
    if not st or not st.tg_id:
        return await message.answer("Студент ще не активував бот 🤔")
    label = {"hw": "💬 Відповідь на домашку", "support": "💬 Підтримка", "call": "📞 Щодо дзвінка",
             "feedback": "💜 Дякуємо за відгук"}.get(relay.kind, "💬")
    if relay.kind == "hw":
        await send_sticker_for(bot, session, st.tg_id, "hw_reply")
    await bot.send_message(st.tg_id, f"<b>{label}</b>")
    await bot.copy_message(st.tg_id, message.chat.id, message.message_id)
    try:
        await message.react([ReactionTypeEmoji(emoji="👍")])
    except Exception:
        await message.answer("✓ Надіслано")
