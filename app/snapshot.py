"""静态快照导出:SQLite -> site/data.json。

为什么要有它(博客素材):GitHub Pages 只能托管静态文件,FastAPI 跑不了;
把数据导成 JSON、前端渲染交给出站点自己的 JS,"抓取在 Actions、
展示在 Pages"就把常驻 demo 的成本降到零。

数据量控制:岗位/面经各只导最近 N 条,防止 JSON 随时间无限膨胀;
完整数据仍在仓库里的 SQLite 文件中。
"""
import json
import logging
import sqlite3
from datetime import datetime
from pathlib import Path

from . import config

log = logging.getLogger("intern-radar")

JOBS_LIMIT = 3000    # 导出最近 3000 条岗位
POSTS_LIMIT = 1500   # 导出最近 1500 条面经


def export_snapshot(db_path: Path = config.DB_PATH) -> Path:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        jobs = [dict(r) for r in conn.execute(
            "SELECT source, src_id, title, company, city, salary, salary_min,"
            "       salary_max, salary_period, days_per_week, duration, tags,"
            "       url, first_seen_at"
            " FROM jobs ORDER BY last_seen_at DESC, id DESC LIMIT ?",
            (JOBS_LIMIT,))]
        posts = [dict(r) for r in conn.execute(
            "SELECT source, src_id, title, company, category, author,"
            "       excerpt, content, publish_time, url, first_seen_at"
            " FROM posts ORDER BY last_seen_at DESC, id DESC LIMIT ?",
            (POSTS_LIMIT,))]
        stats = {
            "jobs_total": conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0],
            "posts_total": conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0],
        }
    finally:
        conn.close()

    payload = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "stats": stats,
        "jobs": jobs,
        "posts": posts,
    }
    out = config.PROJECT_ROOT / "site" / "data.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                   encoding="utf-8")
    log.info("快照:%d 岗位 + %d 面经 -> %s", len(jobs), len(posts), out)
    return out
