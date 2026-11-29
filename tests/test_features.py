"""第二轮功能升级的测试:薪资结构化、FTS5 全文检索、归档范围、API。"""
import sqlite3

import pytest

from app.db import SCHEMA, archive_stale
from app.models import Job, Post
from app.pipeline import parse_salary, save_jobs, save_posts


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    return c


# ---------- 薪资结构化 ----------

def test_parse_salary_range():
    assert parse_salary("300-500/天") == (300, 500, "天")
    assert parse_salary("200-500元/天") == (200, 500, "天")
    assert parse_salary("300-500元/日") == (300, 500, "天")  # 日 归一为 天


def test_parse_salary_single_and_period():
    assert parse_salary("100/天") == (100, 100, "天")
    assert parse_salary("500元/周") == (500, 500, "周")


def test_parse_salary_unparseable():
    assert parse_salary("薪资面议") is None
    assert parse_salary("") is None
    assert parse_salary("200-500元") is None  # 没有周期,不猜


def test_salary_structured_in_db(conn):
    save_jobs(conn, [
        Job(source="t", src_id="1", title="实习生", url="https://x/1",
            salary="300-500/天"),
        Job(source="t", src_id="2", title="面议岗", url="https://x/2",
            salary="薪资面议"),
    ])
    rows = {r["src_id"]: dict(r) for r in conn.execute("SELECT * FROM jobs")}
    assert rows["1"]["salary_min"] == 300 and rows["1"]["salary_max"] == 500
    assert rows["1"]["salary_period"] == "天"
    assert rows["2"]["salary_min"] is None


# ---------- 归档范围(评审二 #3) ----------

def test_archive_scoped_to_sources(conn):
    save_jobs(conn, [
        Job(source="nowcoder", src_id="1", title="牛客岗", url="https://x/1"),
        Job(source="shixiseng", src_id="2", title="僧岗", url="https://x/2"),
    ])
    conn.execute("UPDATE jobs SET last_seen_at = datetime('now', '-8 days')")
    # 只归档 nowcoder:shixiseng 的数据即便同样"过期"也不动
    assert archive_stale(conn, days=7, sources=["nowcoder"]) == 1
    assert conn.execute("SELECT COUNT(*) FROM jobs WHERE source='shixiseng'").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM jobs_archive WHERE source='nowcoder'").fetchone()[0] == 1


# ---------- FTS5 全文检索 ----------

def test_fts_fulltext_search(conn):
    save_posts(conn, [
        Post(source="nowcoder", src_id="1", title="字节 AI全栈 面经",
             url="https://x/1", content="问了 MySQL 联合索引和事务隔离级别"),
        Post(source="nowcoder", src_id="2", title="吉利 后端一面",
             url="https://x/2", content="Spring 的 IOC 和 AOP 底层原理"),
    ])
    # 正文关键词能命中,标题搜不到的词也能找到
    rows = conn.execute(
        "SELECT p.src_id FROM posts_fts f JOIN posts p ON p.id=f.rowid "
        "WHERE posts_fts MATCH ?", ("隔离级别",)).fetchall()
    assert [r["src_id"] for r in rows] == ["1"]
    rows = conn.execute(
        "SELECT p.src_id FROM posts_fts f JOIN posts p ON p.id=f.rowid "
        "WHERE posts_fts MATCH ?", ("底层原理",)).fetchall()
    assert [r["src_id"] for r in rows] == ["2"]


def test_fts_update_replaces_old_content(conn):
    save_posts(conn, [Post(source="t", src_id="1", title="t", url="https://x/1",
                           content="旧内容关于Redis")])
    save_posts(conn, [Post(source="t", src_id="1", title="t", url="https://x/1",
                           content="新内容关于Kafka")])
    hits = conn.execute(
        "SELECT p.src_id FROM posts_fts f JOIN posts p ON p.id=f.rowid "
        "WHERE posts_fts MATCH ?", ("Redis",)).fetchall()
    assert hits == []  # 更新后旧词不再命中
    hits = conn.execute(
        "SELECT p.src_id FROM posts_fts f JOIN posts p ON p.id=f.rowid "
        "WHERE posts_fts MATCH ?", ("Kafka",)).fetchall()
    assert len(hits) == 1


# ---------- API ----------

def test_fts_fulltext_search(conn):
    from app.db import tokenize
    save_posts(conn, [
        Post(source="nowcoder", src_id="1", title="字节 AI全栈 面经",
             url="https://x/1", content="问了 MySQL 联合索引和事务隔离级别"),
        Post(source="nowcoder", src_id="2", title="吉利 后端一面",
             url="https://x/2", content="Spring 的 IOC 和 AOP 底层原理"),
    ])
    # MATCH 串必须走分词(api 层的 _fts_match 就是干这个的)
    rows = conn.execute(
        "SELECT p.src_id FROM posts_fts f JOIN posts p ON p.id=f.rowid "
        "WHERE posts_fts MATCH ?", (tokenize("隔离级别"),)).fetchall()
    assert [r["src_id"] for r in rows] == ["1"]
    rows = conn.execute(
        "SELECT p.src_id FROM posts_fts f JOIN posts p ON p.id=f.rowid "
        "WHERE posts_fts MATCH ?", (tokenize("底层原理"),)).fetchall()
    assert [r["src_id"] for r in rows] == ["2"]


def test_fts_update_replaces_old_content(conn):
    from app.db import tokenize
    save_posts(conn, [Post(source="t", src_id="1", title="t", url="https://x/1",
                           content="旧内容关于Redis")])
    save_posts(conn, [Post(source="t", src_id="1", title="t", url="https://x/1",
                           content="新内容关于Kafka")])
    hits = conn.execute(
        "SELECT p.src_id FROM posts_fts f JOIN posts p ON p.id=f.rowid "
        "WHERE posts_fts MATCH ?", (tokenize("Redis"),)).fetchall()
    assert hits == []  # 更新后旧词不再命中
    hits = conn.execute(
        "SELECT p.src_id FROM posts_fts f JOIN posts p ON p.id=f.rowid "
        "WHERE posts_fts MATCH ?", (tokenize("Kafka"),)).fetchall()
    assert len(hits) == 1


# ---------- API ----------

@pytest.fixture
def api_client(monkeypatch, tmp_path):
    # 文件库而非内存库:TestClient 在另一线程跑,sqlite 连接不能跨线程共享,
    # 让 get_conn 每次新开连接(与生产行为一致)
    db_path = tmp_path / "api_test.db"
    seed = sqlite3.connect(db_path)
    seed.row_factory = sqlite3.Row
    seed.executescript(SCHEMA)
    seed.commit()
    seed.close()

    import sqlite3 as _sq
    def _conn():
        c = _sq.connect(db_path)
        c.row_factory = _sq.Row
        return c
    monkeypatch.setattr("app.api.get_conn", _conn)

    from fastapi.testclient import TestClient
    from app.api import app
    return TestClient(app)


def test_api_posts_fulltext(api_client, tmp_path):
    db_path = tmp_path / "api_test.db"
    seed = sqlite3.connect(db_path)
    seed.row_factory = sqlite3.Row
    seed.executescript(SCHEMA)
    seed.close()
    from app.db import connect
    conn = connect(db_path)
    save_posts(conn, [Post(source="nowcoder", src_id="1", title="字节面经",
                           url="https://x/1", content="联合索引与事务隔离")])
    conn.close()
    resp = api_client.get("/api/v1/posts", params={"q": "隔离"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 1
    assert data["items"][0]["company"] == ""


def test_api_runs(api_client):
    resp = api_client.get("/api/v1/runs")
    assert resp.status_code == 200
    assert resp.json()["items"] == []
