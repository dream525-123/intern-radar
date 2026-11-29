"""全局配置:路径、请求参数、限速策略。

爬虫礼仪集中在这里定义:诚实 UA、按域名限速、低频运行、详情页限量补抓。
"""
from pathlib import Path

# —— 路径 ——
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
SAMPLES_DIR = DATA_DIR / "samples"   # 抓到的列表页 HTML 存档,离线单测用
FONTS_DIR = DATA_DIR / "fonts"       # 实习僧字体文件缓存
DB_PATH = DATA_DIR / "intern_radar.db"

for _d in (DATA_DIR, SAMPLES_DIR, FONTS_DIR):
    _d.mkdir(parents=True, exist_ok=True)

# —— 请求头 ——
# 默认用诚实 UA 标明项目身份(站点方可以直接联系或封禁,这是爬虫的礼仪);
# 若站点对非浏览器 UA 返回 403,再把 DISGUISE_UA 改为 True 降级处理。
PROJECT_UA = (
    "intern-radar/0.1 (student project; low-frequency crawling of public "
    "list pages; https://github.com/dream525-123/intern-radar)"
)
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
DISGUISE_UA = False

REQUEST_HEADERS = {
    "User-Agent": BROWSER_UA if DISGUISE_UA else PROJECT_UA,
    "Accept-Language": "zh-CN,zh;q=0.9",
}

# —— 限速:每个域名两次请求之间的随机间隔(秒) ——
# 牛客 robots.txt 未设 Crawl-delay,给 2~5s;实习僧未提供 robots 信息,更保守。
DOMAIN_DELAY = {
    "nowcoder.com": (2.0, 5.0),
    "shixiseng.com": (3.0, 6.0),
}
DEFAULT_DELAY = (3.0, 6.0)

REQUEST_TIMEOUT = 15.0   # 单请求超时(秒)
MAX_RETRIES = 2          # 请求失败重试次数
SAVE_SAMPLES = True      # 抓到的 HTML 存档到 data/samples/

FRESH_DAYS = 7           # 新鲜度窗口(评审 #4):超过 N 天未见面的记录归档,不再展示

# 产出骤降告警(评审二 #5):单源产出低于阈值,或比上次成功运行
# 跌幅超过一半时,在输出与 run_log 中告警。选择器失效往往表现为
# "抓取成功但条目骤减",不会触发失败退出,必须单独盯。
MIN_ITEMS_PER_SOURCE = {
    "nowcoder-jobs": 5,
    "shixiseng": 5,
    "nowcoder-posts": 3,
}

DETAILS_PER_RUN = 5      # 每轮补抓的面经详情页数量(低频,详情页才是全文)
JD_PER_RUN = 5           # 每轮补抓的岗位 JD 详情数量(技能匹配排序的数据源)
JD_MIN_CHARS = 100       # JD 有效长度下限,低于此值视为抓取失败
SKILL_KEYWORDS: list[str] = [
    # 技能匹配打分的关键词,可按个人简历方向增删
    "Java", "Python", "Go", "SQL", "MySQL", "Redis", "Linux", "Docker",
    "Spring", "微服务", "前端", "React", "Vue", "大模型", "LLM",
    "机器学习", "数据仓库", "分布式", "消息队列",
]
SITE_URL = "https://dream525-123.github.io/intern-radar/"  # RSS 用绝对地址

# 关键词订阅推送(可选,默认休眠):见 app/notify.py 的配置说明。
# 环境变量 NOTIFY_KEYWORDS 优先于这里的关键词列表。
NOTIFY_KEYWORDS: list[str] = []

# —— 展示 ——
EXCERPT_LEN = 80         # 面经摘要截取长度
CONTENT_LEN = 2000       # 面经全文入库截取长度(供全文检索)
DETAIL_MIN_CHARS = 300   # 列表预览长度低于此值的才值得补抓详情页
