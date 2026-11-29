"""第三轮评审修复的回归测试。

- #1 环比告警基准改为 items_count(抓取总数),稳态增量下也能触发
- #2 归档时清理 FTS 孤儿索引
- #3 源失败时不归档该源(cli 行为)
- #4 详情页正文提取 + 回写刷新索引
- 小项:快照时间 UTC、详情解析样本
"""
import json

import pytest

from app import cli
from app.db import archive_stale, connect, update_post_content
from app.models import Job, Post
from app.pipeline import save_jobs, save_posts
from app.crawlers.nowcoder_posts import parse_detail_html
from app.snapshot import export_snapshot

from pathlib import Path

SAMPLES = Path(__file__).resolve().parent.parent / "data" / "samples"


@pytest.fixture
def conn():
    return connect(":memory:")


class Args:
    sources = []


# ---------- 评审三 #1:环比告警基准 ----------

def test_drop_warning_uses_items_count(conn):
    """稳态增量:上次抓 20 条但新增 0,本次 6 条也应触发环比告警。"""
    # 旧行为:run_log 里只有 new_jobs=0(增量),告警永不触发
    cli._warn_if_drop(conn, "nowcoder-jobs", 20, "t1", new_jobs=0)
    conn.execute("UPDATE run_log SET new_jobs=0, items_count=20")
    cli._warn_if_drop(conn, "nowcoder-jobs", 6, "t2", new_jobs=0)
    msgs = [r["message"] for r in conn.execute("SELECT message FROM run_log")]
    assert any("环比骤降" in m for m in msgs), msgs


def test_items_count_recorded(conn):
    cli._warn_if_drop(conn, "shixiseng", 17, "t1", new_jobs=3)
    row = conn.execute("SELECT items_count FROM run_log").fetchone()
    assert row["items_count"] == 17


# ---------- 评审三 #2:归档清理 FTS 孤儿 ----------

def test_archive_cleans_fts_orphans(conn):
    save_posts(conn, [Post(source="nowcoder", src_id="1", title="旧面经",
                           url="https://x/1", content="关于Redis缓存穿透")])
    conn.execute("UPDATE posts SET last_seen_at = datetime('now', '-8 days')")
    assert archive_stale(conn, days=7, sources=["nowcoder"]) == 1
    assert conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM posts_fts").fetchone()[0] == 0  # 孤儿已清


def test_fresh_post_keeps_fts(conn):
    save_posts(conn, [Post(source="nowcoder", src_id="2", title="新面经",
                           url="https://x/2", content="关于Kafka削峰")])
    assert archive_stale(conn, days=7, sources=["nowcoder"]) == 0
    assert conn.execute("SELECT COUNT(*) FROM posts_fts").fetchone()[0] == 1


# ---------- 评审三 #3:失败的源不归档 ----------

def test_failed_source_not_archived(conn, monkeypatch):
    save_posts(conn, [Post(source="nowcoder", src_id="1", title="面经",
                           url="https://x/1")])
    conn.execute("UPDATE posts SET last_seen_at = datetime('now', '-8 days')")
    save_jobs(conn, [Job(source="shixiseng", src_id="2", title="岗位",
                         url="https://x/2")])
    conn.execute("UPDATE jobs SET last_seen_at = datetime('now', '-8 days')")

    def posts_fail():
        raise RuntimeError("渲染失败")
    fetchers = {
        "nowcoder-jobs": lambda: [],
        "shixiseng": lambda: [Job(source="shixiseng", src_id="3", title="新岗",
                                  url="https://x/3")],
        "nowcoder-posts": posts_fail,
    }
    args = Args(); args.sources = ["nowcoder-jobs", "shixiseng", "nowcoder-posts"]
    assert cli.cmd_crawl(args, fetchers=fetchers, conn=conn) == 0
    # posts 源失败:其过期数据本轮不归档
    assert conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 1


# ---------- 评审三 #4:详情页正文 ----------

def test_parse_detail_html():
    html = (SAMPLES / "nowcoder_discuss_detail.html").read_text(encoding="utf-8")
    text = parse_detail_html(html)
    assert len(text) > 800  # 详情页正文远长于列表预览(~130 字)
    assert "自我介绍" in text


def test_update_post_content_reindexes(conn):
    save_posts(conn, [Post(source="nowcoder", src_id="1", title="面经",
                           url="https://x/1", content="预览文字")])
    assert update_post_content(conn, "nowcoder", "1", "补抓到的详情正文提到智能驾驶测试")
    from app.db import tokenize
    hits = conn.execute(
        "SELECT p.src_id FROM posts_fts f JOIN posts p ON p.id=f.rowid "
        "WHERE posts_fts MATCH ?", (tokenize("智能驾驶"),)).fetchall()
    assert [r["src_id"] for r in hits] == ["1"]


def test_enrich_details_updates_content(conn, monkeypatch):
    """评审三 #4 的回归:曾因相对导入写错(.db vs ..db)在 CI 上整体失效。"""
    save_posts(conn, [Post(source="nowcoder", src_id="1", title="面经",
                           url="https://x/1", content="预览文字")])
    monkeypatch.setattr("app.crawlers.nowcoder_posts.fetch_detail_text",
                        lambda fetcher, pid: f"补抓的详情正文 {pid},远超三百字" * 5)
    from app.crawlers.nowcoder_posts import enrich_details
    assert enrich_details(conn, limit=1) == 1
    row = conn.execute("SELECT content FROM posts WHERE src_id='1'").fetchone()
    assert "补抓的详情正文" in row["content"]


# ---------- 评审四 #2:详情补抓不重复 ----------

def test_short_detail_never_refetched(conn, monkeypatch):
    """详情正文本身就短于阈值时,按状态标记完成,不再每轮重复请求。"""
    save_posts(conn, [Post(source="nowcoder", src_id="1", title="面经",
                           url="https://x/1", content="预览文字")])
    calls = []
    monkeypatch.setattr("app.crawlers.nowcoder_posts.fetch_detail_text",
                        lambda fetcher, pid: calls.append(pid) or "很短的正文")
    from app.crawlers.nowcoder_posts import enrich_details
    assert enrich_details(conn, limit=5) == 1
    assert enrich_details(conn, limit=5) == 0  # 第二轮零请求
    assert calls == ["1"]
    row = conn.execute("SELECT detail_status FROM posts").fetchone()
    assert row["detail_status"] == "ok"


def test_failed_detail_marked_empty(conn, monkeypatch):
    save_posts(conn, [Post(source="nowcoder", src_id="1", title="面经",
                           url="https://x/1", content="预览文字")])
    monkeypatch.setattr("app.crawlers.nowcoder_posts.fetch_detail_text",
                        lambda fetcher, pid: None)
    from app.crawlers.nowcoder_posts import enrich_details
    assert enrich_details(conn, limit=5) == 0
    row = conn.execute("SELECT detail_status, detail_fetched_at FROM posts").fetchone()
    assert row["detail_status"] == "empty" and row["detail_fetched_at"]


def test_crawl_after_enrich_keeps_full_content(conn):
    """部署后发现的 bug 回归:列表预览(~130 字)曾在每轮抓取时
    通过 upsert 覆盖已补抓的详情全文——COALESCE 只防空值不防更短的值。
    detail_status 让 enrich 不再重抓后,这个覆盖就变成了永久丢失。"""
    save_posts(conn, [Post(source="nowcoder", src_id="1", title="面经",
                           url="https://x/1", content="预览文字")])
    assert update_post_content(conn, "nowcoder", "1", "补抓的详情全文" * 100)
    # 下一轮列表抓取,同一帖子的预览文本再次入库
    save_posts(conn, [Post(source="nowcoder", src_id="1", title="面经",
                           url="https://x/1", content="预览文字")])
    row = conn.execute("SELECT content FROM posts WHERE src_id='1'").fetchone()
    assert len(row["content"]) > 500  # 全文保留,未被预览覆盖


def test_notify_channels_independent(conn, monkeypatch):
    """评审六 #3:微信成功、邮件失败,邮件用户下一轮仍能收到同一批。"""
    from app import notify
    save_jobs(conn, [Job(source="t", src_id="1", title="上海 Java实习生",
                         url="https://x/1", city="上海")])
    monkeypatch.setenv("NOTIFY_KEYWORDS", "java")
    monkeypatch.setenv("NOTIFY_WECHAT_WEBHOOK", "https://example.com/hook")
    monkeypatch.setenv("NOTIFY_SMTP_HOST", "smtp.x.com")
    monkeypatch.setattr("app.notify._post_wechat", lambda w, c: True)
    email_calls = []
    monkeypatch.setattr("app.notify._send_email",
                        lambda c: email_calls.append(c) or False)
    assert notify.notify_new_matches(conn) == 1  # 仅微信成功
    cols = conn.execute("SELECT notified_wechat, notified_email FROM jobs").fetchone()
    assert cols["notified_wechat"] and not cols["notified_email"]
    monkeypatch.setattr("app.notify._send_email",
                        lambda c: email_calls.append(c) or True)
    assert notify.notify_new_matches(conn) == 1  # 下轮邮件补收同一批
    assert len(email_calls) == 2  # 首轮失败尝试 + 轮次二成功,共两次尝试


def test_warning_sends_webhook(conn, monkeypatch):
    """告警外送:配置了 webhook 时产出骤降要主动提醒。"""
    from app import notify
    save_jobs(conn, [Job(source="shixiseng", src_id="1", title="x", url="https://x/1")])
    monkeypatch.setenv("NOTIFY_WECHAT_WEBHOOK", "https://example.com/hook")
    sent = []
    monkeypatch.setattr("app.notify._post_wechat",
                        lambda w, c: sent.append(c) or True)
    cli._warn_if_drop(conn, "shixiseng", 2, "t1", new_jobs=0)  # 低于阈值 5
    assert any("低于阈值" in c for c in sent)


def test_warning_silent_without_webhook(conn, monkeypatch):
    monkeypatch.delenv("NOTIFY_WECHAT_WEBHOOK", raising=False)
    save_jobs(conn, [Job(source="shixiseng", src_id="1", title="x", url="https://x/1")])
    cli._warn_if_drop(conn, "shixiseng", 2, "t1", new_jobs=0)  # 不抛错即通过


# ---------- 评审四:订阅推送 ----------

def test_notify_matches_and_webhook(conn, monkeypatch):
    from app import notify
    save_jobs(conn, [Job(source="t", src_id="1", title="Java实习生",
                         url="https://x/1", city="上海", salary="300/天"),
                     Job(source="t", src_id="2", title="行政前台",
                         url="https://x/2")])
    monkeypatch.setenv("NOTIFY_KEYWORDS", "java")
    monkeypatch.setenv("NOTIFY_WECHAT_WEBHOOK", "https://example.com/hook")
    sent = []
    monkeypatch.setattr(notify, "_post_wechat",
                        lambda webhook, content: sent.append(content) or True)
    assert notify.notify_new_matches(conn) == 1
    assert "Java实习生" in sent[0] and "行政前台" not in sent[0]


def test_notify_dormant_without_keywords(conn, monkeypatch):
    from app import notify
    monkeypatch.delenv("NOTIFY_KEYWORDS", raising=False)
    assert notify.notify_new_matches(conn) == 0  # 未配置关键词,完全休眠


# ---------- 评审五 #2/#3:去重推送与城市关键词 ----------

def test_notify_marks_and_no_double_push(conn, monkeypatch):
    """一天两轮抓取,同一岗位只推一次(评审五 #2)。"""
    from app import notify
    save_jobs(conn, [Job(source="t", src_id="1", title="上海 Java实习生",
                         url="https://x/1", city="上海")])
    monkeypatch.setenv("NOTIFY_KEYWORDS", "java")
    monkeypatch.setenv("NOTIFY_WECHAT_WEBHOOK", "https://example.com/hook")
    sent = []
    monkeypatch.setattr("app.notify._post_wechat",
                        lambda webhook, content: sent.append(content) or True)
    assert notify.notify_new_matches(conn) == 1
    assert notify.notify_new_matches(conn) == 0  # 已打标,不重复推
    assert len(sent) == 1
    row = conn.execute("SELECT notified_wechat FROM jobs").fetchone()
    assert row["notified_wechat"]


def test_notify_city_and_tag_keywords(conn, monkeypatch):
    """城市/方向关键词要能命中(评审五 #3)。"""
    from app import notify
    save_jobs(conn, [
        Job(source="t", src_id="1", title="mysteriously named role", url="https://x/1",
            city="上海", tags=("后端",)),
        Job(source="t", src_id="2", title="前端实习生", url="https://x/2", city="北京"),
    ])
    monkeypatch.setenv("NOTIFY_KEYWORDS", "上海,前端")
    monkeypatch.setenv("NOTIFY_WECHAT_WEBHOOK", "https://example.com/hook")
    sent = []
    monkeypatch.setattr("app.notify._post_wechat",
                        lambda webhook, content: sent.append(content) or True)
    assert notify.notify_new_matches(conn) == 1
    assert "mysteriously" in sent[0]  # 城市命中
    assert "前端实习生" in sent[0]    # 标签命中


# ---------- 评审五 #5:SMTP 端口自适应 ----------

def test_smtp_port_selects_tls_mode(monkeypatch):
    from app import notify
    used = {}

    class FakeSSL:
        def __init__(self, host, port, timeout): used["ssl"] = True
        def __enter__(self): return self
        def __exit__(self, *a): pass

    class FakePlain:
        def __init__(self, host, port, timeout): used["plain"] = True
        def starttls(self): used["starttls"] = True
        def __enter__(self): return self
        def __exit__(self, *a): pass

    monkeypatch.setattr(notify.smtplib, "SMTP_SSL", FakeSSL)
    monkeypatch.setattr(notify.smtplib, "SMTP", FakePlain)
    with notify._smtp_connect("smtp.x.com", 465):
        pass
    assert used.get("ssl") and not used.get("starttls")
    with notify._smtp_connect("smtp.x.com", 587):
        pass
    assert used.get("starttls")

def test_snapshot_generated_at_utc(tmp_path):
    """评审四紧急项的回归:导出必须落在 out_dir,
    曾经只隔离了 DB_PATH、没隔离输出目录,测试数据污染了真实 site/。"""
    db = tmp_path / "s.db"
    conn = connect(db)
    save_jobs(conn, [Job(source="t", src_id="1", title="x", url="https://x/1")])
    sandbox = tmp_path / "site"
    out = export_snapshot(db, out_dir=sandbox)
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["generated_at"].endswith("+00:00")
    assert data["stats"]["jobs_total"] == 1
    # 三个产物都只存在于沙箱,不写真实 site/
    assert sorted(p.name for p in sandbox.iterdir()) == ["data.json", "feed.xml", "jobs.csv"]
