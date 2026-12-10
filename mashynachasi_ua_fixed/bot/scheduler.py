"""Автоматизація: розклад уроків, нагадування, контроль доступу, щотижнева резервна копія."""
import logging
from datetime import timedelta

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from aiogram.types import BufferedInputFile

from . import db
from .auth import admin_ids
from .ui import esc, kb, safe_send

logger = logging.getLogger(__name__)
sched = AsyncIOScheduler()


def plan(bot):
    hour = int(db.S["send_hour"])
    tzname = db.S["timezone"]
    sched.add_job(daily, "cron", hour=hour, minute=0, timezone=tzname, args=[bot],
                  id="daily", replace_existing=True, misfire_grace_time=3600)
    sched.add_job(weekly_backup, "cron", day_of_week="mon", hour=hour, minute=30, timezone=tzname,
                  args=[bot], id="backup", replace_existing=True, misfire_grace_time=3600)


def start(bot):
    plan(bot)
    sched.start()


async def daily(bot):
    try:
        await expire_access(bot)
        if db.S["notif_schedule"] == "1":
            await release_lessons(bot)
        if db.S["notif_remind"] == "1":
            await send_reminders(bot)
    except Exception:
        logger.exception("daily job failed")


async def expire_access(bot):
    today = db.today()
    rows = await db.q("UPDATE users SET status='expired' WHERE status='active' AND access_until < $1 RETURNING id", today)
    for r in rows:
        await safe_send(bot, r["id"], "⌛ Термін доступу до курсу закінчився. Напишіть у підтримку, щоб продовжити.",
                        kb([("💬 Підтримка", "s:support")]))
    if db.S["notif_expire"] == "1":
        soon = await db.q("SELECT id, access_until FROM users WHERE status='active' AND access_until = $1",
                          today + timedelta(days=3))
        for r in soon:
            await safe_send(bot, r["id"], f"⏳ Доступ до курсу закінчується через 3 дні ({r['access_until']:%d.%m.%Y}).",
                            kb([("💬 Продовжити", "s:support")]))


async def release_lessons(bot):
    today = db.today()
    lessons = await db.q("SELECT * FROM lessons WHERE published AND release_day IS NOT NULL")
    if not lessons:
        return
    users = await db.q("SELECT id, start_date FROM users WHERE status='active' AND start_date IS NOT NULL "
                       "AND (access_until IS NULL OR access_until >= $1)", today)
    for u in users:
        day = (today - u["start_date"]).days
        for l in lessons:
            if l["release_day"] == day:
                await safe_send(bot, u["id"], f"📚 <b>Новий урок відкрито!</b>\n{esc(l['title'])}",
                                kb([("📘 Відкрити урок", f"s:l:{l['id']}")]))


async def send_reminders(bot, force=False):
    today = db.today()
    rows = await db.q(
        """SELECT u.id, (SELECT count(*) FROM lessons l WHERE l.published
              AND (l.release_day IS NULL OR l.release_day <= ($1::date - coalesce(u.start_date, $1::date)))
              AND NOT EXISTS(SELECT 1 FROM progress p WHERE p.user_id=u.id AND p.lesson_id=l.id)) AS pending
           FROM users u WHERE u.status='active' AND (u.access_until IS NULL OR u.access_until >= $1)
             AND ($2 OR coalesce(u.last_active, u.registered_at) < now() - interval '3 days')
             AND ($2 OR u.last_reminded IS NULL OR u.last_reminded <= $1::date - 3)""", today, force)
    n = 0
    for r in rows:
        if r["pending"] > 0:
            if await safe_send(bot, r["id"], f"⏰ У вас незавершених уроків: <b>{r['pending']}</b>. Продовжимо заняття?",
                               kb([("📚 До уроків", "s:ls:0")])):
                n += 1
                await db.x("UPDATE users SET last_reminded=$1 WHERE id=$2", today, r["id"])
    return n


async def weekly_backup(bot):
    try:
        data = await db.make_backup()
        for a in await admin_ids():
            try:
                await bot.send_document(a, BufferedInputFile(data, filename=f"mashyna_backup_{db.today()}.json.gz"),
                                        caption="💾 Щотижнева резервна копія")
            except Exception:
                logger.warning("backup send failed for %s", a)
    except Exception:
        logger.exception("weekly backup failed")
