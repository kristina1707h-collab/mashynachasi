import re
from datetime import datetime, timedelta, timezone

from aiogram import F, Router
from aiogram.filters import CommandStart
from aiogram.fsm.state import State, StatesGroup

from . import db
from .auth import admin_ids, is_admin
from .ui import esc, kb, pager, safe_send, send_material, show

router = Router()
ROUTES = {}
PER = 8


class Support(StatesGroup):
    text = State()


def route(name, free=False):
    def d(f):
        ROUTES[name] = (f, free)
        return f
    return d


def has_access(u):
    return bool(u) and u["status"] == "active" and (u["access_until"] is None or u["access_until"] >= db.today())


def days_since(u):
    return (db.today() - u["start_date"]).days if u and u["start_date"] else 0


def no_access_text(u):
    if not u or u["status"] == "pending":
        return "⏳ Вашу заявку надіслано. Доступ відкриє адміністратор — ми повідомимо вас."
    if u["status"] == "paused":
        return "⏸ Ваш доступ призупинено. Напишіть у підтримку."
    return "⌛ Термін доступу закінчився. Напишіть у підтримку, щоб продовжити."


async def get_user(uid):
    return await db.q1("SELECT * FROM users WHERE id=$1", uid)


async def student_menu(ev, uid):
    u = await get_user(uid)
    adm = await is_admin(uid)
    if not (adm or has_access(u)):
        return await show(ev, no_access_text(u), kb([("💬 Підтримка", "s:support")]))
    rows = [
        [("📚 Мої уроки", "s:ls:0"), ("📊 Мій прогрес", "s:progress")],
        [("📝 Мої тести", "s:tests"), ("📂 Матеріали", "s:ml:f")],
        [("🎬 Відео", "s:ml:v"), ("🏆 Мої результати", "s:results")],
        [("💬 Підтримка", "s:support")],
    ]
    if adm:
        rows.append([("⚙️ Адмін-панель", "a:menu")])
    until = f"\nДоступ до: <b>{u['access_until']:%d.%m.%Y}</b>" if u and u["access_until"] else ""
    text = f"<b>{esc(db.S['course_name'])}</b>\n{esc(db.S['course_desc'])}{until}\n\nОберіть розділ:"
    await show(ev, text, kb(*rows))


@router.message(CommandStart())
async def start(m, state, bot):
    await state.clear()
    fu = m.from_user
    adm = await is_admin(fu.id)
    name = " ".join(x for x in [fu.first_name, fu.last_name] if x)
    if adm:
        status, until = "active", None
    elif db.S["registration_mode"] == "open":
        status, until = "active", db.today() + timedelta(days=int(db.S["duration_days"]))
    else:
        status, until = "pending", None
    row = await db.q1(
        """INSERT INTO users(id, name, username, status, start_date, access_until)
           VALUES($1,$2,$3,$4,$5,$6)
           ON CONFLICT(id) DO UPDATE SET username=$3
           RETURNING *, (xmax = 0) AS created""",
        fu.id, name, fu.username, status, db.today() if status == "active" else None, until)
    welcome = db.S["welcome_text"].replace("{course}", db.S["course_name"])
    await m.answer(f"👋 {esc(name)}!\n\n{esc(welcome)}")
    if row["created"] and not adm:
        uname = f"@{fu.username}" if fu.username else "—"
        txt = (f"🆕 <b>Новий учень</b>\n{esc(name)} ({esc(uname)})\nID: <code>{fu.id}</code>\n"
               f"Статус: {'доступ відкрито автоматично' if status == 'active' else 'очікує доступу'}")
        markup = kb([("✅ 30 днів", f"a:ugd:{fu.id}:30"), ("✅ 90 днів", f"a:ugd:{fu.id}:90")],
                    [("👤 Профіль", f"a:u:{fu.id}")])
        for a in await admin_ids():
            await safe_send(bot, a, txt, markup)
    await student_menu(m, fu.id)


@router.callback_query(F.data.startswith("s:"))
async def entry(cb, state):
    p = cb.data.split(":")
    fn, free = ROUTES.get(p[1], (None, None))
    if not fn:
        return await cb.answer()
    await state.clear()
    uid = cb.from_user.id
    if not free:
        u = await get_user(uid)
        if not (await is_admin(uid) or has_access(u)):
            return await show(cb, no_access_text(u), kb([("💬 Підтримка", "s:support")]))
    args = [int(x) if re.fullmatch(r"-?\d+", x) else x for x in p[2:]]
    await fn(cb, state, *args)


@route("noop", free=True)
async def noop(cb, state):
    await cb.answer()


@route("menu", free=True)
async def menu(cb, state):
    await student_menu(cb, cb.from_user.id)


@route("lock")
async def lock(cb, state, lid):
    l = await db.q1("SELECT release_day FROM lessons WHERE id=$1", lid)
    left = (l["release_day"] - days_since(await get_user(cb.from_user.id))) if l else 0
    await cb.answer(f"🔒 Урок відкриється через {max(left, 1)} дн.", show_alert=True)


# ---------- уроки ----------
async def lesson_open(l, uid):
    if await is_admin(uid):
        return True
    if not l["published"]:
        return False
    return l["release_day"] is None or l["release_day"] <= days_since(await get_user(uid))


@route("ls")
async def lessons(cb, state, page=0):
    uid = cb.from_user.id
    adm = await is_admin(uid)
    day = days_since(await get_user(uid))
    total = await db.qv("SELECT count(*) FROM lessons WHERE published")
    rows = await db.q("SELECT * FROM lessons WHERE published ORDER BY position, id LIMIT $1 OFFSET $2",
                      PER, page * PER)
    done = {r["lesson_id"] for r in await db.q("SELECT lesson_id FROM progress WHERE user_id=$1", uid)}
    btns = []
    for l in rows:
        locked = not adm and l["release_day"] is not None and l["release_day"] > day
        icon = "🔒" if locked else ("✅" if l["id"] in done else "📘")
        btns.append([(f"{icon} {l['position']}. {l['title']}", f"s:lock:{l['id']}" if locked else f"s:l:{l['id']}")])
    text = "📚 <b>Мої уроки</b>" if rows else "Поки немає доступних уроків."
    await show(cb, text, kb(*btns, pager(page, total, PER, "s:ls", "s:noop"), [("↩️ Меню", "s:menu")]))


@route("l")
async def lesson(cb, state, lid):
    uid = cb.from_user.id
    l = await db.q1("SELECT * FROM lessons WHERE id=$1", lid)
    if not l or not await lesson_open(l, uid):
        return await cb.answer("Урок недоступний", show_alert=True)
    parts = await db.q("SELECT * FROM parts WHERE lesson_id=$1 ORDER BY position, id", lid)
    tests = await db.q("SELECT id, title FROM tests WHERE lesson_id=$1 ORDER BY id", lid)
    done = await db.qv("SELECT 1 FROM progress WHERE user_id=$1 AND lesson_id=$2", uid, lid)
    text = f"📘 <b>Урок {l['position']:02d} — {esc(l['title'])}</b>\n{esc(l['description'])}"
    btns = [[(f"📂 Частина {i}. {p['title']}", f"s:p:{p['id']}")] for i, p in enumerate(parts, 1)]
    btns += [[(f"📝 Тест: {t['title']}", f"s:t:{t['id']}")] for t in tests]
    btns.append([("✅ Урок пройдено" if done else "☑️ Позначити пройденим", "s:noop" if done else f"s:done:{lid}")])
    btns.append([("↩️ До уроків", "s:ls:0")])
    markup = kb(*btns)
    if l["cover"]:
        try:
            await cb.message.answer_photo(l["cover"], caption=text[:1000], reply_markup=markup)
            try:
                await cb.message.delete()
            except Exception:
                pass
            return await cb.answer()
        except Exception:
            pass
    await show(cb, text, markup)


@route("p")
async def part(cb, state, pid):
    uid = cb.from_user.id
    p = await db.q1("SELECT p.*, l.published, l.release_day, l.id AS lid FROM parts p "
                    "JOIN lessons l ON l.id=p.lesson_id WHERE p.id=$1", pid)
    if not p:
        return await cb.answer("Не знайдено", show_alert=True)
    lrow = await db.q1("SELECT * FROM lessons WHERE id=$1", p["lid"])
    if not await lesson_open(lrow, uid):
        return await cb.answer("Урок недоступний", show_alert=True)
    mats = await db.q("SELECT * FROM materials WHERE part_id=$1 ORDER BY position, id", pid)
    await cb.answer()
    protect = db.S["protect_content"] == "1"
    if not mats:
        await cb.message.answer("У цій частині поки немає матеріалів.")
    for m in mats:
        try:
            await send_material(cb.bot, uid, m, protect)
        except Exception:
            await cb.message.answer(f"⚠️ Не вдалося надіслати «{esc(m['title'])}». Повідомте підтримку.")
    nxt = await db.q1("SELECT id FROM parts WHERE lesson_id=$1 AND (position, id) > ($2, $3) "
                      "ORDER BY position, id LIMIT 1", p["lid"], p["position"], pid)
    rows = []
    if nxt:
        rows.append([("➡️ Наступна частина", f"s:p:{nxt['id']}")])
    rows.append([("↩️ До уроку", f"s:l:{p['lid']}")])
    await cb.message.answer(f"✅ Частину «{esc(p['title'])}» надіслано.", reply_markup=kb(*rows))


@route("done")
async def done(cb, state, lid):
    uid = cb.from_user.id
    await db.x("INSERT INTO progress(user_id, lesson_id) VALUES($1,$2) ON CONFLICT DO NOTHING", uid, lid)
    d, t = await db.progress_info(uid)
    if t and d >= t:
        u = await get_user(uid)
        if u and not u["finished_notified"]:
            await db.x("UPDATE users SET finished_notified=true WHERE id=$1", uid)
            await cb.message.answer("🎉 <b>Вітаємо!</b> Ви пройшли всі уроки курсу «"
                                    f"{esc(db.S['course_name'])}». Це чудовий результат!")
    await lesson(cb, state, lid)


@route("progress")
async def progress(cb, state):
    uid = cb.from_user.id
    ls = await db.q("SELECT l.id, l.title, l.position, p.completed_at FROM lessons l "
                    "LEFT JOIN progress p ON p.lesson_id=l.id AND p.user_id=$1 "
                    "WHERE l.published ORDER BY l.position, l.id", uid)
    d, t = await db.progress_info(uid)
    pct = round(100 * d / t) if t else 0
    bar = "▓" * (pct // 10) + "░" * (10 - pct // 10)
    lines = [f"{'✅' if l['completed_at'] else '⬜'} {l['position']}. {esc(l['title'])}" for l in ls[:40]]
    text = f"📊 <b>Мій прогрес</b>\n\n{bar} {pct}%\nПройдено уроків: {d} з {t}\n\n" + "\n".join(lines)
    await show(cb, text, kb([("↩️ Меню", "s:menu")]))


# ---------- матеріали / відео ----------
@route("ml")
async def mat_lessons(cb, state, kind):
    uid = cb.from_user.id
    cond = "m.type='video'" if kind == "v" else "m.type<>'video'"
    rows = await db.q(f"""SELECT l.*, count(m.id) cnt FROM lessons l
        JOIN parts p ON p.lesson_id=l.id JOIN materials m ON m.part_id=p.id
        WHERE l.published AND {cond} GROUP BY l.id ORDER BY l.position, l.id""")
    btns = []
    for l in rows:
        if await lesson_open(l, uid):
            btns.append([(f"{l['position']}. {l['title']} ({l['cnt']})", f"s:mk:{kind}:{l['id']}")])
    title = "🎬 <b>Відео</b>" if kind == "v" else "📂 <b>Матеріали</b>"
    await show(cb, title + ("" if btns else "\n\nПоки нічого немає."), kb(*btns, [("↩️ Меню", "s:menu")]))


@route("mk")
async def mat_send(cb, state, kind, lid):
    uid = cb.from_user.id
    l = await db.q1("SELECT * FROM lessons WHERE id=$1", lid)
    if not l or not await lesson_open(l, uid):
        return await cb.answer("Недоступно", show_alert=True)
    cond = "m.type='video'" if kind == "v" else "m.type<>'video'"
    mats = await db.q(f"SELECT m.* FROM materials m JOIN parts p ON p.id=m.part_id WHERE p.lesson_id=$1 AND {cond} "
                      "ORDER BY p.position, p.id, m.position, m.id", lid)
    await cb.answer()
    protect = db.S["protect_content"] == "1"
    for m in mats:
        try:
            await send_material(cb.bot, uid, m, protect)
        except Exception:
            await cb.message.answer(f"⚠️ Не вдалося надіслати «{esc(m['title'])}».")
    await cb.message.answer("Готово ✅", reply_markup=kb([("↩️ Назад", f"s:ml:{kind}"), ("🏠 Меню", "s:menu")]))


# ---------- тести ----------
@route("tests")
async def tests(cb, state):
    uid = cb.from_user.id
    rows = await db.q("""SELECT t.*, l.published, l.release_day, l.id AS lid,
        (SELECT max(score) FROM attempts a WHERE a.test_id=t.id AND a.user_id=$1 AND a.finished_at IS NOT NULL) best
        FROM tests t LEFT JOIN lessons l ON l.id=t.lesson_id
        WHERE EXISTS(SELECT 1 FROM questions q WHERE q.test_id=t.id) ORDER BY t.id""", uid)
    btns = []
    day = days_since(await get_user(uid))
    adm = await is_admin(uid)
    for t in rows:
        if t["lid"] and not adm and (not t["published"] or (t["release_day"] or 0) > day):
            continue
        best = f" — найкращий: {t['best']}%" if t["best"] is not None else ""
        btns.append([(f"📝 {t['title']}{best}", f"s:t:{t['id']}")])
    await show(cb, "📝 <b>Мої тести</b>" + ("" if btns else "\n\nПоки немає доступних тестів."),
               kb(*btns, [("↩️ Меню", "s:menu")]))


async def used_attempts(uid, tid):
    return await db.qv("SELECT count(*) FROM attempts WHERE user_id=$1 AND test_id=$2 AND finished_at IS NOT NULL",
                       uid, tid)


@route("t")
async def test_info(cb, state, tid):
    uid = cb.from_user.id
    t = await db.q1("SELECT * FROM tests WHERE id=$1", tid)
    if not t:
        return await cb.answer("Тест не знайдено", show_alert=True)
    n = await db.qv("SELECT count(*) FROM questions WHERE test_id=$1", tid)
    used = await used_attempts(uid, tid)
    lim = "без обмежень" if t["attempts"] == 0 else f"{used} з {t['attempts']} використано"
    tl = f"{t['time_limit']} хв." if t["time_limit"] else "без обмеження"
    text = (f"📝 <b>{esc(t['title'])}</b>\n\nПитань: {n}\nПрохідний бал: {t['pass_score']}%\n"
            f"Спроби: {lim}\nЧас: {tl}")
    back = f"s:l:{t['lesson_id']}" if t["lesson_id"] else "s:tests"
    await show(cb, text, kb([("▶️ Почати тест", f"s:ts:{tid}")], [("↩️ Назад", back)]))


async def ask(cb, att, idx, prefix=""):
    qs = await db.q("SELECT * FROM questions WHERE test_id=$1 ORDER BY position, id", att["test_id"])
    q = qs[idx]
    btns = [[(o, f"s:a:{att['id']}:{i}")] for i, o in enumerate(q["options"])]
    await show(cb, f"{prefix}<b>Питання {idx + 1} з {len(qs)}</b>\n\n{esc(q['text'])}", kb(*btns))


@route("ts")
async def test_start(cb, state, tid):
    uid = cb.from_user.id
    t = await db.q1("SELECT * FROM tests WHERE id=$1", tid)
    n = await db.qv("SELECT count(*) FROM questions WHERE test_id=$1", tid)
    if not t or not n:
        return await cb.answer("У тесті немає питань", show_alert=True)
    if t["attempts"] and await used_attempts(uid, tid) >= t["attempts"]:
        return await cb.answer("Спроби закінчилися", show_alert=True)
    await db.x("DELETE FROM attempts WHERE user_id=$1 AND test_id=$2 AND finished_at IS NULL", uid, tid)
    aid = await db.qv("INSERT INTO attempts(user_id, test_id) VALUES($1,$2) RETURNING id", uid, tid)
    att = await db.q1("SELECT * FROM attempts WHERE id=$1", aid)
    await ask(cb, att, 0)


@route("a")
async def answer(cb, state, aid, opt):
    uid = cb.from_user.id
    att = await db.q1("SELECT * FROM attempts WHERE id=$1 AND user_id=$2", aid, uid)
    if not att or att["finished_at"]:
        return await cb.answer("Цей тест уже завершено", show_alert=True)
    t = await db.q1("SELECT * FROM tests WHERE id=$1", att["test_id"])
    qs = await db.q("SELECT * FROM questions WHERE test_id=$1 ORDER BY position, id", att["test_id"])
    answers = list(att["answers"] or [])
    idx = len(answers)
    expired = t["time_limit"] and datetime.now(timezone.utc) - att["started_at"] > timedelta(minutes=t["time_limit"], seconds=20)
    prefix = ""
    if not expired and idx < len(qs):
        ok = opt == qs[idx]["correct"]
        answers.append({"q": qs[idx]["id"], "a": opt, "ok": ok})
        await db.x("UPDATE attempts SET answers=$1 WHERE id=$2", answers, aid)
        prefix = "✅ Правильно!\n\n" if ok else "❌ Неправильно.\n\n"
    if expired or len(answers) >= len(qs):
        correct = sum(1 for a in answers if a["ok"])
        score = round(100 * correct / len(qs)) if qs else 0
        passed = score >= t["pass_score"]
        await db.x("UPDATE attempts SET score=$1, passed=$2, finished_at=now(), answers=$3 WHERE id=$4",
                   score, passed, answers, aid)
        used = await used_attempts(uid, t["id"])
        left = "без обмежень" if t["attempts"] == 0 else str(max(t["attempts"] - used, 0))
        head = "⏱ Час вичерпано.\n\n" if expired else prefix
        text = (f"{head}🏁 <b>Тест завершено</b>\n\nПравильних відповідей: {correct} з {len(qs)}\n"
                f"Результат: <b>{score}%</b> (поріг {t['pass_score']}%)\n"
                f"{'🎉 Тест пройдено!' if passed else '😕 Тест не пройдено.'}\nЗалишилось спроб: {left}")
        btns = [[("🔁 Пройти ще раз", f"s:ts:{t['id']}")]] if (not passed and (t["attempts"] == 0 or used < t["attempts"])) else []
        return await show(cb, text, kb(*btns, [("📝 До тестів", "s:tests"), ("🏠 Меню", "s:menu")]))
    await ask(cb, att, len(answers), prefix)


@route("results")
async def results(cb, state):
    uid = cb.from_user.id
    d, t = await db.progress_info(uid)
    rows = await db.q("""SELECT t.title, max(a.score) best, count(*) n, bool_or(a.passed) passed
        FROM attempts a JOIN tests t ON t.id=a.test_id
        WHERE a.user_id=$1 AND a.finished_at IS NOT NULL GROUP BY t.id, t.title ORDER BY t.id""", uid)
    lines = [f"{'✅' if r['passed'] else '▫️'} {esc(r['title'])}: {r['best']}% (спроб: {r['n']})" for r in rows]
    badge = "\n\n🏆 <b>Курс пройдено повністю!</b>" if t and d >= t else ""
    text = (f"🏆 <b>Мої результати</b>\n\nПройдено уроків: {d} з {t}\n\n<b>Тести</b>\n"
            + ("\n".join(lines) if lines else "Ви ще не проходили тести.") + badge)
    await show(cb, text, kb([("↩️ Меню", "s:menu")]))


# ---------- підтримка ----------
@route("support", free=True)
async def support(cb, state):
    text = f"💬 <b>Підтримка</b>\n\nКонтакт: {esc(db.S['support_contact'])}\nАбо напишіть повідомлення прямо тут — ми відповімо."
    await show(cb, text, kb([("✉️ Написати в підтримку", "s:sup")], [("↩️ Меню", "s:menu")]))


@route("sup", free=True)
async def support_start(cb, state):
    await state.set_state(Support.text)
    await show(cb, "Напишіть ваше повідомлення одним текстом:", kb([("❌ Скасувати", "s:menu")]))


@router.message(Support.text, F.text)
async def support_send(m, state, bot):
    await state.clear()
    fu = m.from_user
    txt = (f"💬 <b>Повідомлення від учня</b>\n{esc(fu.full_name)} (ID <code>{fu.id}</code>)\n\n{esc(m.text)}")
    for a in await admin_ids():
        await safe_send(bot, a, txt, kb([("↩️ Відповісти", f"a:reply:{fu.id}"), ("👤 Профіль", f"a:u:{fu.id}")]))
    await m.answer("✅ Повідомлення надіслано. Ми скоро відповімо.", reply_markup=kb([("🏠 Меню", "s:menu")]))
