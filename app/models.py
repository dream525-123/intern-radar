"""数据模型:爬虫产出、入库前流转的中间结构。

字段尽量保留源站原貌(如 salary 存解码后的显示文本),
清洗和标签归类放在 pipeline,爬虫只负责"忠实抓取"。
"""
from dataclasses import dataclass


@dataclass
class Job:
    """一条实习岗位。source + src_id 是去重主键。"""
    source: str            # nowcoder / shixiseng
    src_id: str            # 源站侧的稳定 id(岗位详情页 id 或链接主键)
    title: str
    url: str
    company: str = ""
    city: str = ""
    salary: str = ""       # 解码后的显示文本,如 "300-500元/天"
    salary_min: int | None = None   # 结构化薪资(评审二:城市×方向统计的地基)
    salary_max: int | None = None
    salary_period: str = ""  # 天 / 周 / 月 / 小时
    days_per_week: str = ""  # 如 "5天/周"
    duration: str = ""     # 如 "实习3个月" / "最少3个月"
    tags: tuple[str, ...] = ()  # 方向标签,由 pipeline 归类
    dedup_key: str = ""    # 跨源合并 key(公司+标题+城市规范化),空串不参与合并


@dataclass
class Post:
    """一条面经/讨论帖(笔试面试题的来源)。source + src_id 去重。"""
    source: str
    src_id: str
    title: str
    url: str
    author: str = ""
    category: str = ""     # 如 面经 / 笔试真题 / 技术讨论
    company: str = ""      # 从标题或标签提取,可能为空
    excerpt: str = ""      # 内容摘要,全文通过 url 回源站
    content: str = ""      # 全文文本(截断存储),供全文检索
    publish_time: str = ""
