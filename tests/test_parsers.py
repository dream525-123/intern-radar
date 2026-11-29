"""离线单测:全部基于 data/samples/ 里存档的真实页面,不依赖网络。

样本的价值:页面改版时,先更新样本就能定位是解析器坏了还是页面变了。
"""
from pathlib import Path

import pytest

from app.crawlers.nowcoder_jobs import parse_jobs
from app.crawlers.nowcoder_posts import parse_posts
from app.crawlers.shixiseng import parse_jobs as parse_sxs_jobs
from app.crawlers.shixiseng_font import build_decoder
from app.pipeline import classify, clean_text, save_jobs
from app.models import Job

SAMPLES = Path(__file__).resolve().parent.parent / "data" / "samples"


def read(name: str) -> str:
    return (SAMPLES / name).read_text(encoding="utf-8")


# ---------- 牛客实习广场 ----------

def test_nowcoder_jobs_parse():
    jobs = parse_jobs(read("nowcoder_jobs_intern_center.html"))
    assert len(jobs) == 20
    first = jobs[0]
    assert first.source == "nowcoder"
    assert first.src_id.isdigit()
    assert first.url.startswith("https://www.nowcoder.com/jobs/detail/")
    assert first.title and first.company
    # 城市里不该混进运营标签
    assert "直达官网" not in first.city
    for job in jobs:
        assert "/jobs/detail/" in job.url


# ---------- 牛客面经 ----------

def test_nowcoder_posts_parse():
    posts = parse_posts(read("nowcoder_interview_center.html"))
    assert len(posts) == 10
    ids = {p.src_id for p in posts}
    assert len(ids) == 10  # 无重复
    for p in posts:
        assert p.url == f"https://www.nowcoder.com/discuss/{p.src_id}"
        assert p.title
        assert p.category == "面经"


def test_guess_company():
    from app.crawlers.nowcoder_posts import _guess_company
    assert _guess_company("小红书 Agent平台研发 实习") == "小红书"
    assert _guess_company("字节 AI全栈 凉") == "字节"
    assert _guess_company("怎么准备秋招?") == ""


# ---------- 实习僧字体破解 ----------

@pytest.fixture(scope="module")
def decoder():
    font = (SAMPLES / "shixiseng_font1.woff").read_bytes()
    return build_decoder(font)


def test_font_decode_digits(decoder):
    assert decoder("&#xef30&#xf567&#xf567/天") == "100/天"
    assert decoder("&#xf090&#xf567&#xf090&#xf4f9届实习生") == "2027届实习生"


def test_font_decode_chinese(decoder):
    # 0xe11d -> uni5DE5(工), 0xf3ed -> uni4F5C(作), 0xefac -> uni751F(生)
    assert decoder("纸膜手&#xe11d制&#xf3ed实习&#xefac") == "纸膜手工制作实习生"


def test_font_decode_plain_text_untouched(decoder):
    assert decoder("薪资面议") == "薪资面议"
    assert decoder("北京") == "北京"


def test_shixiseng_jobs_parse(decoder):
    jobs = parse_sxs_jobs(read("shixiseng_internskp1.html"), decoder)
    assert len(jobs) == 20
    for j in jobs:
        assert j.source == "shixiseng"
        assert j.src_id.startswith("inn_")
        assert "&#x" not in j.title + j.salary  # 不能残留码点或字面实体
    salaries = {j.salary for j in jobs}
    assert any("/天" in s for s in salaries)


# ---------- pipeline ----------

def test_clean_text():
    assert clean_text("  多   行\n文本\t ") == "多 行 文本"
    assert clean_text(None) == ""


def test_classify():
    assert "后端" in classify("Java开发实习生")
    assert "算法/大模型" in classify("大模型应用算法实习生")
    assert classify("行政助理") == ()


def test_save_jobs_dedup():
    import sqlite3

    from app.db import SCHEMA
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    job = Job(source="test", src_id="1", title="Java实习生", url="http://x/1")
    assert save_jobs(conn, [job]) == 1  # 第一次:新增
    assert save_jobs(conn, [job]) == 0  # 第二次:去重,不新增
    rows = conn.execute("SELECT * FROM jobs").fetchall()
    assert len(rows) == 1
    assert rows[0]["tags"] == "后端"  # 入库时自动归类
