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



def test_short_detail_debug(conn, monkeypatch):
    save_posts(conn, [Post(source="nowcoder", src_id="1", title="面经",
                           url="https://x/1", content="预览文字")])
    rows = conn.execute("SELECT source, src_id, detail_status FROM posts").fetchall()
    print("全表:", [dict(r) for r in rows])
    calls = []
    monkeypatch.setattr("app.crawlers.nowcoder_posts.fetch_detail_text",
                        lambda fetcher, pid: calls.append(pid) or "很短的正文")
    from app.crawlers.nowcoder_posts import enrich_details
    got = enrich_details(conn, limit=5)
    print("enrich:", got, "| calls:", calls)
