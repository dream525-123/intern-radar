"""入库管线:清洗 -> 方向标签归类 -> 去重入库。

方向标签从标题关键词推断,只做"宁缺毋滥"的归类:
匹配不上就不打标签,避免误导筛选。
"""
import re

from .db import upsert_job, upsert_post
from .models import Job, Post

# 方向 -> 标题关键词(按序匹配,一个岗位可命中多个方向)
DIRECTION_KEYWORDS: dict[str, tuple[str, ...]] = {
    "后端": ("后端", "服务端", "Server", "Java", "Golang", "Go开发", "C/C++",
             "C++", "Rust", ".NET", "PHP"),
    "前端": ("前端", "Web开发", "Web前端", "React", "Vue", "H5"),
    "算法/大模型": ("算法", "大模型", "LLM", "NLP", "CV", "机器学习", "深度学习",
                   "AIGC", "Agent", "RL", "数据挖掘", "推荐"),
    "客户端": ("客户端", "安卓", "Android", "iOS", "鸿蒙", "HarmonyOS", "Flutter"),
    "测试": ("测试", "QA", "质量保障", "测开"),
    "数据": ("数据分析", "数据开发", "数仓", "大数据", "BI"),
    "运维/SRE": ("运维", "SRE", "DevOps", "网管"),
    "安全": ("安全", "攻防", "渗透", "安全运营"),
    "产品/运营": ("产品", "运营", "用户增长"),
    "硬件/嵌入式": ("硬件", "嵌入式", "芯片", "FPGA", "驱动", "单片机"),
}

_WS = re.compile(r"\s+")
# 字体解码失败的兜底校验(评审 #3):残留的 PUA 区码点一律剔除,
# 让 upsert 的"空值不覆盖"逻辑接管,避免乱码污染或误存。
_PUA_RE = re.compile(r"[\uE000-\uF8FF]")
# 字面数字实体残留(lxml 未解码的 &#xef30 这类),同样视为解码失败
_ENTITY_RE = re.compile(r"&#x?[0-9a-fA-F]{2,6};?")
# 薪资/天数/时长这些"必然含数字"的字段,清洗后没有数字且不属于
# 面议类文本,即判定为解码失败残留 → 置空,绝不用 "/天" 这种半截
# 字符串覆盖库里已有的好数据(老师评审二 #1)。
_PAY_NO_NUMBER_OK = ("面议", "商议", "保密", "待遇面谈")
# ASCII 技术词用词边界匹配,防止 "Java" 误命中 "JavaScript"(评审 #5)
_ASCII_KW = re.compile(r"^[A-Za-z0-9+#./]+$")


def sanitize_pay_field(text: str) -> str:
    """薪资类字段有效性校验:字面实体残留或无数字(非面议)→ 置空。"""
    if not text:
        return ""
    if _ENTITY_RE.search(text):
        return ""
    if any(word in text for word in _PAY_NO_NUMBER_OK):
        return text
    if not re.search(r"\d", text):
        return ""
    return text


def _keyword_pattern(keyword: str) -> re.Pattern | None:
    """ASCII 关键词编译成带前后边界的正则;中文关键词用子串匹配即可。"""
    if not _ASCII_KW.fullmatch(keyword):
        return None
    return re.compile(
        r"(?<![A-Za-z0-9+#])" + re.escape(keyword) + r"(?![A-Za-z0-9+#])",
        re.IGNORECASE)


def clean_text(text: str | None) -> str:
    """把各种空白(换行、缩进、&nbsp;残留)压成单个空格并去首尾;
    剔除 PUA 区码点(字体解码失败的残留)。"""
    if not text:
        return ""
    return _WS.sub(" ", _PUA_RE.sub("", text)).strip()


_SALARY_RANGE = re.compile(r"(\d+)\s*[-~至]\s*(\d+)\s*元?\s*/\s*(天|日|周|月|小时)")
_SALARY_SINGLE = re.compile(r"(\d+)\s*元?\s*/\s*(天|日|周|月|小时)")
_PERIOD_NORMALIZE = {"日": "天"}


def parse_salary(text: str):
    """把薪资文本解析成 (min, max, 周期);面议或解析不出返回 None。

    支持 "300-500/天"、"200-500元/天"、"100/天" 等形式。
    """
    if not text or "面议" in text:
        return None
    m = _SALARY_RANGE.search(text)
    if m:
        lo, hi, period = int(m.group(1)), int(m.group(2)), m.group(3)
        return lo, max(lo, hi), _PERIOD_NORMALIZE.get(period, period)
    m = _SALARY_SINGLE.search(text)
    if m:
        val, period = int(m.group(1)), m.group(2)
        return val, val, _PERIOD_NORMALIZE.get(period, period)
    return None


# 跨源合并的规范化 key(评审六 #4):公司+标题+城市,
# 去掉空白与中英文标点后小写化——两源写法差异在标点/空格时能对上
_DEDUP_STRIP_RE = re.compile(r"[\s()（）【】\[\]/、,，。．.\-—·]+")


def normalize_dedup_key(company: str, title: str, city: str) -> str:
    """生成跨源合并 key。公司或标题缺失时返回空串:
    空值参与合并会把一堆岗位误合到一起,宁可不合。"""
    parts = [_DEDUP_STRIP_RE.sub("", clean_text(text) or "").lower()
             for text in (company, title, city)]
    if not parts[0] or not parts[1]:
        return ""
    return "|".join(parts)


def score_jd(jd_text: str, keywords: list[str] | None = None) -> int:
    """JD 文本的技能匹配得分 = 命中的关键词数(去重、大小写不敏感)。"""
    from . import config
    kws = keywords if keywords is not None else config.SKILL_KEYWORDS
    if not jd_text:
        return 0
    low = jd_text.lower()
    return sum(1 for kw in set(kws) if kw.lower() in low)


def classify(title: str) -> tuple[str, ...]:
    """按关键词给岗位打方向标签。

    ASCII 词(Java/Go/C++...)带词边界,避免 JavaScript 命中 Java
    这类误判;中文词无边界概念,子串匹配。
    """
    hits = []
    for direction, keywords in DIRECTION_KEYWORDS.items():
        for kw in keywords:
            pattern = _keyword_pattern(kw)
            if pattern is not None:
                matched = pattern.search(title)
            else:
                matched = kw.lower() in title.lower()
            if matched:
                hits.append(direction)
                break
    return tuple(hits)


def save_jobs(conn, jobs: list[Job]) -> int:
    """清洗 + 校验 + 归类 + 入库,返回新增条数。"""
    new = 0
    for job in jobs:
        job.title = clean_text(job.title)
        job.company = clean_text(job.company)
        job.city = clean_text(job.city)
        job.salary = sanitize_pay_field(clean_text(job.salary))
        job.days_per_week = sanitize_pay_field(clean_text(job.days_per_week))
        job.duration = sanitize_pay_field(clean_text(job.duration))
        if not job.title or not job.src_id:
            continue  # 关键字段缺失直接丢弃,防止脏数据入库
        job.tags = classify(job.title)
        job.dedup_key = normalize_dedup_key(job.company, job.title, job.city)
        parsed = parse_salary(job.salary)
        if parsed:
            job.salary_min, job.salary_max, job.salary_period = parsed
        new += upsert_job(conn, job)
    conn.commit()
    return new


def save_posts(conn, posts: list[Post]) -> int:
    new = 0
    for post in posts:
        post.title = clean_text(post.title)
        post.author = clean_text(post.author)
        post.company = clean_text(post.company)
        post.excerpt = clean_text(post.excerpt)
        post.content = clean_text(getattr(post, "content", ""))
        if not post.title or not post.src_id:
            continue
        new += upsert_post(conn, post)
    conn.commit()
    return new
