"""牛客实习广场爬虫。

实习广场第一页(https://www.nowcoder.com/jobs/intern/center)是服务端渲染,
岗位卡片直接在 HTML 里;翻页走带签名的 XHR 接口,不去逆向——
单页 20 条 × 低频运行对个人聚合站已经够用,还换来更好的稳定性和合规性(取舍见博客)。
"""
import logging
import re

import parsel

from .. import config
from ..models import Job
from ..pipeline import clean_text
from .base import HttpFetcher

log = logging.getLogger("intern-radar")

JOBS_URL = "https://www.nowcoder.com/jobs/intern/center"

# info 位里常见的高亮运营标签(带图标的那些),不算城市
_HIGHLIGHT_WORDS = {"助力简历加分", "HR刚处理简历", "急招", "热招", "直达官网"}
# 会出现在城市位置的非城市文本(评审 #5):遇到就跳过,别当城市入库
_NON_CITY_WORDS = {"经验不限", "应届生", "应届毕业生", "应届", "全国", "可远程",
                   "线上", "远程", "兼职", "全职"}

_DETAIL_ID = re.compile(r"/jobs/detail/(\d+)")


def parse_jobs(html: str) -> list[Job]:
    """从实习广场页 HTML 解析岗位列表。纯函数,可离线单测。"""
    sel = parsel.Selector(text=html)
    jobs: list[Job] = []
    for card in sel.css(".job-card-item"):
        url = card.css("a.job-message-boxs::attr(href)").get("")
        m = _DETAIL_ID.search(url)
        title = card.css(".job-name::text").get("")
        if not m or not title:
            continue
        city = ""
        days = ""
        duration = ""
        for node in card.css(".job-info-item"):
            # 带图标的是运营高亮标签;纯文本里再按内容分类
            if node.xpath(".//img"):
                continue
            text = "".join(node.xpath(".//text()").getall()).strip()
            if not text or text in _HIGHLIGHT_WORDS or text in _NON_CITY_WORDS:
                continue
            if "天/周" in text:
                days = text
            elif "个月" in text:
                duration = text
            elif not city:
                city = text
        jobs.append(Job(
            source="nowcoder",
            src_id=m.group(1),
            title=title,
            url=url.split("?")[0],  # 去掉投放渠道参数,链接更干净
            company=card.css("a.company-message-box .company-name::text").get(""),
            city=city,
            salary=card.css(".job-salary::text").get(""),
            days_per_week=days,
            duration=duration,
        ))
    return jobs


def parse_jd_html(html: str) -> str:
    """从岗位详情页(SSR)提取 JD 正文。

    岗位职责/要求在 .job-detail-infos;.job-detail-wrap 里是
    标题/薪资等摘要,信息量低,不作正文。
    """
    sel = parsel.Selector(text=html)
    node = sel.css(".job-detail-infos") or sel.css(".job-detail-wrap")
    if not node:
        return ""
    text = clean_text("".join(node[0].xpath(".//text()").getall()))
    return text[:config.CONTENT_LEN]


def fetch_jd_text(fetcher: HttpFetcher, job_id: str) -> str | None:
    """抓一条岗位详情页的 JD;失败/无正文返回 None。

    save_sample=False:同 fetch_detail_text,一岗一 URL 会让样本无限累积。
    """
    html = fetcher.get(f"https://www.nowcoder.com/jobs/detail/{job_id}",
                       save_sample=False)
    if not html:
        return None
    text = parse_jd_html(html)
    return text if len(text) >= config.JD_MIN_CHARS else None


def enrich_job_details(conn, limit: int | None = None) -> int:
    """为还没抓过 JD 的牛客岗位补抓详情并打技能匹配分(评审八功能项)。

    jd_score=-1 表示已尝试但失败,不再重试;成功的记录得分。
    每轮限量 + 限速,增量补齐存量。
    """
    from ..db import update_job_jd
    from ..pipeline import score_jd
    rows = conn.execute(
        """SELECT src_id FROM jobs
           WHERE source='nowcoder' AND jd='' AND jd_score IS NULL
           ORDER BY last_seen_at DESC LIMIT ?""",
        (limit or config.JD_PER_RUN,)).fetchall()
    fetcher = HttpFetcher(sample_prefix="nowcoder")
    done = 0
    for row in rows:
        text = fetch_jd_text(fetcher, row["src_id"])
        if text:
            update_job_jd(conn, "nowcoder", row["src_id"], text,
                          score_jd(text))
            done += 1
        else:
            update_job_jd(conn, "nowcoder", row["src_id"], "", -1)
    return done


def fetch_jobs(fetcher: HttpFetcher | None = None) -> list[Job]:
    fetcher = fetcher or HttpFetcher(sample_prefix="nowcoder")
    html = fetcher.get(JOBS_URL)
    if not html:
        # 抛异常而不是返回 []:让上层能区分"抓取失败"和"解析结果为空"
        raise RuntimeError("牛客实习广场页面抓取失败")
    jobs = parse_jobs(html)
    if not jobs:
        # 页面大概率改版了,强制刷新样本供离线排查(评审二 #6)
        fetcher._save_sample(JOBS_URL, html, force=True)
    log.info("牛客实习广场解析出 %d 个岗位", len(jobs))
    return jobs
