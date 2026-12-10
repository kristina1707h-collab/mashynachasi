"""Адмінка: учні (міні-CRM)."""
import csv
import io
from datetime import date, datetime, timedelta

from aiogram import F
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import BufferedInputFile

from . import db
from .admin_base import CANCEL, route, router
from .ui import esc, kb, pager, safe_send, show

PER = 10
ST = {"active": "🟢 активний", "pending": "🕓 очікує", "paused": "⏸ призупинено", "expired": "🔴 доступ завершився"}
ICON = {"active": "🟢", "pending": "🕓", "paused": "⏸", "expired": "🔴"}
FIELDS = {"name": "Введіть ім’я:", "package": "Введіть пакет навчання:",
          "start_date": "Дата початку (ДД.ММ.РРРР):", "access_until": "Дата завершення доступу (ДД.ММ.РРРР):"}


def pdate(s):
    s = (s or "").strip()
    for f in ("%d.%m.%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, f).date()
        except ValueError:
            pass
    return None


async def grant(bot, uid, days, admin_id):
    u = await db.q1("SELECT * FROM users WHERE id=$1", uid)
    today = db.today()
    base = u["access_until"] if (u["status"] == "active" and u["access_until"] and u["access_until"] >= today) else today
    until = base + timedelta(days=days)
    await db.x("UPDATE users SET status='active', access_until=$1, start_date=coalesce(start_date,$2) WHERE id=$3",
               until, today, uid)
    await db.audit(admin_id, "grant access", f"user={uid} days={days} until={until}")
    await safe_send(bot, uid, f"🔑 Вам відкрито доступ до курсу до <b>{until:%d.%m.%Y}</b>!",
                    kb([("🏠 Відкрити меню", "s:menu")]))
    return until


def label(r):
    return f"{ICON.get(r['status'], '▫️')} {r['name'] or r['id']}"


@route("users")
async def users(cb, state, page=0):
    total = await db.qv("SELECT count(*) FROM users")
    rows = await db.q("SELECT id, name, status FROM users ORDER BY registered_at DESC LIMIT $1 OFFSET $2",
                      PER, page * PER)
    btns = [[(label(r), f"a:u:{r['id']}")] for r in rows]
    await show(cb, f"👥 <b>Учні</b> (усього: {total})", kb(
        *btns, pager(page, total, PER, "a:users"),
        [("🔎 Пошук", "a:usearch"), ("➕ Додати", "a:uadd")],
        [("📤 Експорт CSV", "a:uexp"), ("📥 Імпорт CSV", "a:uimp")],
        [("↩️ Назад", "a:menu")]))


# ---------- пошук ----------
class USearch(StatesGroup):
    q = State()


@route("usearch")
async def usearch(cb, state):
    await state.set_state(USearch.q)
    await show(cb, "🔎 Введіть ім’я, username або Telegram ID:", kb([("❌ Скасувати", "a:users:0")]))


@router.message(USearch.q, F.text)
async def usearch_do(m, state):
    t = m.text.strip().lstrip("@")
    await state.clear()
    if t.isdigit():
        rows = await db.q("SELECT id, name, status FROM users WHERE id=$1 OR name ILIKE $2 LIMIT 20", int(t), f"%{t}%")
    else:
        rows = await db.q("SELECT id, name, status FROM users WHERE name ILIKE $1 OR username ILIKE $1 LIMIT 20", f"%{t}%")
    btns = [[(label(r), f"a:u:{r['id']}")] for r in rows]
    await m.answer("Результати пошуку:" if rows else "Нікого не знайдено.",
                   reply_markup=kb(*btns, [("↩️ До учнів", "a:users:0")]))


# ---------- картка ----------
@route("u")
async def user_card(ev, state, uid):
    u = await db.q1("SELECT * FROM users WHERE id=$1", uid)
    if not u:
        return await show(ev, "Учня не знайдено.", kb([("↩️ До учнів", "a:users:0")]))
    d, t = await db.progress_info(uid)
    pct = round(100 * d / t) if t else 0
    passed = await db.qv("SELECT count(DISTINCT test_id) FROM attempts WHERE user_id=$1 AND passed", uid)
    status = u["status"]
    if status == "active" and u["access_until"] and u["access_until"] < db.today():
        status = "expired"
    f = lambda x: f"{x:%d.%m.%Y}" if x else "—"
    text = (f"👤 <b>{esc(u['name'])}</b> {('@' + esc(u['username'])) if u['username'] else ''}\n"
            f"ID: <code>{uid}</code>\nРеєстрація: {u['registered_at']:%d.%m.%Y}\n"
            f"Пакет: {esc(u['package']) or '—'}\nСтарт: {f(u['start_date'])}\n"
            f"Доступ до: {f(u['access_until'])}\nСтатус: {ST.get(status, status)}\n\n"
            f"Прогрес: {d}/{t} уроків ({pct}%)\nТестів пройдено: {passed}\n"
            f"Нотатки: {esc(u['notes']) or '—'}")
    toggle = ("⏸ Призупинити", f"a:ust:{uid}:paused") if u["status"] == "active" else ("▶️ Відновити", f"a:ust:{uid}:active")
    await show(ev, text, kb(
        [("🔑 Видати / продовжити доступ", f"a:ug:{uid}")],
        [toggle, ("✏️ Змінити", f"a:ued:{uid}")],
        [("📊 Прогрес", f"a:upr:{uid}"), ("📝 Тести", f"a:ures:{uid}")],
        [("🗒 Нотатка", f"a:unote:{uid}"), ("🗑 Видалити", f"a:udel:{uid}")],
        [("↩️ До учнів", "a:users:0")]))


@route("ust")
async def user_status(cb, state, uid, status):
    if status == "active":
        u = await db.q1("SELECT * FROM users WHERE id=$1", uid)
        if not u["access_until"] or u["access_until"] < db.today():
            return await cb.answer("Спочатку продовжте доступ (термін минув).", show_alert=True)
    await db.x("UPDATE users SET status=$1 WHERE id=$2", status, uid)
    await db.audit(cb.from_user.id, "set status", f"user={uid} {status}")
    await safe_send(cb.bot, uid, "⏸ Ваш доступ призупинено." if status == "paused" else "▶️ Ваш доступ відновлено.")
    await user_card(cb, state, uid)


# ---------- доступ ----------
class UGrant(StatesGroup):
    days = State()


@route("ug")
async def grant_menu(cb, state, uid):
    await show(cb, "🔑 На скільки днів видати/продовжити доступ?", kb(
        [("30", f"a:ugd:{uid}:30"), ("60", f"a:ugd:{uid}:60"), ("90", f"a:ugd:{uid}:90")],
        [("180", f"a:ugd:{uid}:180"), ("365", f"a:ugd:{uid}:365")],
        [("✍️ Своє число", f"a:ugc:{uid}")], [("↩️ Назад", f"a:u:{uid}")]))


@route("ugd")
async def grant_do(cb, state, uid, days):
    until = await grant(cb.bot, uid, days, cb.from_user.id)
    await cb.answer(f"Доступ до {until:%d.%m.%Y}", show_alert=True)
    await user_card(cb, state, uid)


@route("ugc")
async def grant_custom(cb, state, uid):
    await state.set_state(UGrant.days)
    await state.update_data(uid=uid)
    await show(cb, "Введіть кількість днів:", kb([("❌ Скасувати", f"a:u:{uid}")]))


@router.message(UGrant.days, F.text)
async def grant_custom_do(m, state, bot):
    if not m.text.strip().isdigit() or int(m.text) <= 0:
        return await m.answer("Потрібне додатне число.")
    d = await state.get_data()
    await state.clear()
    await grant(bot, d["uid"], int(m.text), m.from_user.id)
    await user_card(m, state, d["uid"])


# ---------- зміна полів / нотатки ----------
class UEdit(StatesGroup):
    value = State()


class UNote(StatesGroup):
    text = State()


@route("ued")
async def edit_menu(cb, state, uid):
    await show(cb, "✏️ Що змінити?", kb(
        [("Ім’я", f"a:uef:{uid}:name"), ("Пакет", f"a:uef:{uid}:package")],
        [("Дата старту", f"a:uef:{uid}:start_date"), ("Доступ до", f"a:uef:{uid}:access_until")],
        [("↩️ Назад", f"a:u:{uid}")]))


@route("uef")
async def edit_field(cb, state, uid, field):
    await state.set_state(UEdit.value)
    await state.update_data(uid=uid, field=field)
    await show(cb, FIELDS[field], kb([("❌ Скасувати", f"a:u:{uid}")]))


@router.message(UEdit.value, F.text)
async def edit_save(m, state):
    d = await state.get_data()
    f, t = d["field"], m.text.strip()
    if f in ("start_date", "access_until"):
        val = pdate(t)
        if not val:
            return await m.answer("Формат дати: ДД.ММ.РРРР")
    else:
        val = t
    await db.x(f"UPDATE users SET {f}=$1 WHERE id=$2", val, d["uid"])
    await state.clear()
    await db.audit(m.from_user.id, "edit user", f"user={d['uid']} {f}")
    await user_card(m, state, d["uid"])


@route("unote")
async def note(cb, state, uid):
    await state.set_state(UNote.text)
    await state.update_data(uid=uid)
    await show(cb, "Введіть нотатку (буде додано до наявних):", kb([("❌ Скасувати", f"a:u:{uid}")]))


@router.message(UNote.text, F.text)
async def note_save(m, state):
    d = await state.get_data()
    await state.clear()
    line = f"[{db.today():%d.%m.%Y}] {m.text.strip()}"
    await db.x("UPDATE users SET notes = CASE WHEN coalesce(notes,'')='' THEN $1 ELSE notes || E'\\n' || $1 END WHERE id=$2",
               line, d["uid"])
    await db.audit(m.from_user.id, "note", f"user={d['uid']}")
    await user_card(m, state, d["uid"])


# ---------- прогрес і тести учня ----------
@route("upr")
async def user_progress(cb, state, uid):
    ls = await db.q("""SELECT l.title, l.position, p.completed_at FROM lessons l
        LEFT JOIN progress p ON p.lesson_id=l.id AND p.user_id=$1 WHERE l.published ORDER BY l.position, l.id""", uid)
    lines = [f"{'✅' if l['completed_at'] else '⬜'} {l['position']}. {esc(l['title'])}"
             + (f" ({l['completed_at']:%d.%m})" if l["completed_at"] else "") for l in ls[:50]]
    await show(cb, "📊 <b>Прогрес учня</b>\n\n" + ("\n".join(lines) or "Немає уроків."),
               kb([("↩️ До учня", f"a:u:{uid}")]))


@route("ures")
async def user_results(cb, state, uid):
    rows = await db.q("""SELECT t.title, a.score, a.passed, a.finished_at FROM attempts a JOIN tests t ON t.id=a.test_id
        WHERE a.user_id=$1 AND a.finished_at IS NOT NULL ORDER BY a.finished_at DESC LIMIT 30""", uid)
    lines = [f"{'✅' if r['passed'] else '❌'} {esc(r['title'])}: {r['score']}% ({r['finished_at']:%d.%m})" for r in rows]
    await show(cb, "📝 <b>Результати тестів</b>\n\n" + ("\n".join(lines) or "Тести не проходив(-ла)."),
               kb([("↩️ До учня", f"a:u:{uid}")]))


# ---------- видалення (подвійне підтвердження) ----------
@route("udel")
async def del1(cb, state, uid):
    await show(cb, "⚠️ Видалити учня? Це крок 1 з 2.", kb(
        [("Продовжити", f"a:udel2:{uid}")], [("↩️ Скасувати", f"a:u:{uid}")]))


@route("udel2")
async def del2(cb, state, uid):
    await show(cb, "🛑 <b>Останнє підтвердження.</b>\nБудуть безповоротно видалені профіль, прогрес і результати тестів. "
                   "Радимо спочатку зробити експорт CSV або резервну копію.\n\n"
                   "Якщо потрібно лише закрити доступ — скористайтеся «Призупинити».",
               kb([("🗑 Так, видалити назавжди", f"a:udely:{uid}")], [("↩️ Скасувати", f"a:u:{uid}")]))


@route("udely")
async def del3(cb, state, uid):
    await db.x("DELETE FROM users WHERE id=$1", uid)
    await db.audit(cb.from_user.id, "delete user", f"user={uid}")
    await show(cb, "🗑 Учня видалено.", kb([("↩️ До учнів", "a:users:0")]))


# ---------- додавання ----------
class AddU(StatesGroup):
    tid = State()
    name = State()
    package = State()
    days = State()


@route("uadd")
async def add_start(cb, state):
    await state.set_state(AddU.tid)
    await show(cb, "➕ <b>Новий учень</b>\n\nВведіть числовий Telegram ID:", kb([("❌ Скасувати", "a:users:0")]))


@router.message(AddU.tid, F.text)
async def add_tid(m, state):
    if not m.text.strip().isdigit():
        return await m.answer("Потрібно число (Telegram ID).")
    await state.update_data(tid=int(m.text.strip()))
    await state.set_state(AddU.name)
    await m.answer("Ім’я учня:")


@router.message(AddU.name, F.text)
async def add_name(m, state):
    await state.update_data(name=m.text.strip())
    await state.set_state(AddU.package)
    await m.answer("Пакет навчання (або «-»):")


@router.message(AddU.package, F.text)
async def add_package(m, state):
    await state.update_data(package=None if m.text.strip() == "-" else m.text.strip())
    await state.set_state(AddU.days)
    await m.answer("Термін доступу в днях (число):")


@router.message(AddU.days, F.text)
async def add_days(m, state, bot):
    if not m.text.strip().isdigit():
        return await m.answer("Потрібно число.")
    d = await state.get_data()
    await state.clear()
    await db.x("""INSERT INTO users(id, name, package, status) VALUES($1,$2,$3,'pending')
                  ON CONFLICT(id) DO UPDATE SET name=$2, package=coalesce($3, users.package)""",
               d["tid"], d["name"], d["package"])
    await grant(bot, d["tid"], int(m.text), m.from_user.id)
    await user_card(m, state, d["tid"])


# ---------- експорт / імпорт CSV ----------
@route("uexp")
async def export_csv(cb, state):
    rows = await db.q("SELECT * FROM users ORDER BY registered_at")
    total = await db.qv("SELECT count(*) FROM lessons WHERE published")
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["telegram_id", "name", "username", "package", "registered_at", "start_date",
                "access_until", "status", "lessons_done", "lessons_total", "notes"])
    for u in rows:
        done, _ = await db.progress_info(u["id"])
        w.writerow([u["id"], u["name"], u["username"], u["package"], f"{u['registered_at']:%Y-%m-%d}",
                    u["start_date"] or "", u["access_until"] or "", u["status"], done, total,
                    (u["notes"] or "").replace("\n", " | ")])
    await cb.answer()
    await cb.message.answer_document(
        BufferedInputFile(buf.getvalue().encode("utf-8-sig"), filename=f"students_{db.today()}.csv"),
        caption=f"👥 Учнів: {len(rows)}")
    await db.audit(cb.from_user.id, "export students")


class ImportCSV(StatesGroup):
    file = State()


@route("uimp")
async def import_start(cb, state):
    await state.set_state(ImportCSV.file)
    await show(cb, "📥 <b>Імпорт учнів</b>\n\nНадішліть CSV-файл з колонками:\n"
                   "<code>telegram_id,name,package,start_date,access_until,status</code>\n"
                   "Дати — ДД.ММ.РРРР або РРРР-ММ-ДД. Наявні учні оновлюються, нічого не видаляється.",
               kb([("❌ Скасувати", "a:users:0")]))


@router.message(ImportCSV.file, F.document)
async def import_do(m, state, bot):
    buf = await bot.download(m.document)
    text = buf.read().decode("utf-8-sig", errors="replace")
    await state.clear()
    n = bad = 0
    for row in csv.DictReader(io.StringIO(text)):
        raw = (row.get("telegram_id") or row.get("id") or "").strip()
        if not raw.isdigit():
            bad += 1
            continue
        st = (row.get("status") or "active").strip()
        st = st if st in ST else "active"
        await db.x("""INSERT INTO users(id, name, package, start_date, access_until, status)
                      VALUES($1,$2,$3,$4,$5,$6)
                      ON CONFLICT(id) DO UPDATE SET name=coalesce(nullif($2,''), users.name),
                        package=coalesce(nullif($3,''), users.package),
                        start_date=coalesce($4, users.start_date),
                        access_until=coalesce($5, users.access_until), status=$6""",
                   int(raw), (row.get("name") or "").strip(), (row.get("package") or "").strip(),
                   pdate(row.get("start_date")), pdate(row.get("access_until")), st)
        n += 1
    await db.audit(m.from_user.id, "import students", f"ok={n} bad={bad}")
    await m.answer(f"✅ Імпортовано: {n}. Пропущено рядків: {bad}.", reply_markup=kb([("↩️ До учнів", "a:users:0")]))
