"""命令行入口。

用法:
    python -m app.cli crawl [sources...]   # 抓取入库,默认三个源全跑
    python -m app.cli crawl shixiseng      # 只跑指定源
    python -m app.cli serve [--port 8000]  # 启动 Web
    python -m app.cli export               # DB -> site/data.json 静态快照
"""
import argparse
import logging

from . import config
from .crawlers.nowcoder_jobs import fetch_jobs as fetch_nowcoder_jobs
from .crawlers.nowcoder_posts import fetch_posts as fetch_nowcoder_posts
from .crawlers.shixiseng import fetch_jobs as fetch_shixiseng_jobs
from .db import connect, log_run, now
from .pipeline import save_jobs, save_posts

SOURCES = {
    "nowcoder-jobs": "牛客实习广场",
    "shixiseng": "实习僧",
    "nowcoder-posts": "牛客面经",
}


def cmd_crawl(args: argparse.Namespace) -> None:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        datefmt="%H:%M:%S")
    names = args.sources or list(SOURCES)
    unknown = [n for n in names if n not in SOURCES]
    if unknown:
        raise SystemExit(f"未知数据源: {unknown},可选: {list(SOURCES)}")
    conn = connect()
    fetchers = {
        "nowcoder-jobs": fetch_nowcoder_jobs,
        "shixiseng": fetch_shixiseng_jobs,
        "nowcoder-posts": fetch_nowcoder_posts,
    }
    for name in names:
        started = now()
        print(f"== 抓取 {SOURCES[name]} ({name}) ==")
        try:
            if name == "nowcoder-posts":
                posts = fetchers[name]()
                new = save_posts(conn, posts)
                log_run(conn, name, "ok", started, new_posts=new)
                print(f"   新增 {new} 条面经(抓到 {len(posts)} 条)")
            else:
                jobs = fetchers[name]()
                new = save_jobs(conn, jobs)
                log_run(conn, name, "ok", started, new_jobs=new)
                print(f"   新增 {new} 条岗位(抓到 {len(jobs)} 条)")
        except Exception as exc:
            log_run(conn, name, "error", started, message=str(exc)[:500])
            print(f"   失败:{exc}")
    conn.close()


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
        cmd_crawl(args)
    elif args.command == "serve":
        cmd_serve(args)
    elif args.command == "export":
        cmd_export(args)


if __name__ == "__main__":
    main()
