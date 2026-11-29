"""SQLite 数据层:建表与 upsert。

去重策略:唯一键 (source, src_id)。
- 首次见到:插入,记 first_seen_at / last_seen_at
- 再次见到:可变字段"只覆盖非空值"(COALESCE(NULLIF)),防止某次
  抓取异常(如字体解码失败)用空值/乱码污染已有好数据;时间戳统一 UTC
下线岗位由 archive_stale 按新鲜度窗口移入归档表,主表只留活跃数据。
"""
import logging
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import DB_PATH
from .models import Job, Post

log = logging.getLogger("intern-radar")


def tokenize(text: str) -> str:
    """jieba 搜索模式分词,空格分隔供 FTS5 unicode61 匹配。

    jieba 缺失时退化为原文(ASCII 词仍可检索,中文退化为整段匹配)。
    """
    try:
        import jieba
        return " ".join(tok for tok in jieba.cut_for_search(text or "") if tok.strip())
    except ImportError:
        return text or ""


def fts_index_post(conn: sqlite3.Connection, rowid: int, title: str, content: str) -> None:
    """把一条面经写入/更新到全文索引。FTS 不可用或表缺失时静默跳过。"""
    if not fts_available():
        return
    try:
        conn.execute("DELETE FROM posts_fts WHERE rowid=?", (rowid,))
        conn.execute(
            "INSERT INTO posts_fts(rowid, title_c, content_c) VALUES (?, ?, ?)",
            (rowid, tokenize(title), tokenize(content or "")))
    except sqlite3.OperationalError as exc:
        log.warning("FTS 索引写入跳过:%s", exc)


def update_job_jd(conn: sqlite3.Connection, source: str,
                  src_id: str, jd: str, score: int) -> bool:
    """岗位 JD 补抓后回写并记录技能得分。score=-1 表示抓取失败(已尝试)。"""
    cur = conn.execute(
        "UPDATE jobs SET jd=?, jd_score=? WHERE source=? AND src_id=?",
        (jd, score, source, src_id))
    conn.commit()
    return cur.rowcount == 1


def update_post_content(conn: sqlite3.Connection, source: str,
                        src_id: str, content: str) -> bool:
    """详情页正文补抓后回写,标记状态并同步刷新全文索引。

    detail_status='ok' 确保这条面经不会被下一轮再次补抓,
    即使详情正文本身短于预览阈值(评审四 #2)。
    """
    cur = conn.execute(
        """UPDATE posts
           SET content=?, detail_status='ok', detail_fetched_at=?
           WHERE source=? AND src_id=?""",
        (content, now(), source, src_id))
    if cur.rowcount != 1:
        return False
    row = conn.execute("SELECT id, title FROM posts WHERE source=? AND src_id=?",
                       (source, src_id)).fetchone()
    fts_index_post(conn, row["id"], row["title"], content)
    conn.commit()
    return True


def mark_detail_empty(conn: sqlite3.Connection, source: str, src_id: str) -> None:
    """详情页没有可用正文(帖子已删/页面异常)也记录状态,避免每轮重试。"""
    conn.execute(
        """UPDATE posts SET detail_status='empty', detail_fetched_at=?
           WHERE source=? AND src_id=?""",
        (now(), source, src_id))
    conn.commit()

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    source       TEXT NOT NULL,
    src_id       TEXT NOT NULL,
    title        TEXT NOT NULL,
    company      TEXT DEFAULT '',
    city         TEXT DEFAULT '',
    salary       TEXT DEFAULT '',
    salary_min   INTEGER,
    salary_max   INTEGER,
    salary_period TEXT DEFAULT '',
    days_per_week TEXT DEFAULT '',
    duration     TEXT DEFAULT '',
    tags         TEXT DEFAULT '',
    dedup_key    TEXT DEFAULT '',   -- 跨源合并 key(公司+标题+城市规范化),空串不合并
    jd           TEXT DEFAULT '',   -- 岗位详情 JD 全文(补抓),'' 表示未抓
    jd_score     INTEGER,           -- 技能匹配得分(命中关键词数);-1 表示已尝试但失败
    url          TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    notified_wechat TEXT DEFAULT '',  -- 渠道独立打标(评审六 #3):发送成功才标,渠道间互不影响
    notified_email  TEXT DEFAULT '',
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
    content      TEXT DEFAULT '',
    detail_status TEXT DEFAULT '',   -- ''未尝试 / ok 已补抓 / empty 详情无正文
    detail_fetched_at TEXT DEFAULT '', -- 补抓时间,防止每轮重复抓(评审四 #2)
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
    items_count  INTEGER DEFAULT 0,  -- 本次抓到的总条数(环比告警用;new_* 是增量,稳态时恒为 0)
    message      TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS jobs_archive (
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
    archived_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS posts_archive (
    id INTEGER PRIMARY KEY,
    source       TEXT NOT NULL,
    src_id       TEXT NOT NULL,
    title        TEXT NOT NULL,
    author       TEXT DEFAULT '',
    category     TEXT DEFAULT '',
    company      TEXT DEFAULT '',
    excerpt      TEXT DEFAULT '',
    content      TEXT DEFAULT '',
    publish_time TEXT DEFAULT '',
    url          TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    archived_at  TEXT NOT NULL
);
"""

# FTS DDL 单独拆出(评审三小项):contentless_delete=1 需要 SQLite >= 3.43,
# 老版本上跳过建表,主流程(抓取/展示)不受影响,检索回退 LIKE
FTS_DDL = """
CREATE VIRTUAL TABLE IF NOT EXISTS posts_fts USING fts5(
    title_c, content_c, content='', contentless_delete=1
);
"""


def connect(db_path: Path = DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    if fts_available():
        conn.execute(FTS_DDL)
    _ensure_columns(conn)
    _migrate_naive_timestamps(conn)
    return conn


def fts_available() -> bool:
    """contentless_delete=1 需要 SQLite >= 3.43(评审三小项):
    老版本上跳过全文索引功能,主流程不受影响。"""
    return sqlite3.sqlite_version_info >= (3, 43, 0)


def _ensure_columns(conn: sqlite3.Connection) -> None:
    """老库补列(ALTER 幂等):新代码的列在旧库(CI 缓存/本地旧文件)上要先建。"""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(jobs)")}
    if "salary_min" not in cols:
        conn.execute("ALTER TABLE jobs ADD COLUMN salary_min INTEGER")
        conn.execute("ALTER TABLE jobs ADD COLUMN salary_max INTEGER")
        conn.execute("ALTER TABLE jobs ADD COLUMN salary_period TEXT DEFAULT ''")
        conn.commit()
    pcols = {row[1] for row in conn.execute("PRAGMA table_info(posts)")}
    if "content" not in pcols:
        conn.execute("ALTER TABLE posts ADD COLUMN content TEXT DEFAULT ''")
        conn.commit()
    if "detail_status" not in pcols:
        conn.execute("ALTER TABLE posts ADD COLUMN detail_status TEXT DEFAULT ''")
        conn.execute("ALTER TABLE posts ADD COLUMN detail_fetched_at TEXT DEFAULT ''")
        conn.commit()
    acols = {row[1] for row in conn.execute("PRAGMA table_info(posts_archive)")}
    if "content" not in acols:
        conn.execute("ALTER TABLE posts_archive ADD COLUMN content TEXT DEFAULT ''")
        conn.commit()
    rcols = {row[1] for row in conn.execute("PRAGMA table_info(run_log)")}
    if "items_count" not in rcols:
        conn.execute("ALTER TABLE run_log ADD COLUMN items_count INTEGER DEFAULT 0")
        conn.commit()
    jcols = {row[1] for row in conn.execute("PRAGMA table_info(jobs)")}
    if "notified_wechat" not in jcols:
        # notified_at(旧的单渠道打标列)保留在旧库里不再使用
        conn.execute("ALTER TABLE jobs ADD COLUMN notified_wechat TEXT DEFAULT ''")
        conn.execute("ALTER TABLE jobs ADD COLUMN notified_email TEXT DEFAULT ''")
        conn.commit()
    if "dedup_key" not in jcols:
        conn.execute("ALTER TABLE jobs ADD COLUMN dedup_key TEXT DEFAULT ''")
        conn.commit()
    if "jd" not in jcols:
        conn.execute("ALTER TABLE jobs ADD COLUMN jd TEXT DEFAULT ''")
        conn.execute("ALTER TABLE jobs ADD COLUMN jd_score INTEGER")
        conn.commit()
    if "notified_at" in jcols:
        # 一次性回填(评审七 #2):旧库通过 notified_at 打过标的岗位,
        # 新渠道列若仍是空会被当成"未推送"再推一遍。幂等:回填后
        # 两列与 notified_at 相同,重复执行无副作用。
        cur = conn.execute(
            """UPDATE jobs
               SET notified_wechat = notified_at, notified_email = notified_at
               WHERE notified_at != ''
                 AND notified_wechat = '' AND notified_email = ''""")
        if cur.rowcount and cur.rowcount > 0:
            conn.commit()


def _migrate_naive_timestamps(conn: sqlite3.Connection) -> None:
    """一次性迁移(评审二 #4):时间戳统一 UTC 之前入库的行没有时区后缀。

    这些行只可能来自 CI 缓存里的旧库——Actions 的本地时区就是 UTC,
    所以朴素串按 UTC 补 '+00:00' 是精确的;若个别行产自 Windows 本地
    (北京时间),误差 ≤8 小时,只影响归档时点,可接受。
    幂等:补过时区的行不会再命中条件。
    """
    migrated = 0
    for table, cols in (("jobs", ("first_seen_at", "last_seen_at")),
                        ("posts", ("first_seen_at", "last_seen_at")),
                        ("jobs_archive", ("first_seen_at", "last_seen_at")),
                        ("posts_archive", ("first_seen_at", "last_seen_at")),
                        ("run_log", ("started_at", "finished_at"))):
        for col in cols:
            cur = conn.execute(
                f"UPDATE {table} SET {col} = {col} || '+00:00' "
                f"WHERE {col} LIKE '____-__-__T__:__:__' "
                f"AND instr({col}, '+') = 0 AND {col} != ''")
            migrated += cur.rowcount if cur.rowcount > 0 else 0
    if migrated:
        conn.commit()
        print(f"[migrate] 已为 {migrated} 个无时区时间戳补上 +00:00")


def now() -> str:
    """统一 UTC 时间戳:Windows(+8) 与 CI(UTC) 产出一致,可直接字符串比较。"""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def upsert_job(conn: sqlite3.Connection, job: Job) -> bool:
    """入库一条岗位。返回 True 表示新插入,False 表示命中已有记录(仅刷新)。

    更新时用 COALESCE(NULLIF(?, ''), 列) 语义:本次抓取解析出的空值
    不会覆盖库里已有的非空值(评审 #3)。
    """
    ts = now()
    cur = conn.execute(
        """INSERT OR IGNORE INTO jobs
           (source, src_id, title, company, city, salary, salary_min,
            salary_max, salary_period, days_per_week, duration, tags,
            dedup_key, url, first_seen_at, last_seen_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (job.source, job.src_id, job.title, job.company, job.city, job.salary,
         job.salary_min, job.salary_max, job.salary_period,
         job.days_per_week, job.duration, ",".join(job.tags),
         job.dedup_key, job.url, ts, ts),
    )
    if cur.rowcount == 1:
        return True
    conn.execute(
        """UPDATE jobs
           SET title=?,
               company=COALESCE(NULLIF(?, ''), company),
               city=COALESCE(NULLIF(?, ''), city),
               salary=COALESCE(NULLIF(?, ''), salary),
               salary_min=COALESCE(?, salary_min),
               salary_max=COALESCE(?, salary_max),
               salary_period=COALESCE(NULLIF(?, ''), salary_period),
               days_per_week=COALESCE(NULLIF(?, ''), days_per_week),
               duration=COALESCE(NULLIF(?, ''), duration),
               tags=COALESCE(NULLIF(?, ''), tags),
               dedup_key=COALESCE(NULLIF(?, ''), dedup_key),
               last_seen_at=?
           WHERE source=? AND src_id=?""",
        (job.title, job.company, job.city, job.salary,
         job.salary_min, job.salary_max, job.salary_period,
         job.days_per_week, job.duration, ",".join(job.tags),
         job.dedup_key, ts, job.source, job.src_id),
    )
    return False


def upsert_post(conn: sqlite3.Connection, post: Post) -> bool:
    ts = now()
    cur = conn.execute(
        """INSERT OR IGNORE INTO posts
           (source, src_id, title, author, category, company, excerpt,
            content, publish_time, url, first_seen_at, last_seen_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (post.source, post.src_id, post.title, post.author, post.category,
         post.company, post.excerpt, post.content, post.publish_time,
         post.url, ts, ts),
    )
    if cur.rowcount == 1:
        fts_index_post(conn, cur.lastrowid, post.title, post.content)
        return True
    conn.execute(
        """UPDATE posts
           SET title=?,
               author=COALESCE(NULLIF(?, ''), author),
               category=COALESCE(NULLIF(?, ''), category),
               company=COALESCE(NULLIF(?, ''), company),
               excerpt=COALESCE(NULLIF(?, ''), excerpt),
               content=CASE
                   WHEN length(COALESCE(?, '')) >= length(COALESCE(content, ''))
                   THEN COALESCE(?, '')
                   ELSE content END,
               publish_time=COALESCE(NULLIF(?, ''), publish_time),
               last_seen_at=?
           WHERE source=? AND src_id=?""",
        (post.title, post.author, post.category, post.company, post.excerpt,
         post.content, post.content, post.publish_time, ts,
         post.source, post.src_id),
    )
    row = conn.execute(
        "SELECT id, title, content FROM posts WHERE source=? AND src_id=?",
        (post.source, post.src_id)).fetchone()
    if row is not None:
        fts_index_post(conn, row["id"], row["title"], row["content"])
    return False


def archive_stale(conn: sqlite3.Connection, days: int,
                  sources: list[str] | None = None) -> int:
    """把超过新鲜度窗口(连续 days 天没再见面)的记录移入归档表。

    sources 限定归档范围(老师评审二 #3):单源抓取(如 crawl shixiseng)
    不应把本次没抓的其他源的数据也归档掉。None 表示全部源。
    源站撤下的岗位/面经由此从展示层消失,但历史保留在 *_archive 供日后分析。
    返回归档的总条数。
    """
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
    ts = now()
    src_clause = ""
    extra: list = []
    if sources:
        marks = ",".join("?" * len(sources))
        src_clause = f" AND source IN ({marks})"
        extra = list(sources)
    cols_j = ("source, src_id, title, company, city, salary, days_per_week,"
              " duration, tags, url, first_seen_at, last_seen_at")
    cols_p = ("source, src_id, title, author, category, company, excerpt,"
              " content, publish_time, url, first_seen_at, last_seen_at")
    conn.execute(
        f"INSERT INTO jobs_archive ({cols_j}, archived_at) "
        f"SELECT {cols_j}, ? FROM jobs WHERE last_seen_at < ?{src_clause}",
        [ts, cutoff, *extra])
    n_jobs = conn.execute("SELECT changes()").fetchone()[0]
    conn.execute(f"DELETE FROM jobs WHERE last_seen_at < ?{src_clause}",
                 [cutoff, *extra])
    # 先记下将被归档的面经 id,删除后同步清掉 FTS 索引,
    # 否则孤儿索引无限增长,还能 MATCH 出已归档的旧词(评审三 #2)
    stale_post_ids = [r["id"] for r in conn.execute(
        f"SELECT id FROM posts WHERE last_seen_at < ?{src_clause}",
        [cutoff, *extra])]
    conn.execute(
        f"INSERT INTO posts_archive ({cols_p}, archived_at) "
        f"SELECT {cols_p}, ? FROM posts WHERE last_seen_at < ?{src_clause}",
        [ts, cutoff, *extra])
    n_posts = conn.execute("SELECT changes()").fetchone()[0]
    conn.execute(f"DELETE FROM posts WHERE last_seen_at < ?{src_clause}",
                 [cutoff, *extra])
    if stale_post_ids and fts_available():
        # FTS 未启用(<3.43)时表不存在,清理跳过(评审四 #1)
        conn.executemany("DELETE FROM posts_fts WHERE rowid=?",
                         [(i,) for i in stale_post_ids])
    conn.commit()
    return n_jobs + n_posts


def log_run(conn: sqlite3.Connection, source: str, status: str,
            started_at: str, new_jobs: int = 0, new_posts: int = 0,
            items_count: int = 0, message: str = "") -> None:
    conn.execute(
        """INSERT INTO run_log (source, started_at, finished_at, status,
                                new_jobs, new_posts, items_count, message)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (source, started_at, now(), status, new_jobs, new_posts,
         items_count, message),
    )
    # 日志必须立刻落盘:曾因依赖后续 save_* 的 commit,最后一条被回滚
    conn.commit()
