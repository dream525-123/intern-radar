"""无头浏览器封装:渲染 SPA 页面后返回最终 HTML。

为什么需要它(博客素材):牛客面经频道是纯前端渲染的 SPA,
XHR 接口带签名、移动端也是空壳,逆向接口脆弱且绕过签名有合规嫌疑;
无头浏览器就是"用真实浏览器访问公开页面",慢一点但稳。
"""
import logging

from playwright.sync_api import sync_playwright

from .. import config
from .base import polite_delay, robots_allows

log = logging.getLogger("intern-radar")


def render_html(url: str, wait_selector: str | None = None,
                settle_ms: int = 3000, scroll_rounds: int = 0) -> str | None:
    """打开 url 渲染,返回最终 HTML。

    scroll_rounds > 0 时向下滚动触发无限加载(每轮等 settle_ms 再滚),
    用于 SPA 的"加载更多"列表。
    """
    if not robots_allows(url):
        log.warning("robots.txt 不允许抓取,跳过:%s", url)
        return None
    polite_delay(url)
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(
                user_agent=config.BROWSER_UA,
                viewport={"width": 1280, "height": 800},
                locale="zh-CN",
            )
            page.goto(url, wait_until="domcontentloaded",
                      timeout=config.REQUEST_TIMEOUT * 1000)
            if wait_selector:
                page.wait_for_selector(wait_selector, timeout=15000)
            page.wait_for_timeout(settle_ms)
            for _ in range(scroll_rounds):
                page.mouse.wheel(0, 4000)
                page.wait_for_timeout(settle_ms)
            html = page.content()
            browser.close()
            return html
    except Exception as exc:
        log.warning("浏览器渲染 %s 失败:%s", url, exc)
        return None
