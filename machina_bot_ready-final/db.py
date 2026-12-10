# -*- coding: utf-8 -*-
"""База студентів і прогресу (SQLite). Файл лежить у DATA_DIR/machina.db."""
import json
import secrets
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS students(
    id {PK},
    tg_id {BIG} UNIQUE,
    token TEXT UNIQUE,
    name TEXT,
    username TEXT,
    email TEXT,
    package TEXT NOT NULL DEFAULT 'self',
    paid_at TEXT NOT NULL,
    access_until TEXT NOT NULL,
    curator TEXT,
    note TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events(
    student_id INTEGER NOT NULL,
    key TEXT NOT NULL,
    ts TEXT NOT NULL,
    PRIMARY KEY(student_id, key)
);
CREATE TABLE IF NOT EXISTS quiz_runs(
    id {PK},
    student_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    ref TEXT NOT NULL,
    questions TEXT NOT NULL,
    idx INTEGER NOT NULL DEFAULT 0,
    score INTEGER NOT NULL DEFAULT 0,
    done INTEGER NOT NULL DEFAULT 0,
    started_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS polls(
    poll_id TEXT PRIMARY KEY,
    run_id INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS media(
    key TEXT PRIMARY KEY,
    file_id TEXT NOT NULL,
    kind TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS lesson_tests(
    lesson_no INTEGER PRIMARY KEY,
    questions TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS course_materials(
    id {PK},
    lesson_no INTEGER NOT NULL,
    topic_id TEXT,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    file_id TEXT NOT NULL,
    file_type TEXT NOT NULL,
    archived INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def now_utc():
    return datetime.now(timezone.utc)


def iso(dt):
    return dt.astimezone(timezone.utc).isoformat()


def parse(s):
    return datetime.fromisoformat(s)


class DB:
    """Postgres (Neon), якщо задано DATABASE_URL, інакше локальний SQLite (для тестів)."""

    def __init__(self, path=None, url=None):
        self.pg = bool(url)
        self.url = url
        self.path = path
        self.lock = threading.RLock()
        self.conn = None
        self._connect()
        schema = SCHEMA.format(
            PK="SERIAL PRIMARY KEY" if self.pg else "INTEGER PRIMARY KEY AUTOINCREMENT",
            BIG="BIGINT" if self.pg else "INTEGER")
        for stmt in [x.strip() for x in schema.split(";") if x.strip()]:
            self.x(stmt)

    def _connect(self):
        if self.pg:
            import psycopg
            from psycopg.rows import dict_row
            self.conn = psycopg.connect(self.url, autocommit=True, row_factory=dict_row,
                                        connect_timeout=15)
        else:
            self.conn = sqlite3.connect(self.path, check_same_thread=False)
            self.conn.row_factory = sqlite3.Row

    def _run(self, sql, args, fetch, want_id=False):
        if self.pg:
            sql = sql.replace("?", "%s")
            if want_id:
                sql += " RETURNING id"
        for attempt in (1, 2):
            try:
                cur = self.conn.execute(sql, tuple(args))
                if fetch:
                    return cur.fetchall()
                if want_id:
                    return cur.fetchone()["id"] if self.pg else cur.lastrowid
                if not self.pg:
                    self.conn.commit()
                return cur.rowcount
            except Exception as e:
                # Neon засинає й рве зʼєднання — перепідключаємось і пробуємо ще раз
                if self.pg and attempt == 1 and e.__class__.__name__ in ("OperationalError", "InterfaceError"):
                    try:
                        self._connect()
                    except Exception:
                        raise e
                    continue
                raise

    def q(self, sql, args=(), one=False):
        with self.lock:
            rows = self._run(sql, args, fetch=True)
        return (rows[0] if rows else None) if one else rows

    def x(self, sql, args=(), want_id=False):
        with self.lock:
            return self._run(sql, args, fetch=False, want_id=want_id)

    # --- студенти ---
    def create_student(self, name, username=None, package="self", email=None,
                       tg_id=None, days=90):
        token = secrets.token_urlsafe(8)
        now = now_utc()
        sid = self.x(
            "INSERT INTO students(tg_id, token, name, username, email, package, paid_at,"
            " access_until, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (tg_id, token, name, ((username or "").lstrip("@").lower() or None), email, package,
             iso(now), iso(now + timedelta(days=days)), iso(now)), want_id=True)
        return sid, token

    def by_tg(self, tg_id):
        return self.q("SELECT * FROM students WHERE tg_id=?", (tg_id,), one=True)

    def by_token(self, token):
        return self.q("SELECT * FROM students WHERE token=?", (token,), one=True)

    def by_username(self, username):
        if not username:
            return None
        return self.q("SELECT * FROM students WHERE LOWER(username)=?",
                      (username.lstrip("@").lower(),), one=True)

    def by_id(self, sid):
        return self.q("SELECT * FROM students WHERE id=?", (sid,), one=True)

    def bind(self, sid, tg_id, username, name):
        self.x("UPDATE students SET tg_id=?, username=COALESCE(?, username),"
               " name=COALESCE(NULLIF(name,''), ?) WHERE id=?", (tg_id, username, name, sid))

    def all_students(self):
        return self.q("SELECT * FROM students ORDER BY id")

    def bound_students(self):
        return self.q("SELECT * FROM students WHERE tg_id IS NOT NULL")

    def delete_student(self, sid):
        for t in ("events", "quiz_runs"):
            self.x(f"DELETE FROM {t} WHERE student_id=?", (sid,))
        self.x("DELETE FROM students WHERE id=?", (sid,))

    def set_field(self, sid, field, value):
        assert field in ("package", "curator", "note", "access_until", "paid_at")
        self.x(f"UPDATE students SET {field}=? WHERE id=?", (value, sid))

    # --- події / прогрес ---
    def has_event(self, sid, key):
        return self.q("SELECT 1 FROM events WHERE student_id=? AND key=?", (sid, key), one=True) is not None

    def add_event(self, sid, key):
        """True, якщо подію додано вперше."""
        n = self.x("INSERT INTO events(student_id,key,ts) VALUES(?,?,?) ON CONFLICT DO NOTHING",
                   (sid, key, iso(now_utc())))
        return n > 0

    def all_events(self):
        return self.q("SELECT student_id, key, ts FROM events")

    def event_time(self, sid, key):
        r = self.q("SELECT ts FROM events WHERE student_id=? AND key=?", (sid, key), one=True)
        return parse(r["ts"]) if r else None

    def events(self, sid):
        return self.q("SELECT key, ts FROM events WHERE student_id=? ORDER BY ts", (sid,))

    # --- квізи ---
    def new_run(self, sid, kind, ref, questions):
        return self.x(
            "INSERT INTO quiz_runs(student_id,kind,ref,questions,started_at) VALUES(?,?,?,?,?)",
            (sid, kind, ref, json.dumps(questions, ensure_ascii=False), iso(now_utc())),
            want_id=True)

    def run(self, run_id):
        return self.q("SELECT * FROM quiz_runs WHERE id=?", (run_id,), one=True)

    def update_run(self, run_id, idx, score):
        self.x("UPDATE quiz_runs SET idx=?, score=? WHERE id=?", (idx, score, run_id))

    def finish_run(self, run_id):
        self.x("UPDATE quiz_runs SET done=1, finished_at=? WHERE id=?", (iso(now_utc()), run_id))

    def add_poll(self, poll_id, run_id):
        self.x("INSERT INTO polls(poll_id, run_id) VALUES(?,?) ON CONFLICT(poll_id) DO UPDATE SET run_id=excluded.run_id", (poll_id, run_id))

    def run_by_poll(self, poll_id):
        r = self.q("SELECT run_id FROM polls WHERE poll_id=?", (poll_id,), one=True)
        return self.run(r["run_id"]) if r else None

    def finished_runs(self, sid, kind=None, ref=None):
        sql = "SELECT * FROM quiz_runs WHERE student_id=? AND done=1"
        args = [sid]
        if kind:
            sql += " AND kind=?"
            args.append(kind)
        if ref is not None:
            sql += " AND ref=?"
            args.append(str(ref))
        return self.q(sql + " ORDER BY id", args)

    # --- медіа (file_id відео/PDF/стікерів) ---
    def set_media(self, key, file_id, kind):
        self.x("INSERT INTO media(key,file_id,kind) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET file_id=excluded.file_id, kind=excluded.kind", (key, file_id, kind))

    def get_media(self, key):
        return self.q("SELECT * FROM media WHERE key=?", (key,), one=True)

    def all_media(self):
        return self.q("SELECT key, kind FROM media ORDER BY key")


    # --- матеріали курсу з окремим керуванням для кожного уроку/підтеми ---
    def add_course_material(self, lesson_no, topic_id, kind, title, file_id, file_type):
        now = iso(now_utc())
        return self.x(
            "INSERT INTO course_materials(lesson_no,topic_id,kind,title,file_id,file_type,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (int(lesson_no), topic_id, kind, title, file_id, file_type, now, now), want_id=True)

    def course_material(self, material_id):
        return self.q("SELECT * FROM course_materials WHERE id=?", (int(material_id),), one=True)

    def course_materials(self, lesson_no=None, topic_id=None, include_archived=False):
        sql = "SELECT * FROM course_materials WHERE 1=1"
        args = []
        if lesson_no is not None:
            sql += " AND lesson_no=?"; args.append(int(lesson_no))
        if topic_id is not None:
            sql += " AND topic_id=?"; args.append(topic_id)
        if not include_archived:
            sql += " AND archived=0"
        return self.q(sql + " ORDER BY id", args)

    def update_course_material(self, material_id, **fields):
        allowed = {"title", "file_id", "file_type", "kind", "archived"}
        fields = {k: v for k, v in fields.items() if k in allowed}
        if not fields:
            return
        fields["updated_at"] = iso(now_utc())
        sql = ",".join(f"{k}=?" for k in fields)
        self.x(f"UPDATE course_materials SET {sql} WHERE id=?", (*fields.values(), int(material_id)))

    def delete_course_material(self, material_id):
        self.x("DELETE FROM course_materials WHERE id=?", (int(material_id),))

    # --- власні підсумкові тести уроків ---
    def set_lesson_test(self, lesson_no, questions):
        self.x("INSERT INTO lesson_tests(lesson_no,questions,updated_at) VALUES(?,?,?) "
               "ON CONFLICT(lesson_no) DO UPDATE SET questions=excluded.questions, updated_at=excluded.updated_at",
               (int(lesson_no), json.dumps(questions, ensure_ascii=False), iso(now_utc())))

    def get_lesson_test(self, lesson_no):
        row = self.q("SELECT questions FROM lesson_tests WHERE lesson_no=?", (int(lesson_no),), one=True)
        return json.loads(row["questions"]) if row else None
