"""无头浏览器封装:渲染 SPA 页面后返回最终 HTML。

为什么需要它(博客素材):牛客面经频道是纯前端渲染的 SPA,
XHR 接口带签名、移动端也是空壳,逆向接口脆弱且绕过签名有合规嫌疑;
无头浏览器就是"用真实浏览器访问公开页面",慢一点但稳。

等待策略(评审 #5):不用固定 sleep 猜加载时长——
- 有 wait_selector 时,滚动加载按"条目数是否增长"自适应等待,
  数据到齐立刻返回,慢网络等满超时,快网络提前结束;
- browser.close() 放 finally,异常时不残留进程。
"""
import json
import logging

from playwright.sync_api import sync_playwright

from .. import config
from .base import polite_delay, robots_allows

log = logging.getLogger("intern-radar")


def render_html(url: str, wait_selector: str | None = None,
                settle_ms: int = 3000, scroll_rounds: int = 0,
                scroll_timeout_ms: int = 8000) -> str | None:
    """打开 url 渲染,返回最终 HTML。

    scroll_rounds > 0 时向下滚动触发无限加载:每滚一轮等待
    wait_selector 命中的元素数超过滚动前,连续等待超时即认为
    没有更多数据,提前收工。
    """
    if not robots_allows(url, config.BROWSER_UA):
        log.warning("robots.txt 不允许抓取,跳过:%s", url)
        return None
    polite_delay(url)
    browser = None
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
            else:
                page.wait_for_timeout(settle_ms)
            if scroll_rounds and wait_selector:
                count_js = f"() => document.querySelectorAll({json.dumps(wait_selector)}).length"
                for _ in range(scroll_rounds):
                    before = page.evaluate(count_js)
                    page.mouse.wheel(0, 5000)
                    try:
                        page.wait_for_function(
                            f"() => document.querySelectorAll({json.dumps(wait_selector)}).length > {before}",
                            timeout=scroll_timeout_ms)
                    except Exception:
                        # 超时 = 没有加载出更多内容,提前结束
                        log.info("滚动加载已到尽头(停止于 %d 条)", before)
                        break
            html = page.content()
            return html
    except Exception as exc:
        log.warning("浏览器渲染 %s 失败:%s", url, exc)
        return None
    finally:
        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass
