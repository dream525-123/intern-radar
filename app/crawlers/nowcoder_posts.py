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
from ..db import mark_detail_empty, update_post_content
from ..models import Post
from ..pipeline import clean_text
from .base import HttpFetcher
from .browser import render_html

log = logging.getLogger("intern-radar")

POSTS_URL = "https://www.nowcoder.com/interview/center"
_BJ = timezone(timedelta(hours=8))  # 牛客页面时间均为北京时间

_POST_ID = re.compile(r"feed-post-content-(\d+)")
# 数字必须独立成组:评审二 #2——"3小时前"(无空格)曾因 group(1).split()
# 取不到数字而抛 ValueError,整个面经源跟着失败
_REL_TIME = re.compile(
    r"(?:刚刚"
    r"|(?P<n>\d+)\s*(?P<unit>秒|分钟|小时)前"
    r"|今天\s*(?P<hm>\d{1,2}:\d{2})"
    r"|昨天\s*(?P<hm2>\d{1,2}:\d{2})"
    r"|(?P<days>\d+)\s*天前"
    r"|(?P<mo>\d{2})-(?P<da>\d{2}))")
_UNIT_DELTA = {"秒": "seconds", "分钟": "minutes", "小时": "hours"}


def parse_relative_time(text: str, now_bj: datetime | None = None) -> str | None:
    """把源站相对时间解析为带时区的绝对时间(ISO,北京时间)。

    解析不出返回 None,调用方保留原文,不让相对字符串进库存。
    """
    now_bj = now_bj or datetime.now(_BJ)
    m = _REL_TIME.search(text)
    if not m:
        return None
    if m.group("n"):  # N 秒/分钟/小时前
        seconds_map = {"秒": dict(seconds=int(m.group("n"))),
                       "分钟": dict(minutes=int(m.group("n"))),
                       "小时": dict(hours=int(m.group("n")))}
        return (now_bj - timedelta(**seconds_map[m.group("unit")])).isoformat(timespec="seconds")
    if m.group("hm"):  # 今天 HH:MM
        h, mi = map(int, m.group("hm").split(":"))
        return now_bj.replace(hour=h, minute=mi, second=0, microsecond=0).isoformat(timespec="seconds")
    if m.group("hm2"):  # 昨天 HH:MM
        h, mi = map(int, m.group("hm2").split(":"))
        return (now_bj - timedelta(days=1)).replace(
            hour=h, minute=mi, second=0, microsecond=0).isoformat(timespec="seconds")
    if m.group("days"):  # N 天前
        return (now_bj - timedelta(days=int(m.group("days")))).isoformat(timespec="seconds")
    if m.group("mo"):  # MM-DD:默认今年;解析出的日期在未来(跨年帖子)按去年
        try:
            dt = now_bj.replace(month=int(m.group("mo")), day=int(m.group("da")),
                                hour=12, minute=0, second=0, microsecond=0)
            if dt > now_bj:
                dt = dt.replace(year=dt.year - 1)
            return dt.isoformat(timespec="seconds")
        except ValueError:
            return None
    return now_bj.isoformat(timespec="seconds")  # "刚刚"


def parse_posts(html: str) -> list[Post]:
    """从渲染后的面经页 HTML 解析帖子。纯函数,可离线单测。"""
    sel = parsel.Selector(text=html)
    posts: list[Post] = []
    seen: set[str] = set()
    for node in sel.css("div[id^=feed-post-content]"):
        try:
            posts.append(_parse_one(node, seen))
        except Exception as exc:
            # 单条解析失败只丢这一条,不能让整个源跟着失败(评审二 #2)
            log.warning("面经条目解析失败,跳过:%s", exc)
    return [p for p in posts if p is not None]


def _parse_one(node, seen: set) -> Post | None:
    m = _POST_ID.search(node.xpath("@id").get(""))
    if not m:
        return None
    pid = m.group(1)
    if pid in seen:
        return None
    seen.add(pid)
    title = "".join(
        node.xpath('../div[contains(@class,"tw-mb-1")]//text()').getall()
    ).strip()
    if not title:
        return None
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
    return Post(
        source="nowcoder",
        src_id=pid,
        title=title,
        url=f"https://www.nowcoder.com/discuss/{pid}",
        author=author,
        category="面经",
        company=_guess_company(title),
        excerpt=content[:config.EXCERPT_LEN],
        content=content[:config.CONTENT_LEN],
        publish_time=publish_time,
    )


def _guess_company(title: str) -> str:
    """从标题猜公司名:第一个空格前的词(如 '小红书 Agent平台研发 实习')。"""
    token = title.split()[0] if title.split() else ""
    # 太短(单字)或明显是疑问句的不算公司
    if len(token) < 2 or token.endswith(("吗", "?", "?")):
        return ""
    return token


def parse_detail_html(html: str) -> str:
    """从面经详情页(SSR)提取正文。

    容器是 section.post-content-box;详情页正文(~1500 字)是
    列表预览(~130 字)的十倍以上,"全文检索"全靠它。
    """
    sel = parsel.Selector(text=html)
    node = sel.css("section.post-content-box")
    if not node:
        return ""
    text = "".join(node[0].xpath(".//text()").getall())
    return clean_text(text)[:config.CONTENT_LEN]


def fetch_detail_text(fetcher: HttpFetcher | None, post_id: str) -> str | None:
    """抓一条面经详情页并返回正文;失败返回 None,不影响主流程。

    save_sample=False:详情页一帖一个 URL,自动存档会让 samples 目录
    无限膨胀;回归夹具用仓库里固定保存的两份详情样本即可。
    """
    fetcher = fetcher or HttpFetcher(sample_prefix="nowcoder")
    html = fetcher.get(f"https://www.nowcoder.com/discuss/{post_id}",
                       save_sample=False)
    if not html:
        return None
    text = parse_detail_html(html)
    return text or None


def enrich_details(conn, limit: int = 5) -> int:
    """为还没补抓过详情的面经抓取正文,并刷新全文索引。

    按状态筛选(detail_status=''),每条只试一次:即使详情正文
    本身短于预览阈值,也标记完成,绝不做重复请求(评审四 #2)。
    每轮限量 + 每请求限速,增量补齐存量。
    """
    rows = conn.execute(
        """SELECT source, src_id FROM posts
           WHERE source='nowcoder' AND detail_status=''
           ORDER BY last_seen_at DESC LIMIT ?""",
        (limit,)).fetchall()
    fetcher = HttpFetcher(sample_prefix="nowcoder")
    done = 0
    for row in rows:
        text = fetch_detail_text(fetcher, row["src_id"])
        if text:
            update_post_content(conn, row["source"], row["src_id"], text)
            done += 1
        else:
            mark_detail_empty(conn, row["source"], row["src_id"])
    return done


def fetch_posts(scroll_rounds: int = 5) -> list[Post]:
    html = render_html(POSTS_URL, wait_selector="[id^=feed-post-content-]",
                       scroll_rounds=scroll_rounds)
    if not html:
        raise RuntimeError("牛客面经频道渲染失败")
    from .base import HttpFetcher  # 复用样本存档逻辑
    sampler = HttpFetcher(sample_prefix="nowcoder")
    sampler._save_sample(POSTS_URL, html)
    posts = parse_posts(html)
    if not posts:
        sampler._save_sample(POSTS_URL, html, force=True)  # 渲染正常但解析为空,刷新样本
    log.info("牛客面经解析出 %d 条", len(posts))
    return posts
