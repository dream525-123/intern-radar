"""第四轮评审修复的回归测试。

- #1 企业微信 HTTP 200 + errcode≠0 必须判为失败(否则错误打标、永久漏收)
- #2 旧库 notified_at 一次性回填到渠道列,防升级后重复推
- #3 CSV 表头带 dedup_key(展示层合并、数据层保留两行的口径说明)
"""
import csv
import json
import sqlite3

import pytest

from app.db import connect
from app.models import Job
from app.pipeline import save_jobs
from app.snapshot import export_snapshot

from pathlib import Path

SAMPLES = Path(__file__).resolve().parent.parent / "data" / "samples"


@pytest.fixture
def conn():
    return connect(":memory:")


# ---------- 评审七 #1:企业微信 errcode 校验 ----------

class FakeResp:
    def __init__(self, payload, status_code=200, text=None):
        self.payload = payload
        self.status_code = status_code
        self.text = text or json.dumps(payload)

    def json(self):
        return self.payload


def test_wechat_errcode_zero_is_success(monkeypatch):
    from app import notify
    payloads = []
    monkeypatch.setattr(notify.httpx, "post",
                        lambda url, **kw: payloads.append(kw) or
                        FakeResp({"errcode": 0, "errmsg": "ok"}))
    saved = []
    monkeypatch.setattr(notify, "_mark_notified",
                        lambda c, col, m: saved.append(col))
    assert notify._post_wechat("https://hook", "hi") is True
    assert payloads[0]["json"]["markdown"]["content"] == "hi"
    assert saved == []  # 成功路径不打标(由调用方按渠道处理)


def test_wechat_errcode_nonzero_is_failure(monkeypatch):
    """评审七 #1:HTTP 200 + errcode=40014(webhook 失效)必须判为失败。"""
    from app import notify
    saved = []
    monkeypatch.setattr(notify.httpx, "post",
                        lambda url, **kw: FakeResp({"errcode": 40014}))
    monkeypatch.setattr(notify, "_mark_notified",
                        lambda c, col, m: saved.append(col))
    assert notify._post_wechat("https://hook", "hi") is False
    assert saved == []  # 失败绝不打标,否则该渠道用户永久漏收


def test_wechat_http_error_is_failure(monkeypatch):
    from app import notify
    monkeypatch.setattr(notify.httpx, "post",
                        lambda url, **kw: FakeResp({}, status_code=502))
    assert notify._post_wechat("https://hook", "hi") is False


# ---------- 评审七 #2:notified_at 一次性回填 ----------

# 旧库 schema(评审六之前):有 notified_at 单渠道列,没有新渠道列
OLD_JOBS_DDL = """
CREATE TABLE jobs (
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
    notified_at  TEXT DEFAULT '',
    UNIQUE(source, src_id)
);
"""


def _seed_old_db(db: Path) -> None:
    raw = sqlite3.connect(db)
    raw.execute(OLD_JOBS_DDL)
    raw.execute(
        "INSERT INTO jobs (source, src_id, title, url, first_seen_at,"
        " last_seen_at, notified_at) VALUES"
        " ('t','1','旧岗位','https://x/1','2026-11-20T10:00:00+00:00',"
        "  '2026-11-20T10:00:00+00:00','2026-11-21T09:00:00+00:00')")
    raw.commit()
    raw.close()


def test_notified_at_backfilled_to_channels(tmp_path):
    """模拟旧库:notified_at 已打标、新渠道列不存在;
    升级后若不回填,这批岗位会被当成"未推送"再推一遍(评审七 #2)。"""
    db = tmp_path / "old.db"
    _seed_old_db(db)
    conn = connect(db)  # 迁移在此发生
    row = conn.execute("SELECT notified_wechat, notified_email FROM jobs").fetchone()
    assert row["notified_wechat"] == "2026-11-21T09:00:00+00:00"
    assert row["notified_email"] == row["notified_wechat"]


def test_backfill_is_idempotent(tmp_path):
    db = tmp_path / "old.db"
    _seed_old_db(db)
    conn = connect(db)
    # 再次触发迁移路径(幂等)
    from app.db import _ensure_columns
    _ensure_columns(conn)
    row = conn.execute("SELECT notified_wechat FROM jobs").fetchone()
    assert row["notified_wechat"] == "2026-11-21T09:00:00+00:00"  # 未被破坏


# ---------- 评审七 #3:CSV 带 dedup_key ----------

# ---------- 评审八:岗位 JD 补抓与技能匹配 ----------

def test_score_jd():
    from app.pipeline import score_jd
    jd = "负责 Java 服务端开发,熟悉 MySQL 和 Redis,了解 Docker 部署"
    # Java/SQL(MySQL 的子串)/MySQL/Redis/Docker = 5 个不同关键词
    assert score_jd(jd) == 5
    assert score_jd("行政助理岗") == 0
    assert score_jd("") == 0


def test_parse_job_jd_html():
    from app.crawlers.nowcoder_jobs import parse_jd_html
    html = (SAMPLES / "nowcoder_job_detail_389598.html").read_text(encoding="utf-8")
    jd = parse_jd_html(html)
    assert len(jd) > 200  # 详情 JD 远长于标题摘要
    assert "岗位职责" in jd or "岗位要求" in jd


def test_update_job_jd_score_roundtrip(conn):
    from app.db import update_job_jd
    save_jobs(conn, [Job(source="nowcoder", src_id="1", title="Java实习生",
                         url="https://x/1")])
    assert update_job_jd(conn, "nowcoder", "1", "熟悉 Java 与 MySQL", 3)
    row = conn.execute("SELECT jd, jd_score FROM jobs").fetchone()
    assert row["jd_score"] == 3 and "Java" in row["jd"]


def test_failed_jd_marked_negative(conn):
    """失败标记为 -1,不再每轮重试(与面经 detail_status 同思路)。"""
    from app.db import update_job_jd
    save_jobs(conn, [Job(source="nowcoder", src_id="1", title="x", url="https://x/1")])
    update_job_jd(conn, "nowcoder", "1", "", -1)
    row = conn.execute("SELECT jd, jd_score FROM jobs").fetchone()
    assert row["jd"] == "" and row["jd_score"] == -1


def test_csv_includes_dedup_key(tmp_path):
    db = tmp_path / "s.db"
    conn = connect(db)
    save_jobs(conn, [Job(source="t", src_id="1", title="x", url="https://x/1",
                         company="字节跳动", city="上海")])
    out = export_snapshot(db, out_dir=tmp_path / "site")
    with open(out.parent / "jobs.csv", encoding="utf-8-sig") as f:
        header = next(csv.reader(f))
    assert "dedup_key" in header
