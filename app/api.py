"""FastAPI 应用:页面 + JSON API。

查询都走同一个 SQLite 文件,连接按请求开关(SQLite 单写多读,量级足够)。
"""
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI, Query, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import config
from .pipeline import DIRECTION_KEYWORDS

PROJECT_ROOT = Path(__file__).resolve().parent.parent
templates = Jinja2Templates(directory=str(PROJECT_ROOT / "web/templates"))

app = FastAPI(title="实习雷达")  # /docs 与 /redoc 保持默认开启,作品集可演示
app.mount("/static", StaticFiles(directory=str(PROJECT_ROOT / "web/static")),
          name="static")

TAGS = list(DIRECTION_KEYWORDS.keys())
PER_PAGE = 30


# 应用启动时执行一次建表与列迁移(评审八 #4):
# 请求内只做裸连接,避免并发请求重复跑 DDL
from .db import connect as _db_connect
_db_connect(config.DB_PATH)


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def escape_like(value: str) -> str:
    """转义 LIKE 通配符(评审 #8):用户输入 % / _ / \\ 按字面匹配。"""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _build_filters(params: list[tuple[str, str, str]]) -> tuple[str, list]:
    """把 [(列名, 运算, 值), ...] 拼成 WHERE 子句。LIKE 统一走 ESCAPE。"""
    clauses, args = [], []
    for col, op, value in params:
        if not value:
            continue
        if op == "like_pair":
            clauses.append(
                f"({col} LIKE ? ESCAPE '\\' OR company LIKE ? ESCAPE '\\')")
            args += [f"%{escape_like(value)}%", f"%{escape_like(value)}%"]
        elif op == "like":
            clauses.append(f"{col} LIKE ? ESCAPE '\\'")
            args.append(f"%{escape_like(value)}%")
        else:  # eq
            clauses.append(f"{col} = ?")
            args.append(value)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    return where, args


def _paginate(where: str, args: list, table: str, order: str, page: int,
              per_page: int = PER_PAGE) -> tuple[list, int]:
    conn = get_conn()
    try:
        total = conn.execute(f"SELECT COUNT(*) FROM {table}{where}", args).fetchone()[0]
        rows = conn.execute(
            f"SELECT * FROM {table}{where} ORDER BY {order} LIMIT ? OFFSET ?",
            args + [per_page, (page - 1) * per_page],
        ).fetchall()
        return rows, total
    finally:
        conn.close()


@app.get("/", response_class=HTMLResponse)
def jobs_page(request: Request, q: str = "", city: str = "", tag: str = "",
              source: str = "", page: int = Query(1, ge=1)):
    where, args = _build_filters([
        ("title", "like_pair", q),
        ("city", "like", city),
        ("tags", "like", tag),          # tags 存的是逗号串,like 足够
        ("source", "eq", source),
    ])
    rows, total = _paginate(where, args, "jobs", "last_seen_at DESC, id DESC", page)
    conn = get_conn()
    try:
        cities = [r["city"] for r in
                  conn.execute("SELECT DISTINCT city FROM jobs WHERE city != '' "
                               "ORDER BY city LIMIT 50")]
    finally:
        conn.close()
    return templates.TemplateResponse(request, "jobs.html", {
        "rows": rows, "total": total, "page": page,
        "pages": max(1, -(-total // PER_PAGE)),
        "cities": cities, "tags": TAGS,
        "q": q, "city": city, "tag": tag, "source": source,
    })


@app.get("/posts", response_class=HTMLResponse)
def posts_page(request: Request, q: str = "", source: str = "",
               page: int = Query(1, ge=1)):
    where, args = _build_filters([
        ("title", "like_pair", q),
        ("source", "eq", source),
    ])
    rows, total = _paginate(where, args, "posts", "last_seen_at DESC, id DESC", page)
    return templates.TemplateResponse(request, "posts.html", {
        "rows": rows, "total": total, "page": page,
        "pages": max(1, -(-total // PER_PAGE)),
        "q": q, "source": source,
    })


@app.get("/api/v1/jobs")
def api_jobs(q: str = "", city: str = "", tag: str = "", source: str = "",
             page: int = Query(1, ge=1), per_page: int = Query(30, ge=1, le=100)):
    where, args = _build_filters([
        ("title", "like_pair", q),
        ("city", "like", city),
        ("tags", "like", tag),
        ("source", "eq", source),
    ])
    rows, total = _paginate(where, args, "jobs", "last_seen_at DESC, id DESC",
                            page, per_page)
    return {"total": total, "page": page,
            "items": [dict(r) for r in rows]}


@app.get("/api/v1/posts")
def api_posts(q: str = "", source: str = "",
              page: int = Query(1, ge=1), per_page: int = Query(30, ge=1, le=100)):
    # 有关键词时优先走 FTS5 全文检索(标题+正文,分词匹配);失败回退 LIKE
    if q:
        match = _fts_match(q)
        if match:
            try:
                return _fts_posts_query(match, source, page, per_page)
            except sqlite3.OperationalError:
                pass  # FTS 表异常时退回 LIKE
    where, args = _build_filters([
        ("title", "like_pair", q),
        ("source", "eq", source),
    ])
    rows, total = _paginate(where, args, "posts", "last_seen_at DESC, id DESC",
                            page, per_page)
    return {"total": total, "page": page,
            "items": [dict(r) for r in rows]}


def _fts_match(query: str) -> str:
    """把用户输入清洗成分词后的 FTS MATCH 串。"""
    from .db import tokenize
    cleaned = re.sub(r"[^\w\u4e00-\u9fff]+", " ", query).strip()
    return tokenize(cleaned) if cleaned else ""


def _fts_posts_query(match: str, source: str, page: int, per_page: int):
    where, args = "", []
    if source:
        where = " WHERE p.source = ?"
        args.append(source)
    conn = get_conn()
    try:
        total = conn.execute(
            "SELECT COUNT(*) FROM posts_fts f JOIN posts p ON p.id = f.rowid "
            f"WHERE posts_fts MATCH ?{where}",
            [match, *args]).fetchone()[0]
        rows = conn.execute(
            "SELECT p.* FROM posts_fts f JOIN posts p ON p.id = f.rowid "
            f"WHERE posts_fts MATCH ?{where} "
            "ORDER BY rank LIMIT ? OFFSET ?",
            [match, *args, per_page, (page - 1) * per_page]).fetchall()
        return {"total": total, "page": page, "items": [dict(r) for r in rows]}
    finally:
        conn.close()


@app.get("/api/v1/runs")
def api_runs(limit: int = Query(50, ge=1, le=200)):
    """抓取运行历史(可观测性):新增趋势、失败原因一目了然。"""
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT source, status, started_at, finished_at, new_jobs,"
            "       new_posts, items_count, message"
            " FROM run_log ORDER BY id DESC LIMIT ?",
            (limit,)).fetchall()
        return {"items": [dict(r) for r in rows]}
    finally:
        conn.close()


@app.get("/api/v1/stats")
def api_stats():
    # 时间戳统一 UTC,"今日"改为明确的"近 24 小时",避免时区歧义
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat(timespec="seconds")
    conn = get_conn()
    try:
        return {
            "jobs_total": conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0],
            "posts_total": conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0],
            "jobs_24h": conn.execute(
                "SELECT COUNT(*) FROM jobs WHERE first_seen_at >= ?", (cutoff,)).fetchone()[0],
            "posts_24h": conn.execute(
                "SELECT COUNT(*) FROM posts WHERE first_seen_at >= ?", (cutoff,)).fetchone()[0],
        }
    finally:
        conn.close()
