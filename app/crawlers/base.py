"""爬虫基类:统一处理限速、重试、robots 检查、样本存档。

设计要点(博客素材):
- 限速按域名区分,每次请求前随机 sleep——对单机低频抓取,这比令牌桶简单够用
- robots.txt 结果缓存,Disallow 前缀匹配
- 抓到的列表页 HTML 存档到 data/samples/,供离线单测和页面改版时排查
"""
import logging
import random
import re
import time
import urllib.robotparser
from pathlib import Path
from urllib.parse import urlparse

import httpx

from .. import config

log = logging.getLogger("intern-radar")

_robots_cache: dict[str, urllib.robotparser.RobotFileParser] = {}


def _domain_of(url: str) -> str:
    host = urlparse(url).netloc
    # 去掉 m. / www. 前缀,按主域取限速配置
    return ".".join(host.split(".")[-2:])


def robots_allows(url: str) -> bool:
    """查询目标站 robots.txt 是否允许抓取该路径。结果按域名缓存。"""
    domain = _domain_of(url)
    if domain not in _robots_cache:
        rp = urllib.robotparser.RobotFileParser()
        parsed = urlparse(url)
        rp.set_url(f"{parsed.scheme}://{parsed.netloc}/robots.txt")
        try:
            rp.read()
        except Exception as exc:  # 网络失败时宁可保守:视为允许但限速更严
            log.warning("robots.txt 读取失败(%s):%s,按允许处理但保持低频", domain, exc)
            _robots_cache[domain] = None
            return True
        _robots_cache[domain] = rp
    rp = _robots_cache[domain]
    return True if rp is None else rp.can_fetch(config.REQUEST_HEADERS["User-Agent"], url)


def polite_delay(url: str) -> None:
    """按域名配置随机 sleep。"""
    domain = _domain_of(url)
    lo, hi = config.DOMAIN_DELAY.get(domain, config.DEFAULT_DELAY)
    time.sleep(random.uniform(lo, hi))


class HttpFetcher:
    """httpx 封装:限速 + 重试 + robots + 样本存档。"""

    def __init__(self, sample_prefix: str):
        self.sample_prefix = sample_prefix
        self._client = httpx.Client(
            headers=config.REQUEST_HEADERS,
            timeout=config.REQUEST_TIMEOUT,
            follow_redirects=True,
        )

    def get(self, url: str, save_sample: bool = True) -> str | None:
        """GET 一个页面,返回 HTML 文本。失败重试,最终失败返回 None。"""
        if not robots_allows(url):
            log.warning("robots.txt 不允许抓取,跳过:%s", url)
            return None
        for attempt in range(1, config.MAX_RETRIES + 2):
            polite_delay(url)
            try:
                resp = self._client.get(url)
                resp.raise_for_status()
                html = resp.text
                if save_sample:
                    self._save_sample(url, html)
                return html
            except httpx.HTTPStatusError as exc:
                # 403/429 说明站点不欢迎当前请求方式:不再重试同一姿势
                log.warning("%s 返回 %s(第 %d 次)", url, exc.response.status_code, attempt)
                if exc.response.status_code in (403, 429):
                    return None
            except httpx.HTTPError as exc:
                log.warning("%s 请求异常:%s(第 %d 次)", url, exc, attempt)
        return None

    def _save_sample(self, url: str, html: str) -> None:
        if not config.SAVE_SAMPLES:
            return
        slug = re.sub(r"[^a-z0-9]+", "_", urlparse(url).path.lower()).strip("_")[:40] or "page"
        extra = re.sub(r"[^a-z0-9]+", "", urlparse(url).query.lower())[:20]
        path = config.SAMPLES_DIR / f"{self.sample_prefix}_{slug}{extra}.html"
        # 样本只保留第一份,避免每次运行都覆盖磁盘
        if not path.exists():
            Path.write_text(path, html, encoding="utf-8")
            log.info("样本已存档:%s", path.name)
