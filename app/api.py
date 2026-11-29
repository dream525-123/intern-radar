"""FastAPI 应用:页面 + JSON API。

查询都走同一个 SQLite 文件,连接按请求开关(SQLite 单写多读,量级足够)。
"""
import sqlite3
from pathlib import Path

from fastapi import FastAPI, Query, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import config
from .pipeline import DIRECTION_KEYWORDS

PROJECT_ROOT = Path(__file__).resolve().parent.parent
templates = Jinja2Templates(directory=str(PROJECT_ROOT / "web/templates"))

app = FastAPI(title="实习雷达", docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=str(PROJECT_ROOT / "web/static")),
          name="static")

TAGS = list(DIRECTION_KEYWORDS.keys())
PER_PAGE = 30


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _build_filters(params: list[tuple[str, str, str]]) -> tuple[str, list]:
    """把 [(列名, 运算, 值), ...] 拼成 WHERE 子句。"""
    clauses, args = [], []
    for col, op, value in params:
        if not value:
            continue
        if op == "like_pair":
            clauses.append(f"({col} LIKE ? OR company LIKE ?)")
            args += [f"%{value}%", f"%{value}%"]
        elif op == "like":
            clauses.append(f"{col} LIKE ?")
            args.append(f"%{value}%")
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
    where, args = _build_filters([
        ("title", "like_pair", q),
        ("source", "eq", source),
    ])
    rows, total = _paginate(where, args, "posts", "last_seen_at DESC, id DESC",
                            page, per_page)
    return {"total": total, "page": page,
            "items": [dict(r) for r in rows]}


@app.get("/api/v1/stats")
def api_stats():
    conn = get_conn()
    try:
        today = conn.execute(
            "SELECT COUNT(*) FROM jobs WHERE first_seen_at >= date('now','localtime')"
        ).fetchone()[0]
        posts_today = conn.execute(
            "SELECT COUNT(*) FROM posts WHERE first_seen_at >= date('now','localtime')"
        ).fetchone()[0]
        return {
            "jobs_total": conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0],
            "posts_total": conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0],
            "jobs_today": today,
            "posts_today": posts_today,
        }
    finally:
        conn.close()
