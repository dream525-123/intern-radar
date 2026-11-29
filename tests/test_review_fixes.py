"""评审修复项的回归测试(2026-11-29 老师评审)。

每个用例对应一个已修复的问题,防止回归:
- #1 抓取失败 → CLI 非零退出
- #3 脏数据覆盖 → 空值不覆盖 + PUA 剔除
- #4 下线岗位 → 新鲜度归档
- #5 标签词边界 → JavaScript 不命中 Java
- 相对时间 → 绝对时间
- #8 LIKE 转义
- 跨字体解码稳定性(实习僧两次下发的字体映射一致)
"""
import sqlite3

import pytest

from app import cli
from app.db import SCHEMA, archive_stale, upsert_job
from app.models import Job, Post
from app.pipeline import clean_text, classify, save_jobs, sanitize_pay_field
from app.crawlers.nowcoder_posts import parse_relative_time
from app.api import escape_like

from pathlib import Path

SAMPLES = Path(__file__).resolve().parent.parent / "data" / "samples"


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    return c


class Args:
    sources = []


# ---------- 评审 #1:退出码 ----------

def _run(fake, names=("nowcoder-jobs",)):
    args = Args()
    args.sources = list(names)
    return cli.cmd_crawl(args, fetchers={n: fake for n in names})


def test_exit_zero_when_all_ok(conn, monkeypatch):
    monkeypatch.setattr(cli, "connect", lambda: conn)
    fake = lambda: [Job(source="nowcoder", src_id="1", title="Java实习生",
                        url="https://x/1")]
    assert _run(fake) == 0


def test_exit_one_when_all_fail(conn, monkeypatch):
    monkeypatch.setattr(cli, "connect", lambda: conn)
    def fake():
        raise RuntimeError("页面抓取失败")
    assert _run(fake) == 1


def test_exit_zero_when_partial_fail(conn, monkeypatch):
    monkeypatch.setattr(cli, "connect", lambda: conn)
    def bad():
        raise RuntimeError("down")
    fetchers = {"nowcoder-jobs": bad,
                "shixiseng": lambda: [Job(source="shixiseng", src_id="2",
                                          title="前端实习生", url="https://x/2")],
                "nowcoder-posts": lambda: []}
    args = Args(); args.sources = list(fetchers)
    assert cli.cmd_crawl(args, fetchers=fetchers) == 0


def test_exit_one_when_zero_items(conn, monkeypatch):
    monkeypatch.setattr(cli, "connect", lambda: conn)
    fetchers = {"nowcoder-jobs": lambda: [],   # 解析成功但 0 条
                "shixiseng": lambda: []}
    args = Args(); args.sources = list(fetchers)
    assert cli.cmd_crawl(args, fetchers=fetchers) == 1


# ---------- 评审 #3:脏数据不覆盖好数据 ----------

def test_upsert_empty_does_not_overwrite(conn):
    good = Job(source="shixiseng", src_id="1", title="实习生", url="https://x/1",
               company="好公司", city="北京", salary="300/天")
    assert save_jobs(conn, [good]) == 1
    dirty = Job(source="shixiseng", src_id="1", title="实习生", url="https://x/1",
                company="", city="", salary="")  # 模拟某次抓取字段全空
    assert save_jobs(conn, [dirty]) == 0
    row = conn.execute("SELECT * FROM jobs").fetchone()
    assert row["company"] == "好公司" and row["city"] == "北京" and row["salary"] == "300/天"


def test_clean_text_strips_pua(conn):
    # PUA 码点剔除后剩下的 "/天" 不含数字,会被有效性校验置空(评审二 #1)
    assert clean_text("\uef30\uf567/天") == "/天"
    assert sanitize_pay_field("/天") == ""
    dirty = Job(source="shixiseng", src_id="9", title="实习生", url="https://x/9",
                salary="\uef30\uf567/天")
    save_jobs(conn, [dirty])
    row = conn.execute("SELECT * FROM jobs WHERE src_id='9'").fetchone()
    assert row["salary"] == ""  # 半截字符串不落库


def test_dirty_pay_never_overwrites_good_data(conn):
    """老师评审二的复现场景:库里 300/天,再写入解码失败的记录,好数据必须保留。"""
    good = Job(source="shixiseng", src_id="1", title="实习生", url="https://x/1",
               salary="300/天", days_per_week="5天/周", duration="3个月")
    save_jobs(conn, [good])
    dirty = Job(source="shixiseng", src_id="1", title="实习生", url="https://x/1",
                salary="\uef30\uf567/天", days_per_week="\uf4f4天/周",
                duration="\uf4f4个月")
    save_jobs(conn, [dirty])
    row = conn.execute("SELECT * FROM jobs WHERE src_id='1'").fetchone()
    assert row["salary"] == "300/天"
    assert row["days_per_week"] == "5天/周"
    assert row["duration"] == "3个月"


def test_literal_entity_salary_rejected():
    from app.pipeline import sanitize_pay_field
    assert sanitize_pay_field("&#xef30&#xf567/天") == ""  # 字面实体残留
    assert sanitize_pay_field("薪资面议") == "薪资面议"
    assert sanitize_pay_field("300-500/天") == "300-500/天"
    assert sanitize_pay_field("天/周") == ""  # 无数字


def test_timestamps_are_utc(conn):
    good = Job(source="t", src_id="1", title="x", url="https://x/1")
    save_jobs(conn, [good])
    row = conn.execute("SELECT first_seen_at FROM jobs").fetchone()
    assert row["first_seen_at"].endswith("+00:00")


# ---------- 评审 #4:新鲜度归档 ----------

def test_archive_stale_moves_rows(conn):
    job = Job(source="t", src_id="1", title="旧岗位", url="https://x/1")
    save_jobs(conn, [job])
    # 把 last_seen 拨回 8 天前,模拟源站已撤下
    conn.execute("UPDATE jobs SET last_seen_at = datetime('now', '-8 days')")
    post = Post(source="t", src_id="2", title="旧面经", url="https://x/2")
    from app.pipeline import save_posts
    save_posts(conn, [post])
    conn.execute("UPDATE posts SET last_seen_at = datetime('now', '-8 days')")
    assert archive_stale(conn, days=7) == 2
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM jobs_archive").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM posts_archive").fetchone()[0] == 1


def test_fresh_rows_survive_archive(conn):
    save_jobs(conn, [Job(source="t", src_id="3", title="新岗位", url="https://x/3")])
    assert archive_stale(conn, days=7) == 0
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1


# ---------- 评审 #5:标签词边界 ----------

def test_javascript_not_backend():
    assert classify("JavaScript前端开发实习生") == ("前端",)


def test_java_still_backend():
    assert "后端" in classify("Java（实习）")
    assert "后端" in classify("Golang 服务端开发实习生")


# ---------- 相对时间 ----------

def test_relative_time_parsing():
    from datetime import datetime, timedelta, timezone
    BJ = timezone(timedelta(hours=8))
    now = datetime(2026, 11, 29, 22, 0, 0, tzinfo=BJ)
    assert parse_relative_time("刚刚", now) == "2026-11-29T22:00:00+08:00"
    assert parse_relative_time("今天 15:31", now) == "2026-11-29T15:31:00+08:00"
    assert parse_relative_time("昨天 17:21", now) == "2026-11-28T17:21:00+08:00"
    assert parse_relative_time("3 天前", now) == "2026-11-26T22:00:00+08:00"
    assert parse_relative_time("12-25", now) == "2025-12-25T12:00:00+08:00"  # 未来日期按去年
    assert parse_relative_time("乱七八糟", now) is None


# ---------- 评审 #8:LIKE 转义 ----------

def test_escape_like():
    assert escape_like("100%") == "100\\%"
    assert escape_like("a_b") == "a\\_b"
    assert escape_like("c\\d") == "c\\\\d"


def test_like_escape_in_query(conn):
    conn.execute(
        "INSERT INTO jobs (source, src_id, title, url, first_seen_at, last_seen_at)"
        " VALUES ('t','1','100%吸睛岗位','https://x/1',datetime('now'),datetime('now'))")
    conn.execute(
        "INSERT INTO jobs (source, src_id, title, url, first_seen_at, last_seen_at)"
        " VALUES ('t','2','普通岗位','https://x/2',datetime('now'),datetime('now'))")
    like = f"%{escape_like('100%')}%"
    rows = conn.execute(
        "SELECT title FROM jobs WHERE title LIKE ? ESCAPE '\\'", (like,)).fetchall()
    assert [r["title"] for r in rows] == ["100%吸睛岗位"]


# ---------- 跨字体解码稳定性 ----------

def test_font_mapping_stable_across_requests():
    from app.crawlers.shixiseng_font import build_decoder
    d1 = build_decoder((SAMPLES / "shixiseng_font1.woff").read_bytes())
    d2 = build_decoder((SAMPLES / "shixiseng_font2.woff").read_bytes())
    sample = "\uef30\uf567\uf567/天"  # 应为 100/天
    assert d1(sample) == d2(sample) == "100/天"
