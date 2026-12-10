"""Адмінка: статистика, налаштування, сповіщення, адміністратори, резервні копії, відповіді в підтримку."""
import asyncio
from zoneinfo import ZoneInfo

from aiogram import F
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import BufferedInputFile

from . import db
from .admin_base import CANCEL, route, router
from .auth import admin_ids
from .ui import esc, kb, pager, safe_send, show

# ================= СТАТИСТИКА =================
@route("stats")
async def stats(cb, state):
    today = db.today()
    total = await db.qv("SELECT count(*) FROM users")
    active = await db.qv("SELECT count(*) FROM users WHERE status='active' AND (access_until IS NULL OR access_until>=$1)", today)
    expired = await db.qv("SELECT count(*) FROM users WHERE status='expired' OR (status='active' AND access_until<$1)", today)
    pending = await db.qv("SELECT count(*) FROM users WHERE status='pending'")
    lessons = await db.qv("SELECT count(*) FROM lessons WHERE published")
    done = await db.qv("SELECT count(*) FROM progress")
    avg_pct = await db.qv("""SELECT coalesce(avg(d),0) FROM (SELECT
        (SELECT count(*) FROM progress p JOIN lessons l ON l.id=p.lesson_id AND l.published WHERE p.user_id=u.id)::float
        / nullif($1::int,0) AS d FROM users u WHERE u.status='active') s""", lessons)
    avg_score = await db.qv("SELECT avg(score) FROM attempts WHERE finished_at IS NOT NULL")
    week = await db.qv("SELECT count(*) FROM users WHERE last_active > now() - interval '7 days'")
    hard = (await db.question_stats())[:5]
    hard_txt = "\n".join(f"• {esc(q[1][:45])} — {round(100 * q[2] / q[3])}% правильно" for q in hard) or "поки немає даних"
    text = (f"📊 <b>Статистика курсу</b>\n\nВсього учнів: {total}\nАктивні: {active}\n"
            f"Очікують доступу: {pending}\nДоступ завершився: {expired}\n\n"
            f"Уроків опубліковано: {lessons}\nВідміток про проходження: {done}\n"
            f"Середній % проходження: {round((avg_pct or 0) * 100)}%\n"
            f"Середній бал тестів: {round(avg_score) if avg_score is not None else '—'}%\n"
            f"Активні за 7 днів: {week}\n\n<b>Найскладніші питання</b>\n{hard_txt}")
    await show(cb, text, kb([("👥 Статистика по учнях", "a:users:0")], [("↩️ Назад", "a:menu")]))


# ================= НАЛАШТУВАННЯ =================
SETTINGS = [
    ("course_name", "📛 Назва курсу", "text"),
    ("course_desc", "📝 Опис курсу", "text"),
    ("duration_days", "⏳ Тривалість / термін доступу (днів)", "int"),
    ("send_hour", "🕒 Година розсилки за розкладом (0–23)", "hour"),
    ("timezone", "🌍 Часовий пояс", "tz"),
    ("welcome_text", "👋 Текст привітання ({course} = назва)", "text"),
    ("support_contact", "💬 Контакти підтримки", "text"),
    ("registration_mode", "📋 Реєстрація (за підтвердженням / відкрита)", "mode"),
    ("protect_content", "🔒 Заборона пересилання матеріалів", "toggle"),
]
TOGGLES = {"notif_schedule": "📅 Розсилка уроків за розкладом",
           "notif_remind": "⏰ Нагадування про незавершені уроки",
           "notif_expire": "⌛ Попередження про закінчення доступу"}


def short(v):
    v = str(v)
    return v if len(v) < 28 else v[:25] + "…"


@route("set")
async def settings(cb, state):
    btns = []
    for key, name, typ in SETTINGS:
        v = db.S.get(key, "")
        if typ == "toggle":
            v = "увімк" if v == "1" else "вимк"
        elif typ == "mode":
            v = "за підтвердженням" if v == "approval" else "відкрита"
        btns.append([(f"{name}: {short(v)}", f"a:tg:{key}:set" if typ in ("toggle", "mode") else f"a:sv:{key}")])
    await show(cb, "⚙️ <b>Налаштування проєкту</b>\nНатисніть на пункт, щоб змінити:",
               kb(*btns, [("↩️ Назад", "a:menu")]))


@route("tg")
async def toggle(cb, state, key, back):
    if key == "registration_mode":
        new = "open" if db.S[key] == "approval" else "approval"
    else:
        new = "0" if db.S.get(key) == "1" else "1"
    await db.set_setting(key, new)
    await db.audit(cb.from_user.id, "setting", f"{key}={new}")
    await (settings if back == "set" else notif)(cb, state)


class SetForm(StatesGroup):
    value = State()


@route("sv")
async def setting_edit(cb, state, key):
    await state.set_state(SetForm.value)
    await state.update_data(key=key)
    name = next(n for k, n, _ in SETTINGS if k == key)
    await show(cb, f"{name}\n\nЗараз: <code>{esc(db.S.get(key, ''))}</code>\n\nВведіть нове значення:",
               kb([("❌ Скасувати", "a:set")]))


@router.message(SetForm.value, F.text)
async def setting_save(m, state, bot):
    d = await state.get_data()
    key, t = d["key"], m.text.strip()
    typ = next(ty for k, _, ty in SETTINGS if k == key)
    if typ == "int" and not (t.isdigit() and int(t) > 0):
        return await m.answer("Потрібне додатне число.")
    if typ == "hour" and not (t.isdigit() and 0 <= int(t) <= 23):
        return await m.answer("Число від 0 до 23.")
    if typ == "tz":
        try:
            ZoneInfo(t)
        except Exception:
            return await m.answer("Невідомий часовий пояс. Приклад: Europe/Kyiv")
    await db.set_setting(key, t)
    await state.clear()
    await db.audit(m.from_user.id, "setting", f"{key}={t[:60]}")
    if key in ("send_hour", "timezone"):
        from . import scheduler
        scheduler.plan(bot)
    await m.answer("✅ Збережено.", reply_markup=kb([("⚙️ До налаштувань", "a:set")]))


# ================= СПОВІЩЕННЯ =================
@route("notif")
async def notif(cb, state):
    btns = [[(f"{'✅' if db.S.get(k) == '1' else '⬜'} {n}", f"a:tg:{k}:notif")] for k, n in TOGGLES.items()]
    await show(cb, "🔔 <b>Сповіщення</b>\n\nАвтоматичні сповіщення надсилаються щодня о "
                   f"{db.S['send_hour']}:00 ({db.S['timezone']}).", kb(
        *btns, [("📣 Розсилка всім активним", "a:bc")], [("⏰ Нагадати зараз", "a:remnow")],
        [("↩️ Назад", "a:menu")]))


@route("remnow")
async def remind_now(cb, state):
    from . import scheduler
    await cb.answer("Надсилаю…")
    n = await scheduler.send_reminders(cb.bot, force=True)
    await cb.message.answer(f"⏰ Нагадувань надіслано: {n}")


class BC(StatesGroup):
    text = State()


@route("bc")
async def broadcast(cb, state):
    await state.set_state(BC.text)
    await show(cb, "📣 Введіть текст розсилки для всіх активних учнів:", kb([("❌ Скасувати", "a:notif")]))


@router.message(BC.text, F.text)
async def bc_text(m, state):
    await state.update_data(text=m.text)
    n = await db.qv("SELECT count(*) FROM users WHERE status='active' AND (access_until IS NULL OR access_until>=$1)", db.today())
    await state.set_state(None)
    await m.answer(f"Надіслати це повідомлення {n} учням?\n\n{esc(m.text)}",
                   reply_markup=kb([("✅ Надіслати", "a:bcy")], [("❌ Скасувати", "a:notif")]))


@route("bcy", keep=True)
async def bc_send(cb, state):
    d = await state.get_data()
    await state.clear()
    if not d.get("text"):
        return await cb.answer("Немає тексту", show_alert=True)
    users = await db.q("SELECT id FROM users WHERE status='active' AND (access_until IS NULL OR access_until>=$1)", db.today())
    await cb.answer("Надсилаю…")
    n = 0
    for u in users:
        if await safe_send(cb.bot, u["id"], f"📣 {esc(d['text'])}"):
            n += 1
        await asyncio.sleep(0.05)
    await db.audit(cb.from_user.id, "broadcast", f"sent={n}/{len(users)}")
    await show(cb, f"✅ Доставлено: {n} з {len(users)}.", kb([("↩️ Назад", "a:notif")]))


# ================= АДМІНІСТРАТОРИ ТА ЖУРНАЛ =================
class AdmAdd(StatesGroup):
    tid = State()


@route("adm")
async def admins(cb, state):
    from .config import MAIN_ADMINS
    extra = await db.q("SELECT id FROM admins ORDER BY added_at")
    lines = [f"👑 <code>{a}</code> — головний адміністратор" for a in sorted(MAIN_ADMINS)]
    lines += [f"🛡 <code>{r['id']}</code>" for r in extra]
    btns = [[(f"🗑 Прибрати {r['id']}", f"a:admdel:{r['id']}")] for r in extra]
    await show(cb, "🛡️ <b>Адміністратори</b>\n\n" + "\n".join(lines), kb(
        *btns, [("➕ Додати адміністратора", "a:admadd")], [("📜 Журнал дій", "a:log:0")], [("↩️ Назад", "a:menu")]))


@route("admadd")
async def adm_add(cb, state):
    await state.set_state(AdmAdd.tid)
    await show(cb, "Введіть числовий Telegram ID нового адміністратора:", kb([("❌ Скасувати", "a:adm")]))


@router.message(AdmAdd.tid, F.text)
async def adm_add_save(m, state):
    if not m.text.strip().isdigit():
        return await m.answer("Потрібно число.")
    new = int(m.text.strip())
    await db.x("INSERT INTO admins(id, added_by) VALUES($1,$2) ON CONFLICT DO NOTHING", new, m.from_user.id)
    await state.clear()
    await db.audit(m.from_user.id, "add admin", str(new))
    await m.answer("✅ Адміністратора додано.", reply_markup=kb([("🛡️ До адміністраторів", "a:adm")]))


@route("admdel")
async def adm_del(cb, state, aid):
    await db.x("DELETE FROM admins WHERE id=$1", aid)
    await db.audit(cb.from_user.id, "remove admin", str(aid))
    await admins(cb, state)


@route("log")
async def log(cb, state, page=0):
    per = 15
    total = await db.qv("SELECT count(*) FROM audit_log")
    rows = await db.q("SELECT * FROM audit_log ORDER BY id DESC LIMIT $1 OFFSET $2", per, page * per)
    lines = [f"{r['created_at']:%d.%m %H:%M} · <code>{r['admin_id']}</code> · {esc(r['action'])} {esc(r['details'])[:50]}"
             for r in rows]
    await show(cb, "📜 <b>Журнал дій</b>\n\n" + ("\n".join(lines) or "Поки порожньо."),
               kb(pager(page, total, per, "a:log"), [("↩️ Назад", "a:adm")]))


# ================= РЕЗЕРВНІ КОПІЇ =================
@route("backup")
async def backup_menu(cb, state):
    await show(cb, "💾 <b>Резервні копії</b>\n\nКопія містить усі таблиці курсу (учні, уроки, матеріали, тести, "
                   "результати, налаштування). Автоматично копія надсилається головним адмінам раз на тиждень.\n"
                   "Файли матеріалів зберігаються в Telegram і потрапляють у копію як посилання (file_id).",
               kb([("💾 Створити копію зараз", "a:bk")], [("↩️ Назад", "a:menu")]))


@route("bk")
async def backup_now(cb, state):
    await cb.answer("Готую копію…")
    data = await db.make_backup()
    await cb.message.answer_document(BufferedInputFile(data, filename=f"mashyna_backup_{db.today()}.json.gz"),
                                     caption="💾 Резервна копія бази даних")
    await db.audit(cb.from_user.id, "backup")


# ================= ВІДПОВІДЬ У ПІДТРИМКУ =================
class Reply(StatesGroup):
    text = State()


@route("reply")
async def reply_start(cb, state, uid):
    await state.set_state(Reply.text)
    await state.update_data(uid=uid)
    await show(cb, f"Введіть відповідь учню (ID {uid}):", kb([("❌ Скасувати", "a:menu")]))


@router.message(Reply.text, F.text)
async def reply_send(m, state, bot):
    d = await state.get_data()
    await state.clear()
    ok = await safe_send(bot, d["uid"], f"💬 <b>Відповідь підтримки</b>\n\n{esc(m.text)}")
    await db.audit(m.from_user.id, "support reply", f"user={d['uid']}")
    await m.answer("✅ Надіслано." if ok else "⚠️ Не вдалося доставити (учень заблокував бота?).",
                   reply_markup=kb([("🏠 Адмін-панель", "a:menu")]))
