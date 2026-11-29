"""静态快照导出:SQLite -> site/data.json + jobs.csv + feed.xml。

为什么要有它(博客素材):GitHub Pages 只能托管静态文件,FastAPI 跑不了;
把数据导成 JSON、前端渲染交给出站点自己的 JS,"抓取在 Actions、
展示在 Pages"就把常驻 demo 的成本降到零。

数据量控制:岗位/面经各只导最近 N 条,防止 JSON 随时间无限膨胀;
完整数据仍在仓库里的 SQLite 文件中。
"""
import csv
import json
import logging
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

from . import config
from .db import connect, now

log = logging.getLogger("intern-radar")

JOBS_LIMIT = 3000    # 导出最近 3000 条岗位
POSTS_LIMIT = 1500   # 导出最近 1500 条面经
FEED_SIZE = 50       # RSS 只放最近 50 条


def export_snapshot(db_path: Path = config.DB_PATH,
                    out_dir: Path | None = None) -> Path:
    """导出三个站点产物到 out_dir(默认真实 site/ 目录)。

    out_dir 参数是给测试用的隔离口:测试必须传 tmp_path,
    否则会像评审四那样把测试数据写进真实交付物。
    """
    out_path = Path(out_dir) if out_dir else config.PROJECT_ROOT / "site"
    out_path.mkdir(parents=True, exist_ok=True)

    # 必须走 app.db.connect:老库的列迁移(如 dedup_key)在这里发生,
    # 裸 sqlite3.connect 会直接 "no such column"(评审七修复的 bug)
    conn = connect(db_path)
    try:
        jobs = [dict(r) for r in conn.execute(
            "SELECT source, src_id, title, company, city, salary, salary_min,"
            "       salary_max, salary_period, days_per_week, duration, tags,"
            "       dedup_key, jd_score, url, first_seen_at"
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
        "generated_at": now(),  # 与库内时间戳同为 UTC(评审三小项)
        "stats": stats,
        "jobs": jobs,
        "posts": posts,
    }
    out = out_path / "data.json"
    out.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                   encoding="utf-8")
    _write_csv(jobs, out_path)
    _write_feed(posts, out_path)
    log.info("快照:%d 岗位 + %d 面经 -> %s(含 CSV/RSS)", len(jobs), len(posts), out)
    return out


CSV_HEADERS = ["source", "src_id", "title", "company", "city", "salary",
               "salary_min", "salary_max", "salary_period", "days_per_week",
               "duration", "tags", "dedup_key", "url", "first_seen_at"]


def _write_csv(jobs: list[dict], out_path: Path) -> Path:
    """岗位数据导出 CSV(utf-8-sig 带 BOM,Excel 直接打开不乱码)。"""
    path = out_path / "jobs.csv"
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(CSV_HEADERS)
        for j in jobs:
            writer.writerow([j.get(h, "") for h in CSV_HEADERS])
    return path


def _write_feed(posts: list[dict], out_path: Path) -> Path:
    """面经 RSS 2.0(最新 50 条),供阅读器订阅。"""
    path = out_path / "feed.xml"
    items = []
    for p in posts[:FEED_SIZE]:
        # 日期回退链(评审四 #4):发布时间 → 收录时间 → 现在;
        # 回退成"现在"会让阅读器反复把旧帖当新帖,只做最后兜底
        pub_date = None
        for cand in (p.get("publish_time"), p.get("first_seen_at")):
            dt = (cand or "").strip()
            if not dt:
                continue
            try:
                pub_date = format_datetime(datetime.fromisoformat(dt))
                break
            except ValueError:
                continue
        if pub_date is None:
            pub_date = format_datetime(datetime.now(timezone.utc))
        items.append(
            "<item>"
            f"<title>{xml_escape(p['title'])}</title>"
            f"<link>{xml_escape(p['url'])}</link>"
            f"<guid isPermaLink=\"false\">{xml_escape(p['source'] + ':' + p['src_id'])}</guid>"
            f"<description>{xml_escape(p.get('excerpt') or '')}</description>"
            f"<pubDate>{pub_date}</pubDate>"
            "</item>")
    xml = (
        "<?xml version=\"1.0\" encoding=\"UTF-8\"?>"
        "<rss version=\"2.0\"><channel>"
        f"<title>实习雷达 · 面经更新</title>"
        f"<link>{xml_escape(config.SITE_URL)}</link>"
        "<description>牛客网面经(含笔试面试题)每日更新</description>"
        f"{"".join(items)}"
        "</channel></rss>")
    path.write_text(xml, encoding="utf-8")
    return path
