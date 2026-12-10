"""Адмінка: уроки, частини, завантаження та картки матеріалів, видалення."""
from aiogram import F
from aiogram.fsm.state import State, StatesGroup

from . import db
from .admin_base import CANCEL, route, router
from .auth import admin_ids
from .ui import TYPE_LABELS, esc, extract_file, kb, pager, safe_send, send_material, show

PER = 8
HINT = {
    "video": "Надішліть відео (можна файлом).",
    "presentation": "Надішліть файл презентації як документ.",
    "pdf": "Надішліть PDF як документ.",
    "text": "Надішліть текст повідомленням.",
    "image": "Надішліть зображення.",
    "link": "Надішліть посилання (https://…).",
    "file": "Надішліть будь-який файл.",
}


async def reorder(table, id_, delta, scope=None):
    if scope:
        sc = await db.qv(f"SELECT {scope} FROM {table} WHERE id=$1", id_)
        rows = await db.q(f"SELECT id FROM {table} WHERE {scope}=$1 ORDER BY position, id", sc)
    else:
        rows = await db.q(f"SELECT id FROM {table} ORDER BY position, id")
    ids = [r["id"] for r in rows]
    i = ids.index(id_)
    j = i + delta
    if 0 <= j < len(ids):
        ids[i], ids[j] = ids[j], ids[i]
    for n, x in enumerate(ids, 1):
        await db.x(f"UPDATE {table} SET position=$1 WHERE id=$2", n, x)


# ================= УРОКИ =================
async def _lessons(cb, page, mode):
    total = await db.qv("SELECT count(*) FROM lessons")
    rows = await db.q("""SELECT l.*, (SELECT count(*) FROM parts p WHERE p.lesson_id=l.id) pc
                         FROM lessons l ORDER BY position, id LIMIT $1 OFFSET $2""", PER, page * PER)
    title = "📚 <b>Уроки</b>" if mode == "l" else "📂 <b>Розділи</b> — структура уроків"
    btns = [[(f"{'👁' if r['published'] else '🙈'} {r['position']}. {r['title']} ({r['pc']} ч.)", f"a:l:{r['id']}")]
            for r in rows]
    await show(cb, title + ("" if rows else "\n\nУроків поки немає."), kb(
        *btns, pager(page, total, PER, f"a:{'ls' if mode == 'l' else 'pt'}"),
        [("➕ Створити урок", "a:lnew")], [("↩️ Назад", "a:menu")]))


@route("ls")
async def ls(cb, state, page=0):
    await _lessons(cb, page, "l")


@route("pt")
async def pt(cb, state, page=0):
    await _lessons(cb, page, "p")


@route("l")
async def lesson_card(cb, state, lid):
    l = await db.q1("SELECT * FROM lessons WHERE id=$1", lid)
    if not l:
        return await show(cb, "Урок не знайдено.", kb([("↩️ До уроків", "a:ls:0")]))
    parts = await db.q("""SELECT p.*, (SELECT count(*) FROM materials m WHERE m.part_id=p.id) mc
                          FROM parts p WHERE lesson_id=$1 ORDER BY position, id""", lid)
    rel = "одразу" if l["release_day"] is None else f"на {l['release_day']}-й день після старту"
    text = (f"<b>Урок {l['position']:02d} — {esc(l['title'])}</b>\n{esc(l['description'])}\n\n"
            f"Статус: {'опубліковано' if l['published'] else 'приховано'}\nВідкривається: {rel}\n\n")
    text += "\n".join(f"Частина {i}. {esc(p['title'])} — матеріалів: {p['mc']}" for i, p in enumerate(parts, 1)) or "Частин поки немає."
    btns = [[(f"📂 Частина {i}: {p['title']}", f"a:p:{p['id']}")] for i, p in enumerate(parts, 1)]
    await show(cb, text, kb(
        *btns,
        [("➕ Додати частину", f"a:pnew:{lid}"), ("✏️ Редагувати", f"a:le:{lid}")],
        [("⬆️ Вище", f"a:lmv:{lid}:-1"), ("⬇️ Нижче", f"a:lmv:{lid}:1"), ("🔔 Сповістити", f"a:ln:{lid}")],
        [("🗑 Видалити урок", f"a:del:lesson:{lid}")],
        [("↩️ До уроків", "a:ls:0")]))


@route("lmv")
async def lesson_move(cb, state, lid, d):
    await reorder("lessons", lid, d)
    await lesson_card(cb, state, lid)


@route("ln")
async def lesson_notify(cb, state, lid):
    l = await db.q1("SELECT title FROM lessons WHERE id=$1", lid)
    users = await db.q("SELECT id FROM users WHERE status='active' AND (access_until IS NULL OR access_until>=$1)",
                       db.today())
    n = 0
    for u in users:
        if await safe_send(cb.bot, u["id"], f"🔔 Нові матеріали в уроці «{esc(l['title'])}»",
                           kb([("📘 Відкрити урок", f"s:l:{lid}")])):
            n += 1
    await db.audit(cb.from_user.id, "notify lesson", f"lesson={lid} sent={n}")
    await cb.answer(f"Надіслано: {n}", show_alert=True)


# ---- створення уроку (майстер) ----
class LForm(StatesGroup):
    title = State()
    desc = State()
    order = State()
    cover = State()
    part = State()


@route("lnew")
async def lnew(cb, state):
    await state.set_state(LForm.title)
    await show(cb, "➕ <b>Новий урок</b>\n\nКрок 1/5. Введіть назву уроку:", CANCEL)


@router.message(LForm.title, F.text)
async def l_title(m, state):
    await state.update_data(title=m.text.strip())
    await state.set_state(LForm.desc)
    await m.answer("Крок 2/5. Введіть опис (або «-», щоб пропустити):", reply_markup=CANCEL)


@router.message(LForm.desc, F.text)
async def l_desc(m, state):
    t = m.text.strip()
    await state.update_data(desc="" if t == "-" else t)
    await state.set_state(LForm.order)
    await m.answer("Крок 3/5. Номер уроку в курсі (число) або «-», щоб додати в кінець:", reply_markup=CANCEL)


@router.message(LForm.order, F.text)
async def l_order(m, state):
    t = m.text.strip()
    if t != "-" and not t.isdigit():
        return await m.answer("Введіть число або «-».")
    await state.update_data(order=None if t == "-" else int(t))
    await state.set_state(LForm.cover)
    await m.answer("Крок 4/5. Надішліть фото-обкладинку або «-», щоб пропустити:", reply_markup=CANCEL)


@router.message(LForm.cover)
async def l_cover(m, state):
    cover = m.photo[-1].file_id if m.photo else None
    if not cover and (m.text or "").strip() != "-":
        return await m.answer("Надішліть фото або «-».")
    d = await state.get_data()
    pos = d.get("order")
    if pos is None:
        pos = (await db.qv("SELECT coalesce(max(position), 0) FROM lessons")) + 1
    else:
        await db.x("UPDATE lessons SET position=position+1 WHERE position>=$1", pos)
    lid = await db.qv("INSERT INTO lessons(title, description, position, cover) VALUES($1,$2,$3,$4) RETURNING id",
                      d["title"], d.get("desc", ""), pos, cover)
    await db.audit(m.from_user.id, "create lesson", f"id={lid} {d['title']}")
    await state.update_data(lid=lid)
    await state.set_state(LForm.part)
    await m.answer("Крок 5/5. Створимо першу частину. Введіть її назву (наприклад: Вступ):", reply_markup=CANCEL)


@router.message(LForm.part, F.text)
async def l_part(m, state):
    d = await state.get_data()
    pid = await new_part(d["lid"], m.text.strip(), m.from_user.id)
    await state.clear()
    await type_picker(m, pid, "✅ Урок і першу частину створено. Який матеріал додати?")


async def new_part(lid, title, admin_id):
    pos = (await db.qv("SELECT coalesce(max(position),0) FROM parts WHERE lesson_id=$1", lid)) + 1
    pid = await db.qv("INSERT INTO parts(lesson_id, title, position) VALUES($1,$2,$3) RETURNING id", lid, title, pos)
    await db.audit(admin_id, "create part", f"id={pid} lesson={lid}")
    return pid


async def type_picker(ev, pid, text="Оберіть тип матеріалу:"):
    lid = await db.qv("SELECT lesson_id FROM parts WHERE id=$1", pid)
    items = list(TYPE_LABELS.items())
    rows = [[(items[i][1], f"a:ut:{pid}:{items[i][0]}")] + ([(items[i + 1][1], f"a:ut:{pid}:{items[i + 1][0]}")] if i + 1 < len(items) else [])
            for i in range(0, len(items), 2)]
    rows.append([("✅ Готово", f"a:l:{lid}")])
    await show(ev, text, kb(*rows))


# ================= ЧАСТИНИ =================
class PForm(StatesGroup):
    title = State()


class PEdit(StatesGroup):
    title = State()


@route("pnew")
async def pnew(cb, state, lid):
    await state.set_state(PForm.title)
    await state.update_data(lid=lid)
    await show(cb, "Введіть назву нової частини:", kb([("❌ Скасувати", f"a:l:{lid}")]))


@router.message(PForm.title, F.text)
async def pnew_save(m, state):
    d = await state.get_data()
    await state.clear()
    pid = await new_part(d["lid"], m.text.strip(), m.from_user.id)
    await part_card(m, state, pid)


@route("p")
async def part_card(ev, state, pid):
    p = await db.q1("SELECT * FROM parts WHERE id=$1", pid)
    if not p:
        return await show(ev, "Частину не знайдено.", kb([("↩️ До уроків", "a:ls:0")]))
    mats = await db.q("SELECT * FROM materials WHERE part_id=$1 ORDER BY position, id", pid)
    btns = [[(f"{TYPE_LABELS.get(m['type'], '📎').split()[0]} {m['title']}", f"a:m:{m['id']}")] for m in mats]
    await show(ev, f"📂 <b>Частина: {esc(p['title'])}</b>\nМатеріалів: {len(mats)}", kb(
        *btns,
        [("➕ Додати матеріал", f"a:utp:{pid}")],
        [("✏️ Назва", f"a:pe:{pid}"), ("⬆️", f"a:pmv:{pid}:-1"), ("⬇️", f"a:pmv:{pid}:1")],
        [("🗑 Видалити частину", f"a:del:part:{pid}")],
        [("↩️ До уроку", f"a:l:{p['lesson_id']}")]))


@route("pmv")
async def part_move(cb, state, pid, d):
    await reorder("parts", pid, d, "lesson_id")
    await part_card(cb, state, pid)


@route("pe")
async def part_edit(cb, state, pid):
    await state.set_state(PEdit.title)
    await state.update_data(pid=pid)
    await show(cb, "Введіть нову назву частини:", kb([("❌ Скасувати", f"a:p:{pid}")]))


@router.message(PEdit.title, F.text)
async def part_edit_save(m, state):
    d = await state.get_data()
    await state.clear()
    await db.x("UPDATE parts SET title=$1 WHERE id=$2", m.text.strip(), d["pid"])
    await db.audit(m.from_user.id, "rename part", f"id={d['pid']}")
    await part_card(m, state, d["pid"])


# ================= РЕДАГУВАННЯ УРОКУ =================
class LEdit(StatesGroup):
    value = State()


@route("le")
async def lesson_edit(cb, state, lid):
    l = await db.q1("SELECT * FROM lessons WHERE id=$1", lid)
    await show(cb, f"✏️ <b>Редагування уроку</b>\n{esc(l['title'])}", kb(
        [("Назва", f"a:lf:{lid}:title"), ("Опис", f"a:lf:{lid}:desc")],
        [("Номер у курсі", f"a:lf:{lid}:pos"), ("День відкриття", f"a:lf:{lid}:rel")],
        [("Обкладинка", f"a:lf:{lid}:cover"),
         ("🙈 Приховати" if l["published"] else "👁 Опублікувати", f"a:lpub:{lid}")],
        [("↩️ До уроку", f"a:l:{lid}")]))


@route("lpub")
async def lesson_pub(cb, state, lid):
    await db.x("UPDATE lessons SET published = NOT published WHERE id=$1", lid)
    await db.audit(cb.from_user.id, "toggle publish", f"lesson={lid}")
    await lesson_edit(cb, state, lid)


@route("lf")
async def lesson_field(cb, state, lid, field):
    await state.set_state(LEdit.value)
    await state.update_data(lid=lid, field=field)
    hints = {"title": "Введіть нову назву:", "desc": "Введіть новий опис:",
             "pos": "Введіть новий номер уроку (число):",
             "rel": "На який день після старту учня відкривати урок? Число (0 = одразу) або «-», щоб завжди відкривати одразу:",
             "cover": "Надішліть нову фото-обкладинку або «-», щоб прибрати:"}
    await show(cb, hints[field], kb([("❌ Скасувати", f"a:le:{lid}")]))


@router.message(LEdit.value)
async def lesson_field_save(m, state):
    d = await state.get_data()
    lid, f = d["lid"], d["field"]
    t = (m.text or "").strip()
    if f == "title" and t:
        await db.x("UPDATE lessons SET title=$1 WHERE id=$2", t, lid)
    elif f == "desc" and t:
        await db.x("UPDATE lessons SET description=$1 WHERE id=$2", t, lid)
    elif f == "pos":
        if not t.isdigit():
            return await m.answer("Потрібно число.")
        await db.x("UPDATE lessons SET position=position+1 WHERE position>=$1 AND id<>$2", int(t), lid)
        await db.x("UPDATE lessons SET position=$1 WHERE id=$2", int(t), lid)
    elif f == "rel":
        if t == "-":
            await db.x("UPDATE lessons SET release_day=NULL WHERE id=$1", lid)
        elif t.isdigit():
            await db.x("UPDATE lessons SET release_day=$1 WHERE id=$2", int(t), lid)
        else:
            return await m.answer("Потрібно число або «-».")
    elif f == "cover":
        if m.photo:
            await db.x("UPDATE lessons SET cover=$1 WHERE id=$2", m.photo[-1].file_id, lid)
        elif t == "-":
            await db.x("UPDATE lessons SET cover=NULL WHERE id=$1", lid)
        else:
            return await m.answer("Надішліть фото або «-».")
    else:
        return await m.answer("Не зрозумів, спробуйте ще раз.")
    await state.clear()
    await db.audit(m.from_user.id, "edit lesson", f"id={lid} field={f}")
    await lesson_card(m, state, lid)


# ================= ЗАВАНТАЖЕННЯ =================
@route("up")
async def upload_lessons(cb, state, page=0):
    total = await db.qv("SELECT count(*) FROM lessons")
    rows = await db.q("SELECT * FROM lessons ORDER BY position, id LIMIT $1 OFFSET $2", PER, page * PER)
    btns = [[(f"{r['position']}. {r['title']}", f"a:upl:{r['id']}")] for r in rows]
    await show(cb, "📤 <b>Завантаження матеріалів</b>\n\nОберіть урок:" if rows else
               "📤 Спочатку створіть урок.", kb(
        *btns, pager(page, total, PER, "a:up"), [("➕ Створити урок", "a:lnew")], [("↩️ Назад", "a:menu")]))


@route("upl")
async def upload_parts(cb, state, lid):
    parts = await db.q("SELECT * FROM parts WHERE lesson_id=$1 ORDER BY position, id", lid)
    btns = [[(f"📂 {p['title']}", f"a:utp:{p['id']}")] for p in parts]
    await show(cb, "Оберіть частину уроку:", kb(*btns, [("➕ Нова частина", f"a:pnew:{lid}")], [("↩️ Назад", "a:up:0")]))


@route("utp")
async def utp(cb, state, pid):
    await type_picker(cb, pid)


class UForm(StatesGroup):
    content = State()
    title = State()


@route("ut")
async def ut(cb, state, pid, typ):
    await state.set_state(UForm.content)
    await state.update_data(pid=pid, type=typ)
    await show(cb, f"{TYPE_LABELS[typ]}\n\n{HINT[typ]}", kb([("❌ Скасувати", f"a:p:{pid}")]))


async def read_content(m, typ):
    """-> dict(file_id, kind, text, url, default) або рядок з помилкою."""
    if typ == "text":
        if not m.text:
            return "Надішліть текст повідомленням."
        return dict(file_id=None, kind=None, text=m.text, url=None, default=m.text[:40])
    if typ == "link":
        if not m.text or not m.text.strip().startswith("http"):
            return "Надішліть посилання, що починається з http."
        return dict(file_id=None, kind=None, text=None, url=m.text.strip(), default=m.text.strip()[:60])
    fid, kind, name = extract_file(m, typ)
    if not fid:
        return "Не бачу файлу потрібного типу. Спробуйте ще раз (для презентації/PDF — надсилайте як документ)."
    return dict(file_id=fid, kind=kind, text=None, url=None, default=name or TYPE_LABELS[typ])


@router.message(UForm.content)
async def got_content(m, state):
    d = await state.get_data()
    res = await read_content(m, d["type"])
    if isinstance(res, str):
        return await m.answer(res)
    await state.update_data(**{k: v for k, v in res.items()})
    await state.set_state(UForm.title)
    await m.answer(f"Введіть назву матеріалу (або «-», щоб узяти «{esc(res['default'])}»):")


@router.message(UForm.title, F.text)
async def got_title(m, state):
    d = await state.get_data()
    t = m.text.strip()
    title = d["default"] if t == "-" else t
    mid = await db.qv(
        """INSERT INTO materials(part_id, type, kind, title, file_id, text, url, position)
           VALUES($1,$2,$3,$4,$5,$6,$7,(SELECT coalesce(max(position),0)+1 FROM materials WHERE part_id=$1))
           RETURNING id""",
        d["pid"], d["type"], d["kind"], title, d["file_id"], d["text"], d["url"])
    await state.clear()
    await db.audit(m.from_user.id, "upload material", f"id={mid} part={d['pid']} type={d['type']}")
    await material_card(m, state, mid, "✅ Матеріал збережено.\n\n")


# ================= КАРТКА МАТЕРІАЛУ =================
@route("m")
async def material_card(ev, state, mid, note=""):
    m = await db.q1("""SELECT m.*, p.lesson_id, p.title AS ptitle FROM materials m
                       JOIN parts p ON p.id=m.part_id WHERE m.id=$1""", mid)
    if not m:
        return await show(ev, "Матеріал не знайдено.", kb([("↩️ До уроків", "a:ls:0")]))
    text = (f"{note}{TYPE_LABELS.get(m['type'], '📎')}\n<b>{esc(m['title'])}</b>\nЧастина: {esc(m['ptitle'])}")
    await show(ev, text, kb(
        [("👁 Переглянути", f"a:mv:{mid}"), ("🔄 Замінити файл", f"a:mr:{mid}")],
        [("✏️ Назва", f"a:mn:{mid}"), ("📦 Перемістити", f"a:mvl:{mid}:0")],
        [("➕ Ще матеріал", f"a:utp:{m['part_id']}"), ("🗑 Видалити", f"a:del:material:{mid}")],
        [("↩️ До частини", f"a:p:{m['part_id']}"), ("📚 До уроку", f"a:l:{m['lesson_id']}")]))


@route("mv")
async def material_view(cb, state, mid):
    m = await db.q1("SELECT * FROM materials WHERE id=$1", mid)
    await cb.answer()
    try:
        await send_material(cb.bot, cb.from_user.id, m)
    except Exception as e:
        await cb.message.answer(f"⚠️ Не вдалося надіслати: {esc(e)}")


class RForm(StatesGroup):
    content = State()


class NForm(StatesGroup):
    title = State()


@route("mr")
async def material_replace(cb, state, mid):
    m = await db.q1("SELECT type FROM materials WHERE id=$1", mid)
    await state.set_state(RForm.content)
    await state.update_data(mid=mid, type=m["type"])
    await show(cb, f"🔄 Заміна. {HINT[m['type']]}", kb([("❌ Скасувати", f"a:m:{mid}")]))


@router.message(RForm.content)
async def material_replace_save(m, state):
    d = await state.get_data()
    res = await read_content(m, d["type"])
    if isinstance(res, str):
        return await m.answer(res)
    await db.x("UPDATE materials SET file_id=$1, kind=$2, text=$3, url=$4 WHERE id=$5",
               res["file_id"], res["kind"], res["text"], res["url"], d["mid"])
    await state.clear()
    await db.audit(m.from_user.id, "replace material", f"id={d['mid']}")
    await material_card(m, state, d["mid"], "✅ Замінено.\n\n")


@route("mn")
async def material_rename(cb, state, mid):
    await state.set_state(NForm.title)
    await state.update_data(mid=mid)
    await show(cb, "Введіть нову назву матеріалу:", kb([("❌ Скасувати", f"a:m:{mid}")]))


@router.message(NForm.title, F.text)
async def material_rename_save(m, state):
    d = await state.get_data()
    await state.clear()
    await db.x("UPDATE materials SET title=$1 WHERE id=$2", m.text.strip(), d["mid"])
    await db.audit(m.from_user.id, "rename material", f"id={d['mid']}")
    await material_card(m, state, d["mid"])


@route("mvl")
async def move_lessons(cb, state, mid, page):
    total = await db.qv("SELECT count(*) FROM lessons")
    rows = await db.q("SELECT * FROM lessons ORDER BY position, id LIMIT $1 OFFSET $2", PER, page * PER)
    btns = [[(f"{r['position']}. {r['title']}", f"a:mvp:{mid}:{r['id']}")] for r in rows]
    await show(cb, "📦 Куди перемістити? Оберіть урок:", kb(
        *btns, pager(page, total, PER, f"a:mvl:{mid}"), [("↩️ Скасувати", f"a:m:{mid}")]))


@route("mvp")
async def move_parts(cb, state, mid, lid):
    parts = await db.q("SELECT * FROM parts WHERE lesson_id=$1 ORDER BY position, id", lid)
    btns = [[(f"📂 {p['title']}", f"a:mvd:{mid}:{p['id']}")] for p in parts]
    await show(cb, "Оберіть частину:" if parts else "У цьому уроці немає частин.",
               kb(*btns, [("↩️ Назад", f"a:mvl:{mid}:0")]))


@route("mvd")
async def move_do(cb, state, mid, pid):
    await db.x("""UPDATE materials SET part_id=$1,
                  position=(SELECT coalesce(max(position),0)+1 FROM materials WHERE part_id=$1) WHERE id=$2""", pid, mid)
    await db.audit(cb.from_user.id, "move material", f"id={mid} to part={pid}")
    await material_card(cb, state, mid, "✅ Переміщено.\n\n")


# ================= ВИДАЛЕННЯ (з підтвердженням) =================
TABLE = {"lesson": "lessons", "part": "parts", "material": "materials", "test": "tests", "question": "questions"}
NAMES = {"lesson": "урок разом з усіма частинами та матеріалами", "part": "частину разом з матеріалами",
         "material": "матеріал", "test": "тест разом з результатами", "question": "питання"}


@route("del")
async def del_ask(cb, state, kind, id_):
    back = {"lesson": f"a:l:{id_}", "part": f"a:p:{id_}", "material": f"a:m:{id_}",
            "test": f"a:t:{id_}", "question": f"a:q:{id_}"}[kind]
    await show(cb, f"⚠️ Видалити {NAMES[kind]}?\n\nДію не можна скасувати.",
               kb([("🗑 Так, видалити", f"a:dely:{kind}:{id_}")], [("↩️ Скасувати", back)]))


@route("dely")
async def del_do(cb, state, kind, id_):
    parent = "a:menu"
    if kind == "lesson":
        parent = "a:ls:0"
    elif kind == "part":
        parent = f"a:l:{await db.qv('SELECT lesson_id FROM parts WHERE id=$1', id_)}"
    elif kind == "material":
        parent = f"a:p:{await db.qv('SELECT part_id FROM materials WHERE id=$1', id_)}"
    elif kind == "test":
        parent = "a:tests:0"
    elif kind == "question":
        parent = f"a:qs:{await db.qv('SELECT test_id FROM questions WHERE id=$1', id_)}"
    await db.x(f"DELETE FROM {TABLE[kind]} WHERE id=$1", id_)
    await db.audit(cb.from_user.id, f"delete {kind}", f"id={id_}")
    await show(cb, "🗑 Видалено.", kb([("↩️ Далі", parent)]))
