"""关键词订阅推送(评审四功能项):让聚合站变成"主动找上门"的工具。

默认完全休眠:只有同时配置了关键词和通知渠道才会工作,CI 里零配置零副作用。

配置方式(环境变量,避免把秘密写进仓库):
- NOTIFY_KEYWORDS:逗号分隔关键词,如 "Java,大模型,上海"
- 渠道 A:NOTIFY_WECHAT_WEBHOOK=企业微信群机器人 webhook 地址
- 渠道 B:NOTIFY_SMTP_HOST / NOTIFY_SMTP_PORT(默认 465)/
  NOTIFY_SMTP_USER / NOTIFY_SMTP_PASS / NOTIFY_EMAIL_TO

触发时机:crawl 成功后,对最近 24 小时收录的岗位按关键词匹配,命中即推送。
GitHub Actions 里在仓库 Settings → Secrets 配好上面几个变量即可开启。
"""
import logging
import os
import smtplib
from datetime import datetime, timedelta, timezone
from email.mime.text import MIMEText
from email.utils import formataddr

import httpx

from . import config
from .db import now

log = logging.getLogger("intern-radar")

CUTOFF_HOURS = 24


def get_keywords() -> list[str]:
    raw = os.environ.get("NOTIFY_KEYWORDS") or ",".join(config.NOTIFY_KEYWORDS)
    return [k.strip() for k in raw.split(",") if k.strip()]


def notify_new_matches(conn) -> int:
    """按渠道独立匹配、推送、打标(评审六 #3)。

    渠道之间互不影响:微信成功、邮件失败时,邮件用户下一轮仍会收到,
    因为两个渠道各有自己的打标列(notified_wechat / notified_email)。
    命中超过 20 条时按每轮 20 条分批,多轮跑完后会陆续送达——这是
    有意的限流设计,README 已写明。
    """
    keywords = get_keywords()
    if not keywords:
        return 0
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=CUTOFF_HOURS)
              ).isoformat(timespec="seconds")
    channels = []
    webhook = os.environ.get("NOTIFY_WECHAT_WEBHOOK")
    if webhook:
        channels.append(("notified_wechat",
                         lambda content: _post_wechat(webhook, content)))
    if os.environ.get("NOTIFY_SMTP_HOST"):
        channels.append(("notified_email", _send_email))

    sent = 0
    for mark_col, sender in channels:
        matches = _unnotified_matches(conn, keywords, cutoff, mark_col)
        if not matches:
            continue
        if sender(_build_content(keywords, matches)):
            _mark_notified(conn, mark_col, matches)
            sent += 1
    log.info("订阅推送:发送 %d 个渠道", sent)
    return sent


def _unnotified_matches(conn, keywords: list[str], cutoff: str,
                        mark_col: str) -> list[dict]:
    """取该渠道还没推送过、且命中关键词的岗位(单轮至多 20 条)。"""
    rows = conn.execute(
        f"""SELECT id, title, company, city, tags, salary, url, source FROM jobs
            WHERE {mark_col} = '' AND first_seen_at >= ?""", (cutoff,)).fetchall()
    matches = [
        dict(r) for r in rows
        if any(kw.lower() in " ".join(filter(None, [
            r["title"], r["company"] or "", r["city"] or "",
            (r["tags"] or "").replace(",", " ")])).lower()
            for kw in keywords)
    ]
    return matches[:20]


def _build_content(keywords: list[str], matches: list[dict]) -> str:
    source_name = {"nowcoder": "牛客", "shixiseng": "实习僧"}
    lines = [f"**实习雷达订阅提醒**:命中关键词 {'、'.join(keywords)},"
             f"新增 {len(matches)} 条", ""]
    for m in matches:
        lines.append(f"> [{m['title']}]({m['url']}) "
                     f"{source_name.get(m['source'], m['source'])} · "
                     f"{m['city'] or '—'} · {m['salary'] or '面议'} · {m['company'] or ''}")
    return "\n".join(lines)


def _mark_notified(conn, mark_col: str, matches: list[dict]) -> None:
    """渠道发送成功后才给该渠道的命中项打标(列名来自内部白名单)。"""
    ts = now()
    conn.executemany(f"UPDATE jobs SET {mark_col}=? WHERE id=?",
                     [(ts, m["id"]) for m in matches])
    conn.commit()


def _post_wechat(webhook: str, content: str) -> bool:
    """企业微信群机器人。失败只记日志,不影响抓取主流程。

    注意(评审七 #1):机器人对参数错误/webhook 失效也常返回 HTTP 200,
    真实成败要看 JSON 里的 errcode 是否为 0——只看状态码会把失败当
    成功,导致订阅错误打标(永久漏收)、告警假送达。
    """
    try:
        resp = httpx.post(webhook, timeout=10,
                          json={"msgtype": "markdown",
                                "markdown": {"content": content[:4000]}})
        if resp.status_code != 200:
            log.warning("企业微信推送失败 HTTP %s:%s", resp.status_code, resp.text[:200])
            return False
        errcode = resp.json().get("errcode", -1)
        if errcode != 0:
            log.warning("企业微信推送被拒 errcode=%s:%s", errcode, resp.text[:200])
            return False
        return True
    except Exception as exc:
        log.warning("企业微信推送异常:%s", exc)
    return False


def _smtp_connect(host: str, port: int):
    """按端口选择连接方式(评审五 #5):465 走 SSL,587 等走 STARTTLS。"""
    if port == 465:
        return smtplib.SMTP_SSL(host, port, timeout=15)
    smtp = smtplib.SMTP(host, port, timeout=15)
    smtp.starttls()
    return smtp


def _send_email(content: str) -> bool:
    host = os.environ.get("NOTIFY_SMTP_HOST")
    port = int(os.environ.get("NOTIFY_SMTP_PORT", "465"))
    user = os.environ.get("NOTIFY_SMTP_USER", "")
    password = os.environ.get("NOTIFY_SMTP_PASS", "")
    to = os.environ.get("NOTIFY_EMAIL_TO", user)
    if not (host and user and password and to):
        log.warning("邮件渠道配置不完整,跳过")
        return False
    try:
        msg = MIMEText(content, "plain", "utf-8")
        msg["Subject"] = "实习雷达订阅提醒:有命中关键词的新岗位"
        msg["From"] = formataddr(("intern-radar", user))
        msg["To"] = to
        with _smtp_connect(host, port) as smtp:
            smtp.login(user, password)
            smtp.sendmail(user, [to], msg.as_string())
        return True
    except Exception as exc:
        log.warning("邮件推送失败:%s", exc)
        return False
