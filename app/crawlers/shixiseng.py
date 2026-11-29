"""实习僧实习列表爬虫。

列表页是 SSR,但 ?p=N 分页无效(翻页同样是前端 XHR)——
v1 每次抓第一页 20 条,理由同 nowcoder_jobs.py。
薪资/天数/时长是字体反爬,交给 shixiseng_font 解码,失败时保留原码点不阻塞入库。
"""
import logging

import parsel

from ..models import Job
from .base import HttpFetcher
from .shixiseng_font import build_decoder, extract_font_url

log = logging.getLogger("intern-radar")

JOBS_URL = "https://www.shixiseng.com/interns?k=&p=1"


def parse_jobs(html: str, decode) -> list[Job]:
    """从列表页 HTML 解析岗位。decode 是字体解码函数,纯函数可离线单测。"""
    sel = parsel.Selector(text=html)
    jobs: list[Job] = []
    for card in sel.css(".intern-item"):
        src_id = card.xpath("@data-intern-id").get("")
        title = card.css(".intern-detail__job a.title::attr(title)").get("")
        if not src_id or not title:
            continue
        url = card.css(".intern-detail__job a.title::attr(href)").get("")
        city = decode(card.css(".intern-detail__job .city ::text").get("") or "")
        salary = decode("".join(
            card.css(".intern-detail__job span.day ::text").getall()))
        days = duration = ""
        for span in card.css(".intern-detail__job p.tip span"):
            text = decode("".join(span.xpath(".//text()").getall()))
            if "天/周" in text:
                days = text
            elif "个月" in text:
                duration = text
        jobs.append(Job(
            source="shixiseng",
            src_id=src_id,
            title=decode(title),
            url=(url or f"https://www.shixiseng.com/intern/{src_id}").split("?")[0],
            company=decode(card.css(".intern-detail__company a.title::attr(title)").get("")),
            city=(city or "").strip(),
            salary=salary.strip(),
            days_per_week=days,
            duration=duration,
        ))
    return jobs


def fetch_jobs(fetcher: HttpFetcher | None = None) -> list[Job]:
    fetcher = fetcher or HttpFetcher(sample_prefix="shixiseng")
    html = fetcher.get(JOBS_URL)
    if not html:
        raise RuntimeError("实习僧列表页抓取失败")
    decode = lambda t: t  # noqa: E731  字体缺失时的兜底:保留原码点
    font_url = extract_font_url(html)
    if font_url:
        font_bytes = fetcher.get_bytes(font_url)
        if font_bytes:
            try:
                decode = build_decoder(font_bytes)
            except Exception as exc:
                log.warning("字体解析失败,薪资保留原码点:%s", exc)
        else:
            log.warning("字体下载失败,薪资保留原码点")
    else:
        log.warning("页面中未找到字体地址,薪资保留原码点")
    jobs = parse_jobs(html, decode)
    if not jobs:
        fetcher._save_sample(JOBS_URL, html, force=True)  # 页面疑似改版,刷新样本
    log.info("实习僧解析出 %d 个岗位", len(jobs))
    return jobs
