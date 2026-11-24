"""SQLite storage for the admin portal (standard library only, one file)."""
import os
import secrets
import sqlite3
from contextlib import contextmanager
from pathlib import Path

DB_PATH = Path(os.getenv("SCHOOL_DB", Path(__file__).parent.parent / "data" / "school.db"))

SCHEMA = """
create table if not exists classes (
    id integer primary key, name text not null unique, grade integer not null, teacher text not null default '', join_code text);
create table if not exists students (
    id integer primary key, class_id integer not null references classes(id) on delete cascade,
    first_name text not null, last_name text not null default '', roll_no text not null default '');
create table if not exists schedule (
    id integer primary key, class_id integer not null references classes(id) on delete cascade,
    weekday integer not null, start text not null, minutes integer not null, lesson_id text not null);
create table if not exists assessments (
    id integer primary key, student_id integer not null references students(id) on delete cascade,
    lesson_id text not null, correct integer not null, total integer not null,
    audio_seconds real not null default 0, tokens integer not null default 0, taken_at text not null);
create table if not exists users (
    id integer primary key, username text not null unique collate nocase, password_hash text not null,
    role text not null check (role in ('admin', 'teacher')), created_at text not null default current_timestamp);
create table if not exists tests (
    id integer primary key, class_id integer not null references classes(id) on delete cascade,
    title text not null, kind text not null check (kind in ('basic', 'scenario', 'custom')),
    lesson_id text, scenario text not null default '', created_at text not null default current_timestamp);
create table if not exists test_questions (
    id integer primary key, test_id integer not null references tests(id) on delete cascade,
    position integer not null, prompt text not null, answer text not null default '');
create table if not exists test_students (
    test_id integer not null references tests(id) on delete cascade,
    student_id integer not null references students(id) on delete cascade, primary key (test_id, student_id));
create index if not exists assessments_by_student on assessments(student_id, taken_at);
"""


CODE_LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0, O, 1, I or L: easy to read off a board


def new_join_code(conn):
    """A fresh six-character code that no class has."""
    while True:
        code = "".join(secrets.choice(CODE_LETTERS) for _ in range(6))
        if not conn.execute("select 1 from classes where join_code = ?", (code,)).fetchone():
            return code


def init():
    """Create the tables, and bring a database made by an earlier version up to date."""
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with connect() as conn:
        conn.executescript(SCHEMA)
        if "join_code" not in {row["name"] for row in conn.execute("pragma table_info(classes)")}:
            conn.execute("alter table classes add column join_code text")
        if "answer" not in {row["name"] for row in conn.execute("pragma table_info(test_questions)")}:
            conn.execute("alter table test_questions add column answer text not null default ''")
        for row in conn.execute("select id from classes where join_code is null").fetchall():
            conn.execute("update classes set join_code = ? where id = ?", (new_join_code(conn), row["id"]))
        conn.execute("create unique index if not exists classes_join_code on classes(join_code)")


@contextmanager
def connect():
    """One connection per request; commits when the block ends cleanly."""
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    db.execute("pragma foreign_keys = on")
    try:
        with db:
            yield db
    finally:
        db.close()
