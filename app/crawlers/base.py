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

_robots_cache: dict[str, tuple[str, urllib.robotparser.RobotFileParser | None]] = {}


def _domain_of(url: str) -> str:
    host = urlparse(url).netloc
    # 去掉 m. / www. 前缀,按主域取限速配置
    return ".".join(host.split(".")[-2:])


def _load_robots(netloc_origin: str) -> tuple[str, urllib.robotparser.RobotFileParser | None]:
    """读取并解析 robots.txt,返回 (状态, 解析器)。

    状态语义(按 robots 协议):
    - parsed:      有规则,按规则判定
    - allow_all:   404 / 内容为空 / 网络失败 —— 站点未发布规则,默认允许(保持低频)
    - disallow_all: 401/403 —— 站点明确拒绝 robots 读取,全部禁止
    """
    url = f"{netloc_origin}/robots.txt"
    try:
        resp = httpx.get(url, headers=config.REQUEST_HEADERS,
                         timeout=10.0, follow_redirects=True)
    except httpx.HTTPError as exc:
        log.warning("robots.txt 请求失败(%s):%s,按未发布规则处理", url, exc)
        return "allow_all", None
    if resp.status_code == 404:
        return "allow_all", None
    if resp.status_code in (401, 403):
        log.warning("robots.txt 返回 %s,站点拒绝读取,全部禁止:%s",
                    resp.status_code, url)
        return "disallow_all", None
    lines = resp.text.splitlines()
    if not any(line.strip() for line in lines):
        # 200 但内容为空(实习僧就是这种情况):未发布任何规则,允许
        return "allow_all", None
    rp = urllib.robotparser.RobotFileParser()
    rp.parse(lines)
    return "parsed", rp


def robots_allows(url: str, user_agent: str | None = None) -> bool:
    """查询目标站 robots.txt 是否允许抓取该路径。结果按域名缓存。

    user_agent 必须传"实际发出请求的那个 UA"(评审 #5):
    httpx 爬虫用 config.REQUEST_HEADERS 的 UA,无头浏览器用 BROWSER_UA,
    两者都要各自过一遍 robots 判定,避免"检查用 A、请求用 B"的错位。
    """
    ua = user_agent or config.REQUEST_HEADERS["User-Agent"]
    parsed = urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    if origin not in _robots_cache:
        _robots_cache[origin] = _load_robots(origin)
    state, rp = _robots_cache[origin]
    if state != "parsed":
        return state == "allow_all"
    return rp.can_fetch(ua, url)


def polite_delay(url: str) -> None:
    """按域名配置随机 sleep。"""
    domain = _domain_of(url)
    lo, hi = config.DOMAIN_DELAY.get(domain, config.DEFAULT_DELAY)
    time.sleep(random.uniform(lo, hi))


class HttpFetcher:
    """httpx 封装:限速 + 重试 + robots + 样本存档。"""

    def __init__(self, sample_prefix: str):
        self.sample_prefix = sample_prefix
        self._ua = config.REQUEST_HEADERS["User-Agent"]
        self._client = httpx.Client(
            headers=config.REQUEST_HEADERS,
            timeout=config.REQUEST_TIMEOUT,
            follow_redirects=True,
        )

    def get(self, url: str, save_sample: bool = True) -> str | None:
        """GET 一个页面,返回 HTML 文本。失败重试,最终失败返回 None。"""
        if not robots_allows(url, self._ua):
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

    def get_bytes(self, url: str) -> bytes | None:
        """GET 二进制资源(字体文件等)。同样限速 + 重试 + robots 检查。"""
        if not robots_allows(url, self._ua):
            log.warning("robots.txt 不允许抓取,跳过:%s", url)
            return None
        for _ in range(config.MAX_RETRIES + 1):
            polite_delay(url)
            try:
                resp = self._client.get(url)
                resp.raise_for_status()
                return resp.content
            except httpx.HTTPError as exc:
                log.warning("%s 请求异常:%s", url, exc)
        return None

    def _save_sample(self, url: str, html: str, force: bool = False) -> None:
        if not config.SAVE_SAMPLES:
            return
        slug = re.sub(r"[^a-z0-9]+", "_", urlparse(url).path.lower()).strip("_")[:40] or "page"
        extra = re.sub(r"[^a-z0-9]+", "", urlparse(url).query.lower())[:20]
        path = config.SAMPLES_DIR / f"{self.sample_prefix}_{slug}{extra}.html"
        # 默认只保留第一份(避免每次运行都动磁盘/git);
        # 解析出 0 条时强制覆盖(评审二 #6):页面改版后存档必须跟着更新,
        # 否则离线测试全绿、线上解析已失效,还拿着改版前的页面排查。
        if force or not path.exists():
            Path.write_text(path, html, encoding="utf-8")
            log.info("样本已存档%s:%s", "(强制覆盖)" if force else "", path.name)
