"""牛客面经爬虫(笔试面试题的主要来源)。

面经频道(https://www.nowcoder.com/interview/center)是 SPA:
- 无公开无签名接口,逆向脆弱 → 用无头浏览器渲染后解析(取舍见 base.py/browser.py)
- 无限滚动加载,按"条目数增长"自适应滚动(browser.py),一般 30 条上下

解析锚点说明:内容块的 id 前缀 feed-post-content- 是最稳定锚点;
标题/作者行目前还依赖两个样式类(tw-mb-1 / tw-h-9),如失效
会先在"作者行回退"里退化匹配,页面改版时优先更新样本再调解析器。

页面上的时间是"3 天前 / 今天 15:31"这类相对表达,入库前统一
解析为绝对时间(北京时间,带时区),否则快照会随时间失真。
"""
import logging
import re
from datetime import datetime, timedelta, timezone

import parsel

from .. import config
from ..models import Post
from .browser import render_html

log = logging.getLogger("intern-radar")

POSTS_URL = "https://www.nowcoder.com/interview/center"
_BJ = timezone(timedelta(hours=8))  # 牛客页面时间均为北京时间

_POST_ID = re.compile(r"feed-post-content-(\d+)")
_REL_TIME = re.compile(
    r"(刚刚|\d+ ?(?:秒|分钟|小时)前|今天 ?(\d{2}:\d{2})|昨天 ?(\d{2}:\d{2})|(\d+) ?天前|(\d{2})-(\d{2}))")


def parse_relative_time(text: str, now_bj: datetime | None = None) -> str | None:
    """把源站相对时间解析为带时区的绝对时间(ISO,北京时间)。

    解析不出返回 None,调用方保留原文,不让相对字符串进库存。
    """
    now_bj = now_bj or datetime.now(_BJ)
    m = _REL_TIME.search(text)
    if not m:
        return None
    if m.group(1) == "刚刚":
        return now_bj.isoformat(timespec="seconds")
    if "秒" in m.group(1) or "分钟" in m.group(1):
        n = int(re.search(r"\d+", m.group(1)).group())
        return (now_bj - timedelta(seconds=n if "秒" in m.group(1) else n * 60)
                ).isoformat(timespec="seconds")
    if "小时" in m.group(1):
        return (now_bj - timedelta(hours=int(m.group(1).split()[0]))).isoformat(timespec="seconds")
    if m.group(2):  # 今天 HH:MM
        h, mi = map(int, m.group(2).split(":"))
        return now_bj.replace(hour=h, minute=mi, second=0, microsecond=0).isoformat(timespec="seconds")
    if m.group(3):  # 昨天 HH:MM
        h, mi = map(int, m.group(3).split(":"))
        return (now_bj - timedelta(days=1)).replace(
            hour=h, minute=mi, second=0, microsecond=0).isoformat(timespec="seconds")
    if m.group(4):  # N 天前
        return (now_bj - timedelta(days=int(m.group(4)))).isoformat(timespec="seconds")
    # MM-DD:默认今年;若解析出的日期在未来(跨年帖子),按去年处理
    month, day = int(m.group(5)), int(m.group(6))
    try:
        dt = now_bj.replace(month=month, day=day, hour=12, minute=0,
                            second=0, microsecond=0)
        if dt > now_bj:
            dt = dt.replace(year=dt.year - 1)
        return dt.isoformat(timespec="seconds")
    except ValueError:
        return None


def parse_posts(html: str) -> list[Post]:
    """从渲染后的面经页 HTML 解析帖子。纯函数,可离线单测。"""
    sel = parsel.Selector(text=html)
    posts: list[Post] = []
    seen: set[str] = set()
    for node in sel.css("div[id^=feed-post-content]"):
        m = _POST_ID.search(node.xpath("@id").get(""))
        if not m:
            continue
        pid = m.group(1)
        if pid in seen:
            continue
        seen.add(pid)
        title = "".join(
            node.xpath('../div[contains(@class,"tw-mb-1")]//text()').getall()
        ).strip()
        if not title:
            continue
        # 作者行在卡片根(祖父层)下;样式类失效时回退:找含相对时间表达的兄弟行
        author = ""
        publish_time = ""
        rows = node.xpath('../../div[contains(@class,"tw-h-9")]')
        if not rows:
            rows = node.xpath('../../preceding-sibling::div[.//text()]')
        for row in rows:
            row_text = "".join(row.xpath(".//text()").getall())
            tm = _REL_TIME.search(row_text)
            if not tm:
                continue
            publish_time = parse_relative_time(row_text) or tm.group(1)
            author = row_text[:tm.start()].strip().split()[0] if row_text[:tm.start()].strip() else ""
            break
        content = "".join(
            node.css(".vue-ellipsis-js-content-text ::text").getall()
        ).strip()
        posts.append(Post(
            source="nowcoder",
            src_id=pid,
            title=title,
            url=f"https://www.nowcoder.com/discuss/{pid}",
            author=author,
            category="面经",
            company=_guess_company(title),
            excerpt=content[:config.EXCERPT_LEN],
            publish_time=publish_time,
        ))
    return posts


def _guess_company(title: str) -> str:
    """从标题猜公司名:第一个空格前的词(如 '小红书 Agent平台研发 实习')。"""
    token = title.split()[0] if title.split() else ""
    # 太短(单字)或明显是疑问句的不算公司
    if len(token) < 2 or token.endswith(("吗", "?", "?")):
        return ""
    return token


def fetch_posts(scroll_rounds: int = 5) -> list[Post]:
    html = render_html(POSTS_URL, wait_selector="[id^=feed-post-content-]",
                       scroll_rounds=scroll_rounds)
    if not html:
        raise RuntimeError("牛客面经频道渲染失败")
    from .base import HttpFetcher  # 复用样本存档逻辑
    HttpFetcher(sample_prefix="nowcoder")._save_sample(POSTS_URL, html)
    posts = parse_posts(html)
    log.info("牛客面经解析出 %d 条", len(posts))
    return posts
