import asyncio
import html

from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

TYPE_LABELS = {
    "video": "🎬 Відео", "presentation": "📊 Презентація", "pdf": "📄 PDF",
    "text": "📝 Текст", "image": "🖼 Зображення", "link": "🔗 Посилання", "file": "📎 Інший файл",
}


def esc(s):
    return html.escape("" if s is None else str(s))


def kb(*rows):
    out = []
    for r in rows:
        line = []
        for t, d in r:
            if d.startswith("http"):
                line.append(InlineKeyboardButton(text=t, url=d))
            else:
                line.append(InlineKeyboardButton(text=t, callback_data=d))
        if line:
            out.append(line)
    return InlineKeyboardMarkup(inline_keyboard=out)


def pager(page, total, per, prefix, noop="a:noop"):
    pages = max(1, (total + per - 1) // per)
    if pages <= 1:
        return []
    row = []
    if page > 0:
        row.append(("⬅️", f"{prefix}:{page - 1}"))
    row.append((f"{page + 1}/{pages}", noop))
    if page < pages - 1:
        row.append(("➡️", f"{prefix}:{page + 1}"))
    return row


async def show(ev, text, markup=None):
    text = text[:4000]
    if isinstance(ev, CallbackQuery):
        try:
            await ev.message.edit_text(text, reply_markup=markup)
        except TelegramBadRequest as e:
            if "not modified" not in str(e):
                await ev.message.answer(text, reply_markup=markup)
        try:
            await ev.answer()
        except Exception:
            pass
    else:
        await ev.answer(text, reply_markup=markup)


def extract_file(m, typ):
    """-> (file_id, kind, назва файлу) або (None, None, None)."""
    c = []
    if m.video:
        c.append((m.video.file_id, "video", m.video.file_name))
    if m.video_note:
        c.append((m.video_note.file_id, "video_note", None))
    if m.document:
        c.append((m.document.file_id, "document", m.document.file_name))
    if m.photo:
        c.append((m.photo[-1].file_id, "photo", None))
    if m.audio:
        c.append((m.audio.file_id, "audio", m.audio.file_name))
    if m.voice:
        c.append((m.voice.file_id, "voice", None))
    allowed = {
        "video": ("video", "video_note", "document"),
        "image": ("photo", "document"),
        "presentation": ("document",),
        "pdf": ("document",),
    }.get(typ)
    for item in c:
        if allowed is None or item[1] in allowed:
            return item
    return None, None, None


async def send_material(bot, chat_id, m, protect=False):
    t = m["type"]
    title = esc(m["title"])
    if t == "text":
        raw = m["text"] or ""
        chunks = [raw[i:i + 3500] for i in range(0, len(raw), 3500)] or [""]
        for i, ch in enumerate(chunks):
            head = f"📝 <b>{title}</b>\n\n" if i == 0 else ""
            await bot.send_message(chat_id, head + esc(ch), protect_content=protect)
        return
    if t == "link":
        url = esc(m["url"])
        await bot.send_message(chat_id, f'🔗 <a href="{url}">{title}</a>', protect_content=protect)
        return
    icon = TYPE_LABELS.get(t, "📎").split()[0]
    cap = f"{icon} {title}"
    k, fid = m["kind"] or "document", m["file_id"]
    if k == "video":
        await bot.send_video(chat_id, fid, caption=cap, protect_content=protect)
    elif k == "photo":
        await bot.send_photo(chat_id, fid, caption=cap, protect_content=protect)
    elif k == "audio":
        await bot.send_audio(chat_id, fid, caption=cap, protect_content=protect)
    elif k == "voice":
        await bot.send_voice(chat_id, fid, caption=cap, protect_content=protect)
    elif k == "video_note":
        await bot.send_video_note(chat_id, fid, protect_content=protect)
    else:
        await bot.send_document(chat_id, fid, caption=cap, protect_content=protect)


async def safe_send(bot, uid, text, markup=None, **kw):
    try:
        await bot.send_message(uid, text, reply_markup=markup, **kw)
        return True
    except TelegramRetryAfter as e:
        await asyncio.sleep(e.retry_after)
        return await safe_send(bot, uid, text, markup, **kw)
    except Exception:
        return False
