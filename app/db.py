"""SQLite 数据层:建表与 upsert。

去重策略:唯一键 (source, src_id)。
- 首次见到:插入,记 first_seen_at / last_seen_at
- 再次见到:更新可变字段并刷新 last_seen_at(岗位下线与否交给展示层按 last_seen 过滤)
"""
import sqlite3
from datetime import datetime
from pathlib import Path

from .config import DB_PATH
from .models import Job, Post

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    source       TEXT NOT NULL,
    src_id       TEXT NOT NULL,
    title        TEXT NOT NULL,
    company      TEXT DEFAULT '',
    city         TEXT DEFAULT '',
    salary       TEXT DEFAULT '',
    days_per_week TEXT DEFAULT '',
    duration     TEXT DEFAULT '',
    tags         TEXT DEFAULT '',
    url          TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    UNIQUE(source, src_id)
);
CREATE INDEX IF NOT EXISTS idx_jobs_city ON jobs(city);
CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY,
    source       TEXT NOT NULL,
    src_id       TEXT NOT NULL,
    title        TEXT NOT NULL,
    author       TEXT DEFAULT '',
    category     TEXT DEFAULT '',
    company      TEXT DEFAULT '',
    excerpt      TEXT DEFAULT '',
    publish_time TEXT DEFAULT '',
    url          TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    UNIQUE(source, src_id)
);
CREATE TABLE IF NOT EXISTS run_log (
    id INTEGER PRIMARY KEY,
    source       TEXT,
    started_at   TEXT,
    finished_at  TEXT,
    status       TEXT,          -- ok / error
    new_jobs     INTEGER DEFAULT 0,
    new_posts    INTEGER DEFAULT 0,
    message      TEXT DEFAULT ''
);
"""


def connect(db_path: Path = DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def upsert_job(conn: sqlite3.Connection, job: Job) -> bool:
    """入库一条岗位。返回 True 表示新插入,False 表示命中已有记录(仅刷新)。"""
    ts = now()
    cur = conn.execute(
        """INSERT OR IGNORE INTO jobs
           (source, src_id, title, company, city, salary, days_per_week,
            duration, tags, url, first_seen_at, last_seen_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (job.source, job.src_id, job.title, job.company, job.city, job.salary,
         job.days_per_week, job.duration, ",".join(job.tags), job.url, ts, ts),
    )
    if cur.rowcount == 1:
        return True
    conn.execute(
        """UPDATE jobs
           SET title=?, company=?, city=?, salary=?, days_per_week=?,
               duration=?, tags=?, last_seen_at=?
           WHERE source=? AND src_id=?""",
        (job.title, job.company, job.city, job.salary, job.days_per_week,
         job.duration, ",".join(job.tags), ts, job.source, job.src_id),
    )
    return False


def upsert_post(conn: sqlite3.Connection, post: Post) -> bool:
    ts = now()
    cur = conn.execute(
        """INSERT OR IGNORE INTO posts
           (source, src_id, title, author, category, company, excerpt,
            publish_time, url, first_seen_at, last_seen_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (post.source, post.src_id, post.title, post.author, post.category,
         post.company, post.excerpt, post.publish_time, post.url, ts, ts),
    )
    if cur.rowcount == 1:
        return True
    conn.execute(
        """UPDATE posts
           SET title=?, author=?, category=?, company=?, excerpt=?,
               publish_time=?, last_seen_at=?
           WHERE source=? AND src_id=?""",
        (post.title, post.author, post.category, post.company, post.excerpt,
         post.publish_time, ts, post.source, post.src_id),
    )
    return False


def log_run(conn: sqlite3.Connection, source: str, status: str,
            started_at: str, new_jobs: int = 0, new_posts: int = 0,
            message: str = "") -> None:
    conn.execute(
        """INSERT INTO run_log (source, started_at, finished_at, status,
                                new_jobs, new_posts, message)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (source, started_at, now(), status, new_jobs, new_posts, message),
    )
