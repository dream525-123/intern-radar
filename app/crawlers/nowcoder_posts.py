"""牛客面经爬虫(笔试面试题的主要来源)。

面经频道(https://www.nowcoder.com/interview/center)是 SPA:
- 无公开无签名接口,逆向脆弱 → 用无头浏览器渲染后解析(取舍见 base.py/browser.py)
- 无限滚动加载,滚动 3 轮约 30 条,低频运行足够
卡片结构(渲染后):
  卡片根 div.tw-px-5.tw-pb-5
  ├── 作者行(div.tw-h-9):作者名 + 相对时间 + 学校/头衔标签
  ├── 标题行(div.tw-mb-1):如 "小红书 Agent平台研发 实习"
  └── 内容 div#feed-post-content-<id> > a.feed-text > 摘要文本
"""
import logging
import re

import parsel

from .. import config
from ..models import Post
from .browser import render_html

log = logging.getLogger("intern-radar")

POSTS_URL = "https://www.nowcoder.com/interview/center"

_POST_ID = re.compile(r"feed-post-content-(\d+)")
_REL_TIME = re.compile(r"(刚刚|\d+ ?(?:秒|分钟|小时)前|今天 ?\d{2}:\d{2}|昨天 ?\d{2}:\d{2}|\d+ ?天前|\d{2}-\d{2})")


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
        # 作者行在卡片根(祖父层)下
        author = ""
        publish_time = ""
        for row in node.xpath('../../div[contains(@class,"tw-h-9")]'):
            row_text = "".join(row.xpath(".//text()").getall())
            tm = _REL_TIME.search(row_text)
            if not tm:
                continue
            publish_time = tm.group(1)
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


def fetch_posts(scroll_rounds: int = 3) -> list[Post]:
    html = render_html(POSTS_URL, settle_ms=4000, scroll_rounds=scroll_rounds)
    if not html:
        log.warning("牛客面经渲染失败")
        return []
    from .base import HttpFetcher  # 复用样本存档逻辑
    HttpFetcher(sample_prefix="nowcoder")._save_sample(POSTS_URL, html)
    posts = parse_posts(html)
    log.info("牛客面经解析出 %d 条", len(posts))
    return posts
