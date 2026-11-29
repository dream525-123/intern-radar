# 实习雷达 intern-radar

聚合 **实习岗位** 与 **面经/笔试面试题** 的个人工具站:爬虫抓取 → SQLite 入库 → FastAPI 展示,一个项目同时产出 GitHub 仓库、本地 demo、技术博客三份材料。

## 功能

- **双源实习岗位**:牛客实习广场 + 实习僧,`(source, src_id)` 源内去重,**同岗跨源展示层合并**(规范化 key:公司+标题+城市,保留双来源链接),按关键词/城市/技术方向/来源筛选;上次访问后新增的岗位带"新"标记(localStorage 已读集合,可一键"全部标为已读")
- **个人收藏**:岗位卡片 ☆ 收藏,"只看收藏"筛选,一键导出收藏 CSV(浏览器本地生成)
- **面经频道**:牛客面经(含笔试题、面试题原文),支持标题/公司/正文全文搜索;列表预览过短的帖子**低频补抓详情页正文**(每轮限量 5 条)
- **洞察页**:城市 × 平均日薪条形图、近 30 天岗位收录趋势(纯 SVG,零依赖)
- **订阅与导出**:面经 RSS(`feed.xml`)、岗位数据 CSV(`jobs.csv`,带 BOM,Excel 直接打开)、**关键词订阅推送**(企业微信/邮件,可选)
- **技术方向自动归类**:标题关键词(ASCII 词带边界,JavaScript 不会误判成 Java)
- **JSON API**:`/api/v1/jobs`、`/api/v1/posts`(关键词走 FTS5 全文检索,分词匹配)、`/api/v1/runs`(抓取历史与健康度)、`/api/v1/stats`;自动文档在 `/docs`(Swagger)与 `/redoc`
- **薪资结构化 + 速览**:`300-500/天` 解析为 min/max/周期入库,站点筛选结果实时显示平均日薪
- **去重与新鲜度**:`(source, src_id)` 唯一键去重;重复抓取**只覆盖非空字段**且薪资类字段经过"无数字即无效"校验,某次解析异常不会污染已有数据;超过 7 天未再见的记录移入归档表(仅限本次抓取的源),源站撤下的岗位不再展示
- **抓取失败不部署**:全部源失败或产出 0 条时 CLI 以非零码退出,CI 中止部署,线上不会出现旧快照冒充新数据
- **岗位 JD 与技能匹配**:牛客岗位详情页低频补抓(每轮 5 条),按技能关键词命中数打分(`config.SKILL_KEYWORDS` 可按简历方向增删),站点可按"技能匹配"排序
- **实习僧字体反爬破解**:薪资/天数/时长在源站被自定义字体编码,本项目通过字体 cmap 字形名映射还原明文(见 `app/crawlers/shixiseng_font.py`)

## API 调用示例

服务启动后(`python -m app.cli serve`),交互式文档在 `/docs`:

```bash
# 岗位列表:按城市与方向筛选
curl "http://127.0.0.1:8000/api/v1/jobs?city=%E5%8C%97%E4%BA%AC&tag=%E5%90%8E%E7%AB%AF"

# 面经全文检索(FTS5 + jieba 分词)
curl "http://127.0.0.1:8000/api/v1/posts?q=%E8%81%94%E5%90%88%E7%B4%A2%E5%BC%95"

# 抓取运行历史(健康度)
curl "http://127.0.0.1:8000/api/v1/runs"
```

## 快速开始

```bash
pip install -r requirements.txt
# 面经源需要无头浏览器,首次使用安装一次:
playwright install chromium

# 抓取(三个源全跑,或指定: crawl shixiseng)
python -m app.cli crawl

# 启动 Web
python -m app.cli serve            # http://127.0.0.1:8000

# 测试(全离线,基于存档样本)
pip install -r requirements-dev.txt   # pytest 是开发依赖
pytest tests/ -v
```

## 可选:关键词订阅推送

默认完全休眠。想让新岗位主动找上门,在 **GitHub 仓库 Settings → Secrets and variables → Actions** 配置环境变量即可(本地运行则 export 同名变量):

| 变量 | 说明 |
|---|---|
| `NOTIFY_KEYWORDS` | 逗号分隔关键词,如 `Java,大模型,上海` |
| `NOTIFY_WECHAT_WEBHOOK` | 企业微信群机器人 webhook 地址(任选其一) |
| `NOTIFY_SMTP_HOST` / `NOTIFY_SMTP_PORT` / `NOTIFY_SMTP_USER` / `NOTIFY_SMTP_PASS` / `NOTIFY_EMAIL_TO` | SMTP 邮件渠道(任选其一) |

每次抓取成功后,对**该渠道未推送过**的新岗位按关键词匹配(标题/公司/城市/方向标签),命中即推送——单轮至多 20 条,命中更多时**按轮次分批送达**;两个渠道各自独立打标,一个渠道失败不影响另一个。未配置时零副作用——上述 Secrets 已在工作流的抓取步骤注入,配置即生效。

## 定时运行

### 方式一:GitHub Actions(推荐,默认已配置)

`.github/workflows/crawl-and-deploy.yml` 在云上完成"抓取 → 导出快照 → 部署"一条龙:

- 定时:北京时间每天 08:30 / 20:30 各一次(也可在 Actions 页手动触发)
- 每次运行在 runner 上现抓现构建,把 `site/`(静态快照)发布到 GitHub Pages
- **数据不入仓库,但跨运行持久**:SQLite 通过 Actions cache 保存/恢复(失败运行也保存),增量去重与"收录于"时间线真实生效;不提交进仓库是为了避免二进制文件让仓库无限膨胀
- **失败保护**:全部源抓取失败时工作流直接失败,不会用旧数据重新部署
- 首次部署需在仓库 Settings → Pages 把 Source 设为 **GitHub Actions**

### 方式二:本地 Windows 任务计划程序

```bat
schtasks /Create /TN "intern-radar" /SC DAILY /ST 08:30 ^
  /TR "cmd /c cd /d G:\ZCode\intern-radar && python -m app.cli crawl && python -m app.cli export"
```

## 目录结构

```
app/
  config.py            # 限速、UA、路径等全部策略参数
  db.py                # SQLite schema 与 upsert
  models.py            # Job / Post 数据模型
  pipeline.py          # 清洗、方向标签、去重入库
  api.py               # FastAPI 页面与 JSON API
  cli.py               # crawl / serve 命令
  crawlers/
    base.py            # HttpFetcher:限速/重试/robots/样本存档
    browser.py         # Playwright 渲染 SPA 页面
    nowcoder_jobs.py   # 牛客实习广场(SSR 解析)
    nowcoder_posts.py  # 牛客面经(无头浏览器)
    shixiseng.py       # 实习僧列表(SSR 解析)
    shixiseng_font.py  # 字体反爬破解
web/                   # Jinja2 模板 + 静态资源(本地 serve 用,零构建)
site/                  # 静态站点(Pages 部署目录):index.html + app.js + data.json
.github/workflows/     # crawl-and-deploy:定时抓取 + Pages 部署
tests/                 # 离线单测,基于 data/samples/ 存档的真实页面
docs/                  # 技术博客提纲
data/samples/          # 抓取页面存档,单测夹具 + 页面改版排查
```

## 数据源与合规

- 只抓**公开列表页**,遵守 robots.txt(见 `base.py` 的实现,含"空 robots 文件 = 未发布规则"的规范处理)
- 每域名请求间隔 2~6 秒随机抖动,每天跑 1~2 次,远低于正常浏览强度
- 默认使用如实标明身份的 UA(站点方可直接识别/联系);被拒时切换浏览器 UA 的开关在 `config.py`
- 所有条目**链接回源站**,摘要仅截取预览长度;不绕过登录、验证码或签名接口
- 仅个人学习使用,请勿商用或二次分发数据

## 已知的取舍(Roadmap)

| 事项 | 现状 | 升级方向 |
|---|---|---|
| 牛客/实习僧翻页 | 只抓第一页(翻页走带签名 XHR) | 逆向接口或走官方合作渠道 |
| 面经数量 | 列表匿名上限 10 条/次;详情页每轮补抓 5 条补齐全文 | 多 tab 页抓取(算法/校招等) |
| 部署 | GitHub Pages 静态快照,Actions 每日两次自动更新 | 想要搜索即服务可再加后端(如 Render 免费档) |
| 订阅推送 | ✅ 已实现:关键词匹配(标题/公司/城市/方向)+ 企业微信 webhook / SMTP 邮件,渠道独立打标 | 推送正文带上技能匹配得分 |
| 岗位 JD 与技能匹配 | ✅ 已实现:详情页每轮补抓 5 条,SKILL_KEYWORDS 命中数打分,站点可排序 | 打分模型升级为 TF-IDF / 嵌入向量 |
| 跨源合并 | ✅ 展示层合并:规范化 key(公司+标题+城市),同岗保留双来源链接 | 入库层合并与冲突策略 |
