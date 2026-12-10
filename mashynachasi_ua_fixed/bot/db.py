import gzip
import json
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

import asyncpg

from .config import DATABASE_URL

logger = logging.getLogger(__name__)
pool: asyncpg.Pool = None
SCHEMA_NAME = "mc"  # окрема схема: старі таблиці в public не чіпаємо

TABLES = ["users", "admins", "lessons", "parts", "materials", "tests", "questions",
          "attempts", "progress", "settings", "audit_log"]
SERIAL_TABLES = ["lessons", "parts", "materials", "tests", "questions", "attempts", "audit_log"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id BIGINT PRIMARY KEY, name TEXT, username TEXT,
  registered_at TIMESTAMPTZ DEFAULT now(), package TEXT,
  start_date DATE, access_until DATE, status TEXT DEFAULT 'pending',
  notes TEXT DEFAULT '', last_active TIMESTAMPTZ, last_reminded DATE,
  finished_notified BOOLEAN DEFAULT FALSE);
CREATE TABLE IF NOT EXISTS admins(
  id BIGINT PRIMARY KEY, added_by BIGINT, added_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE IF NOT EXISTS lessons(
  id SERIAL PRIMARY KEY, title TEXT NOT NULL, description TEXT DEFAULT '',
  position INT DEFAULT 0, cover TEXT, release_day INT,
  published BOOLEAN DEFAULT TRUE, created_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE IF NOT EXISTS parts(
  id SERIAL PRIMARY KEY, lesson_id INT REFERENCES lessons(id) ON DELETE CASCADE,
  title TEXT NOT NULL, position INT DEFAULT 0);
CREATE TABLE IF NOT EXISTS materials(
  id SERIAL PRIMARY KEY, part_id INT REFERENCES parts(id) ON DELETE CASCADE,
  type TEXT NOT NULL, kind TEXT, title TEXT, file_id TEXT, text TEXT, url TEXT,
  position INT DEFAULT 0, created_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE IF NOT EXISTS tests(
  id SERIAL PRIMARY KEY, title TEXT NOT NULL,
  lesson_id INT REFERENCES lessons(id) ON DELETE SET NULL,
  attempts INT DEFAULT 3, pass_score INT DEFAULT 70, time_limit INT DEFAULT 0);
CREATE TABLE IF NOT EXISTS questions(
  id SERIAL PRIMARY KEY, test_id INT REFERENCES tests(id) ON DELETE CASCADE,
  text TEXT NOT NULL, options JSONB NOT NULL, correct INT NOT NULL, position INT DEFAULT 0);
CREATE TABLE IF NOT EXISTS attempts(
  id SERIAL PRIMARY KEY, user_id BIGINT REFERENCES users(id) ON DELETE CASCADE,
  test_id INT REFERENCES tests(id) ON DELETE CASCADE, score INT, passed BOOLEAN,
  answers JSONB DEFAULT '[]', started_at TIMESTAMPTZ DEFAULT now(), finished_at TIMESTAMPTZ);
CREATE TABLE IF NOT EXISTS progress(
  user_id BIGINT REFERENCES users(id) ON DELETE CASCADE,
  lesson_id INT REFERENCES lessons(id) ON DELETE CASCADE,
  completed_at TIMESTAMPTZ DEFAULT now(), PRIMARY KEY(user_id, lesson_id));
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS audit_log(
  id SERIAL PRIMARY KEY, admin_id BIGINT, action TEXT, details TEXT,
  created_at TIMESTAMPTZ DEFAULT now());
"""

DEFAULTS = {
    "course_name": "Машина часів",
    "course_desc": "Курс англійської мови в Telegram",
    "duration_days": "90",
    "send_hour": "10",
    "timezone": "Europe/Kyiv",
    "notif_schedule": "1",
    "notif_remind": "1",
    "notif_expire": "1",
    "welcome_text": "Вітаю у курсі «{course}»! Тут ви знайдете уроки, відео, матеріали та тести.",
    "support_contact": "@support",
    "registration_mode": "approval",  # approval | open
    "protect_content": "0",
}
S = dict(DEFAULTS)


async def _init_conn(conn):
    await conn.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")


async def init():
    global pool
    c = await asyncpg.connect(DATABASE_URL)
    await c.execute(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA_NAME}")
    await c.close()
    pool = await asyncpg.create_pool(
        DATABASE_URL, min_size=1, max_size=8, init=_init_conn,
        server_settings={"search_path": SCHEMA_NAME},
    )
    await pool.execute(SCHEMA)
    await load_settings()


async def close():
    global pool
    if pool is not None:
        try:
            await pool.close()
        finally:
            pool = None


async def q(sql, *a):
    return await pool.fetch(sql, *a)


async def q1(sql, *a):
    return await pool.fetchrow(sql, *a)


async def qv(sql, *a):
    return await pool.fetchval(sql, *a)


async def x(sql, *a):
    return await pool.execute(sql, *a)


async def load_settings():
    for r in await q("SELECT key, value FROM settings"):
        S[r["key"]] = r["value"]


async def set_setting(k, v):
    await x("INSERT INTO settings(key, value) VALUES($1, $2) ON CONFLICT(key) DO UPDATE SET value=$2", k, v)
    S[k] = v


def tz():
    try:
        return ZoneInfo(S["timezone"])
    except Exception:
        return ZoneInfo("UTC")


def today():
    return datetime.now(tz()).date()


async def audit(admin_id, action, details=""):
    await x("INSERT INTO audit_log(admin_id, action, details) VALUES($1,$2,$3)", admin_id, action, details)


async def progress_info(uid):
    total = await qv("SELECT count(*) FROM lessons WHERE published")
    done = await qv("SELECT count(*) FROM progress p JOIN lessons l ON l.id=p.lesson_id "
                    "WHERE p.user_id=$1 AND l.published", uid)
    return done, total


async def question_stats(test_id=None):
    """[(qid, text, correct, total)] — від найскладніших до найлегших."""
    if test_id:
        rows = await q("SELECT answers FROM attempts WHERE finished_at IS NOT NULL AND test_id=$1", test_id)
    else:
        rows = await q("SELECT answers FROM attempts WHERE finished_at IS NOT NULL")
    agg = {}
    for r in rows:
        for a in r["answers"] or []:
            c = agg.setdefault(a["q"], [0, 0])
            c[1] += 1
            c[0] += 1 if a.get("ok") else 0
    if not agg:
        return []
    qs = await q("SELECT id, text FROM questions WHERE id = ANY($1::int[])", list(agg))
    out = [(r["id"], r["text"], agg[r["id"]][0], agg[r["id"]][1]) for r in qs]
    out.sort(key=lambda t: t[2] / t[3])
    return out


async def make_backup() -> bytes:
    data = {}
    for t in TABLES:
        txt = await qv(f"SELECT coalesce(json_agg(t), '[]'::json)::text FROM {t} t")
        data[t] = json.loads(txt)
    return gzip.compress(json.dumps(data, ensure_ascii=False).encode())
