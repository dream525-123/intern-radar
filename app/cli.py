"""命令行入口。

用法:
    python -m app.cli crawl [sources...]   # 抓取入库,默认三个源全跑
    python -m app.cli crawl shixiseng      # 只跑指定源
    python -m app.cli serve [--port 8000]  # 启动 Web
    python -m app.cli export               # DB -> site/data.json 静态快照
"""
import argparse
import logging
import os

from . import config
from .crawlers.nowcoder_jobs import fetch_jobs as fetch_nowcoder_jobs
from .crawlers.nowcoder_posts import fetch_posts as fetch_nowcoder_posts
from .crawlers.shixiseng import fetch_jobs as fetch_shixiseng_jobs
from .db import archive_stale, connect, log_run, now
from .pipeline import save_jobs, save_posts

SOURCES = {
    "nowcoder-jobs": "牛客实习广场",
    "shixiseng": "实习僧",
    "nowcoder-posts": "牛客面经",
}


def _warn_if_drop(conn, source: str, count: int, started: str,
                  new_jobs: int = 0, new_posts: int = 0) -> None:
    """产出骤降告警(评审二 #5):低于阈值或环比跌一半时记录到输出与 run_log。

    环比基准用 items_count(抓到的总条数)——new_* 是新增数,稳态增量
    抓取时恒为 0,拿它比较告警永远不触发(评审三 #1 的教训)。
    只告警不失败——0 条走"全部失败/零产出"的退出逻辑。
    """
    warnings: list[str] = []
    floor = config.MIN_ITEMS_PER_SOURCE.get(source, 5)
    if count < floor:
        warnings.append(f"产出 {count} 条低于阈值 {floor},疑似选择器失效或页面改版")
    prev = conn.execute(
        """SELECT items_count FROM run_log
           WHERE source=? AND status='ok' ORDER BY id DESC LIMIT 1""",
        (source,)).fetchone()  # 当前这次的日志还没写入,最新一行就是上一次
    if prev is not None and prev["items_count"]:
        if prev["items_count"] >= max(floor, 2) * 2 and count < prev["items_count"] * 0.5:
            warnings.append(f"环比骤降:{prev['items_count']} → {count}(跌幅超 50%)")
    if warnings:
        message = ";".join(warnings)
        log_run(conn, source, "ok", started, new_jobs=new_jobs,
                new_posts=new_posts, items_count=count, message=message)
        print(f"   [WARN] {message}")
        _send_warning_to_webhook(message)
    else:
        log_run(conn, source, "ok", started, new_jobs=new_jobs,
                new_posts=new_posts, items_count=count)


def _send_warning_to_webhook(message: str) -> None:
    """告警外送(评审六):复用订阅的企业微信 webhook,未配置则静默跳过。"""
    webhook = os.environ.get("NOTIFY_WECHAT_WEBHOOK")
    if not webhook:
        return
    try:
        from .notify import _post_wechat
        if _post_wechat(webhook, f"**实习雷达抓取告警**:{message}"):
            print("   告警已通过企业微信 webhook 外送")
    except Exception as exc:
        print(f"   [WARN] 告警外送失败:{exc}")


def _archive_one(conn, source: str) -> None:
    """单源抓取成功后只归档该源(评审三 #3):失败的源本轮没有新数据
    补回,归档它的旧条目会造成空窗。"""
    archived = archive_stale(conn, config.FRESH_DAYS, sources=[source])
    if archived:
        print(f"   归档 {archived} 条超 {config.FRESH_DAYS} 天未更新的记录")


def _enrich_details(conn, limit: int | None = None) -> None:
    """低频抓取面经详情页正文(评审三 #4):列表预览只有 ~130 字,
    "全文检索"要名副其实就得抓详情;每天每轮限量,robots 检查在 fetcher 内。"""
    from .crawlers.nowcoder_posts import enrich_details
    done = enrich_details(conn, limit=limit or config.DETAILS_PER_RUN)
    if done:
        print(f"   已补抓 {done} 条面经详情页全文")


def _enrich_jds(conn, limit: int | None = None) -> None:
    """低频补抓岗位 JD 详情并打技能匹配分(评审八功能项)。"""
    from .crawlers.nowcoder_jobs import enrich_job_details
    done = enrich_job_details(conn, limit=limit or config.JD_PER_RUN)
    if done:
        print(f"   已补抓 {done} 条岗位 JD 详情")


def cmd_crawl(args: argparse.Namespace, fetchers: dict | None = None,
              conn=None) -> int:
    """抓取全部/指定源并入库。返回进程退出码。

    失败判定(用于阻止 CI 部署旧快照):
    - 任一源抛异常记为失败;全部源都失败,或合计抓到 0 条,返回 1
    - 部分源失败但其余正常:返回 0,保证单源故障不拖垮整站更新
    外部传入 conn 时不负责关闭(测试复用同一连接)。
    """
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        datefmt="%H:%M:%S")
    names = args.sources or list(SOURCES)
    unknown = [n for n in names if n not in SOURCES]
    if unknown:
        raise SystemExit(f"未知数据源: {unknown},可选: {list(SOURCES)}")
    fetchers = fetchers or {
        "nowcoder-jobs": fetch_nowcoder_jobs,
        "shixiseng": fetch_shixiseng_jobs,
        "nowcoder-posts": fetch_nowcoder_posts,
    }
    own_conn = conn is None
    conn = conn or connect()
    outcomes: list[tuple[str, str, int]] = []  # (源, ok/error, 条数)
    for name in names:
        started = now()
        print(f"== 抓取 {SOURCES[name]} ({name}) ==")
        try:
            if name == "nowcoder-posts":
                posts = fetchers[name]()
                new = save_posts(conn, posts)
                count = len(posts)
                outcomes.append((name, "ok", count))
                print(f"   新增 {new} 条面经(抓到 {count} 条)")
                _warn_if_drop(conn, name, count, started, new_posts=new)
                _enrich_details(conn)
                _archive_one(conn, name)
            else:
                jobs = fetchers[name]()
                new = save_jobs(conn, jobs)
                count = len(jobs)
                outcomes.append((name, "ok", count))
                print(f"   新增 {new} 条岗位(抓到 {count} 条)")
                _warn_if_drop(conn, name, count, started, new_jobs=new)
                _enrich_jds(conn)
                _archive_one(conn, name)
        except Exception as exc:
            log_run(conn, name, "error", started, message=str(exc)[:500])
            print(f"   失败:{exc}")
            outcomes.append((name, "error", 0))

    if any(status == "ok" for _, status, _ in outcomes):
        try:
            from .notify import notify_new_matches
            sent = notify_new_matches(conn)
            if sent:
                print(f"== 订阅推送:已通过 {sent} 个渠道发送 ==")
        except Exception as exc:
            # 推送是附加能力,任何失败都不影响抓取与部署主流程
            print(f"   [WARN] 订阅推送失败(不影响抓取):{exc}")

    if own_conn:
        conn.close()

    failed = [n for n, status, _ in outcomes if status == "error"]
    total_items = sum(count for _, status, count in outcomes if status == "ok")
    if len(failed) == len(names) or total_items == 0:
        print(f"[FAIL] 全部源失败或 0 条产出({outcomes}),以非零码退出阻止部署")
        return 1
    if failed:
        print(f"[WARN] 部分源失败:{failed},其余源正常,继续")
    return 0


def cmd_serve(args: argparse.Namespace) -> None:
    import uvicorn

    from .api import app
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


def cmd_export(args: argparse.Namespace) -> None:
    from .snapshot import export_snapshot

    path = export_snapshot()
    print(f"静态快照已生成:{path}")


def main() -> None:
    parser = argparse.ArgumentParser(description="实习雷达:实习信息与面经聚合")
    sub = parser.add_subparsers(dest="command", required=True)

    p_crawl = sub.add_parser("crawl", help="抓取数据并入库")
    p_crawl.add_argument("sources", nargs="*", choices=list(SOURCES),
                         help="要抓的源,留空为全部")

    p_serve = sub.add_parser("serve", help="启动 Web 界面")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8000)

    sub.add_parser("export", help="生成静态站点快照 site/data.json")

    args = parser.parse_args()
    if args.command == "crawl":
        raise SystemExit(cmd_crawl(args))
    elif args.command == "serve":
        cmd_serve(args)
    elif args.command == "export":
        cmd_export(args)


if __name__ == "__main__":
    main()
