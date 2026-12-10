"""Адмінка: конструктор тестів і статистика по тестах."""
from aiogram import F
from aiogram.fsm.state import State, StatesGroup

from . import db
from .admin_base import CANCEL, route, router
from .ui import esc, kb, pager, show

PER = 8
FIELDS = {"title": ("title", "Введіть нову назву тесту:"),
          "attempts": ("attempts", "Кількість спроб (число, 0 = без обмежень):"),
          "pass": ("pass_score", "Прохідний бал у відсотках (0–100):"),
          "time": ("time_limit", "Час на тест у хвилинах (0 = без обмеження):")}


@route("tests")
async def tests(cb, state, page=0):
    total = await db.qv("SELECT count(*) FROM tests")
    rows = await db.q("""SELECT t.*, (SELECT count(*) FROM questions q WHERE q.test_id=t.id) qc
                         FROM tests t ORDER BY id DESC LIMIT $1 OFFSET $2""", PER, page * PER)
    btns = [[(f"📝 {r['title']} ({r['qc']} пит.)", f"a:t:{r['id']}")] for r in rows]
    await show(cb, "📝 <b>Тести</b>" + ("" if rows else "\n\nТестів поки немає."), kb(
        *btns, pager(page, total, PER, "a:tests"), [("➕ Створити тест", "a:tnew")], [("↩️ Назад", "a:menu")]))


class TForm(StatesGroup):
    title = State()


@route("tnew")
async def tnew(cb, state):
    await state.set_state(TForm.title)
    await show(cb, "➕ <b>Новий тест</b>\n\nВведіть назву тесту:", CANCEL)


@router.message(TForm.title, F.text)
async def tnew_save(m, state):
    tid = await db.qv("INSERT INTO tests(title) VALUES($1) RETURNING id", m.text.strip())
    await state.clear()
    await db.audit(m.from_user.id, "create test", f"id={tid}")
    await test_card(m, state, tid)


@route("t")
async def test_card(ev, state, tid):
    t = await db.q1("""SELECT t.*, l.title AS ltitle,
                       (SELECT count(*) FROM questions q WHERE q.test_id=t.id) qc FROM tests t
                       LEFT JOIN lessons l ON l.id=t.lesson_id WHERE t.id=$1""", tid)
    if not t:
        return await show(ev, "Тест не знайдено.", kb([("↩️ До тестів", "a:tests:0")]))
    text = (f"📝 <b>{esc(t['title'])}</b>\n\nПитань: {t['qc']}\n"
            f"Спроб: {'без обмежень' if t['attempts'] == 0 else t['attempts']}\n"
            f"Прохідний бал: {t['pass_score']}%\n"
            f"Час: {str(t['time_limit']) + ' хв.' if t['time_limit'] else 'без обмеження'}\n"
            f"Прив’язаний до уроку: {esc(t['ltitle']) if t['ltitle'] else '—'}")
    await show(ev, text, kb(
        [("➕ Питання", f"a:qnew:{tid}"), ("📋 Питання", f"a:qs:{tid}")],
        [("✏️ Назва", f"a:te:{tid}:title"), ("🔁 Спроби", f"a:te:{tid}:attempts")],
        [("🎯 Прохідний бал", f"a:te:{tid}:pass"), ("⏱ Час", f"a:te:{tid}:time")],
        [("🔗 Прив’язати до уроку", f"a:tl:{tid}:0"), ("📊 Результати", f"a:tr:{tid}")],
        [("🗑 Видалити тест", f"a:del:test:{tid}")],
        [("↩️ До тестів", "a:tests:0")]))


class TEdit(StatesGroup):
    value = State()


@route("te")
async def test_edit(cb, state, tid, field):
    await state.set_state(TEdit.value)
    await state.update_data(tid=tid, field=field)
    await show(cb, FIELDS[field][1], kb([("❌ Скасувати", f"a:t:{tid}")]))


@router.message(TEdit.value, F.text)
async def test_edit_save(m, state):
    d = await state.get_data()
    col = FIELDS[d["field"]][0]
    t = m.text.strip()
    if col == "title":
        val = t
    else:
        if not t.isdigit():
            return await m.answer("Потрібно ціле число.")
        val = int(t)
        if col == "pass_score" and val > 100:
            return await m.answer("Від 0 до 100.")
    await db.x(f"UPDATE tests SET {col}=$1 WHERE id=$2", val, d["tid"])
    await state.clear()
    await db.audit(m.from_user.id, "edit test", f"id={d['tid']} {col}")
    await test_card(m, state, d["tid"])


@route("tl")
async def test_link(cb, state, tid, page):
    total = await db.qv("SELECT count(*) FROM lessons")
    rows = await db.q("SELECT * FROM lessons ORDER BY position, id LIMIT $1 OFFSET $2", PER, page * PER)
    btns = [[(f"{r['position']}. {r['title']}", f"a:tld:{tid}:{r['id']}")] for r in rows]
    await show(cb, "🔗 Оберіть урок для прив’язки:", kb(
        *btns, pager(page, total, PER, f"a:tl:{tid}"),
        [("✖️ Відв’язати", f"a:tld:{tid}:0")], [("↩️ Назад", f"a:t:{tid}")]))


@route("tld")
async def test_link_do(cb, state, tid, lid):
    await db.x("UPDATE tests SET lesson_id=$1 WHERE id=$2", lid or None, tid)
    await db.audit(cb.from_user.id, "link test", f"test={tid} lesson={lid}")
    await test_card(cb, state, tid)


# ---------- питання ----------
@route("qs")
async def questions(cb, state, tid):
    qs = await db.q("SELECT * FROM questions WHERE test_id=$1 ORDER BY position, id", tid)
    btns = [[(f"{i}. {q['text'][:50]}", f"a:q:{q['id']}")] for i, q in enumerate(qs, 1)]
    await show(cb, "📋 <b>Питання тесту</b>" + ("" if qs else "\n\nПитань поки немає."), kb(
        *btns, [("➕ Додати питання", f"a:qnew:{tid}")], [("↩️ До тесту", f"a:t:{tid}")]))


@route("q")
async def question_card(ev, state, qid):
    q = await db.q1("SELECT * FROM questions WHERE id=$1", qid)
    if not q:
        return await show(ev, "Питання не знайдено.", kb([("↩️ До тестів", "a:tests:0")]))
    opts = "\n".join(f"{'✅' if i == q['correct'] else '▫️'} {i + 1}. {esc(o)}" for i, o in enumerate(q["options"]))
    await show(ev, f"❓ <b>{esc(q['text'])}</b>\n\n{opts}", kb(
        [("✏️ Текст", f"a:qe:{qid}:text"), ("✏️ Варіанти та відповідь", f"a:qe:{qid}:opts")],
        [("🗑 Видалити", f"a:del:question:{qid}")],
        [("↩️ До питань", f"a:qs:{q['test_id']}")]))


class QForm(StatesGroup):
    text = State()
    options = State()
    correct = State()


@route("qnew")
async def qnew(cb, state, tid):
    await state.set_state(QForm.text)
    await state.update_data(tid=tid, mode="new")
    await show(cb, "❓ <b>Нове питання</b>\n\nВведіть текст питання:", kb([("❌ Скасувати", f"a:t:{tid}")]))


@route("qe")
async def qedit(cb, state, qid, what):
    q = await db.q1("SELECT * FROM questions WHERE id=$1", qid)
    await state.update_data(tid=q["test_id"], qid=qid, mode=what)
    if what == "text":
        await state.set_state(QForm.text)
        await show(cb, "Введіть новий текст питання:", kb([("❌ Скасувати", f"a:q:{qid}")]))
    else:
        await state.set_state(QForm.options)
        await show(cb, OPTS_HINT, kb([("❌ Скасувати", f"a:q:{qid}")]))


OPTS_HINT = "Надішліть варіанти відповідей — кожен з нового рядка (від 2 до 8):"


@router.message(QForm.text, F.text)
async def q_text(m, state):
    d = await state.get_data()
    if d["mode"] == "text":
        await db.x("UPDATE questions SET text=$1 WHERE id=$2", m.text.strip(), d["qid"])
        await state.clear()
        await db.audit(m.from_user.id, "edit question", f"id={d['qid']}")
        return await question_card(m, state, d["qid"])
    await state.update_data(text=m.text.strip())
    await state.set_state(QForm.options)
    await m.answer(OPTS_HINT)


@router.message(QForm.options, F.text)
async def q_opts(m, state):
    opts = [o.strip() for o in m.text.split("\n") if o.strip()]
    if not 2 <= len(opts) <= 8:
        return await m.answer("Потрібно від 2 до 8 варіантів, кожен з нового рядка.")
    await state.update_data(options=opts)
    await state.set_state(QForm.correct)
    lines = "\n".join(f"{i}. {esc(o)}" for i, o in enumerate(opts, 1))
    await m.answer(f"{lines}\n\nНомер правильної відповіді:")


@router.message(QForm.correct, F.text)
async def q_correct(m, state):
    d = await state.get_data()
    t = m.text.strip()
    if not t.isdigit() or not 1 <= int(t) <= len(d["options"]):
        return await m.answer(f"Введіть число від 1 до {len(d['options'])}.")
    correct = int(t) - 1
    if d["mode"] == "opts":
        await db.x("UPDATE questions SET options=$1, correct=$2 WHERE id=$3", d["options"], correct, d["qid"])
        await state.clear()
        await db.audit(m.from_user.id, "edit question options", f"id={d['qid']}")
        return await question_card(m, state, d["qid"])
    pos = (await db.qv("SELECT coalesce(max(position),0) FROM questions WHERE test_id=$1", d["tid"])) + 1
    qid = await db.qv("INSERT INTO questions(test_id, text, options, correct, position) VALUES($1,$2,$3,$4,$5) RETURNING id",
                      d["tid"], d["text"], d["options"], correct, pos)
    await state.clear()
    await db.audit(m.from_user.id, "create question", f"id={qid} test={d['tid']}")
    await m.answer("✅ Питання додано.", reply_markup=kb(
        [("➕ Ще питання", f"a:qnew:{d['tid']}")], [("📝 До тесту", f"a:t:{d['tid']}")]))


# ---------- результати ----------
@route("tr")
async def test_results(cb, state, tid):
    t = await db.q1("SELECT * FROM tests WHERE id=$1", tid)
    rows = await db.q("""SELECT a.*, coalesce(u.name, a.user_id::text) AS uname FROM attempts a
                         JOIN users u ON u.id=a.user_id
                         WHERE a.test_id=$1 AND a.finished_at IS NOT NULL ORDER BY a.finished_at DESC""", tid)
    if not rows:
        return await show(cb, f"📊 <b>{esc(t['title'])}</b>\n\nПоки ніхто не проходив тест.",
                          kb([("↩️ До тесту", f"a:t:{tid}")]))
    users = {r["user_id"] for r in rows}
    passed_users = {r["user_id"] for r in rows if r["passed"]}
    avg = sum(r["score"] for r in rows) / len(rows)
    best = max(r["score"] for r in rows)
    last = "\n".join(f"{'✅' if r['passed'] else '❌'} {esc(r['uname'])} — {r['score']}%" for r in rows[:10])
    qs = await db.question_stats(tid)
    qlines = "\n".join(f"• {esc(q[1][:40])}: {round(100 * q[2] / q[3])}% правильно ({q[3]} відп.)" for q in qs)
    text = (f"📊 <b>{esc(t['title'])}</b>\n\nУчасників: {len(users)}\nСпроб: {len(rows)}\n"
            f"Середній бал: {avg:.0f}%\nНайкращий результат: {best}%\nУспішно пройшли: {len(passed_users)}\n\n"
            f"<b>Останні спроби</b>\n{last}\n\n<b>За питаннями (складні зверху)</b>\n{qlines}")
    await show(cb, text, kb([("↩️ До тесту", f"a:t:{tid}")]))
