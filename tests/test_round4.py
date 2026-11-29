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

def test_csv_includes_dedup_key(tmp_path):
    db = tmp_path / "s.db"
    conn = connect(db)
    save_jobs(conn, [Job(source="t", src_id="1", title="x", url="https://x/1",
                         company="字节跳动", city="上海")])
    out = export_snapshot(db, out_dir=tmp_path / "site")
    with open(out.parent / "jobs.csv", encoding="utf-8-sig") as f:
        header = next(csv.reader(f))
    assert "dedup_key" in header
