# SpiderLab 智能可视化网络爬虫系统 — V1.2 设计定稿

- 状态：**开发基准 / Design freeze（非已完成的软件）**
- 版本：1.2.0；日期：2026-11-22
- 现有依据：V1.0需求/架构讨论、V1.1 `DESIGN.md` / `schema.sql` / `interfaces.py`
- 适用：Windows 10/11，Python 3.11，PySide6，requests，BeautifulSoup，SQLite，pytest
- 权威文件：`schema.sql` 是**全新数据库**的表结构；`interfaces.py` 是**设计接口**；`ACCEPTANCE.md` 是验收基线。
- 设计冻结时提供建表脚本和设计验证代码。各里程碑的实际开发与验证结果见 `VALIDATION.txt`。
- V1.3-A 的核心采集和数据层变更见第 4 节及对应接口。

## 0. 修订目的与冻结范围

本次修订补足 V1.1 的用户流程、数据完整性、全局单任务约束、接口缺口、状态与统计定义，以及可重复验收案例。
既有数据库如曾按 V1.1 创建，不得直接用 V1.2 的 `CREATE TABLE IF NOT EXISTS` 覆盖；需要备份并新建，或在真实项目中编写数据库迁移。

### 0.1 P0 / P1 / P2

**P0（验收必须完成）**：
1. 任务管理：中文GUI中创建、编辑、删除、启动、停止；运行状态、结果与日志可查看。
2. 网络爬取：BFS/DFS两种调度、Robots遵守、同run URL去重、请求间隔、网络与解析异常处理。
3. 内容与数据：提取标题、作者、摘要、关键词、发表时间、来源URL；记录PDF链接；存入SQLite，支持搜索和CSV导出。
4. 最小可配置采集：任务编辑时允许填入可选CSS选择器；缺省使用网页元数据，选择器错误明确提示。
5. 工程验收：本地可重复测试站点、核心自动化测试、Windows GUI演示和打包验证。

**P1（P0稳定后再做）**：单独的规则模板管理页、HTML提取预览、BFS/DFS可视化对比、精美仪表盘。

**P2（不属于本次开发冻结承诺）**：分布式/并发、多网站动态浏览器渲染、AI摘要、断点续爬、自动定时、大规模PDF下载。

## 1. 用户与场景

角色：本地使用者（学生/普通信息采集用户），不设置服务器账户，也不要求登录。用户能够运行自建任务，但不能通过程序绕过登录保护或网站使用条款。

能力边界：P0主要适配**可以直接通过HTTP获得HTML正文的公开页面**；无需声称自动适配任意网站。未提供目标字段的页面允许保存空值并附加提取质量提示。对纯JavaScript渲染页面明确提示“不支持当前采集方式”。

### 1.1 核心用户旅程（U01–U10）

| ID | 入口与操作 | 成功反馈 | 失败/边界反馈 |
|---|---|---|---|
| U01 | 首次启动程序 | 初始化空数据库，显示空状态和“新建任务” | 目录不可写→解释原因并提供重试/选择路径，不损坏数据库 |
| U02 | 新建任务：名称、起始URL、BFS/DFS、深度/数量/间隔 | 表单校验→保存→任务列表出现新任务 | URL无效、参数越界、HTTPS访问限制→字段级错误 |
| U03 | 修改任务/关联提取模板 | 保存更新；下次运行使用新的配置 | 运行中任务禁止编辑；旧运行保留配置快照 |
| U04 | 点击启动 | 创建PENDING run；切换到运行详情→RUNNING | 已有活动run→提示“请先结束当前任务”，不启动第二任务 |
| U05 | 监测正在抓取 | 当前URL、已发现、已尝试、完成/失败/跳过、日志更新 | 统计使用明确名称；不把抓取额度当作真实进度百分比 |
| U06 | 点击停止 | RUNNING→STOPPING→STOPPED；保留已提交数据 | 正在请求的HTTP要等待结束或超时，提示“停止中” |
| U07 | 刚启动、尚未开始请求时点击停止 | PENDING→STOPPED（CANCELLED_BEFORE_START） | 不产生任何网页请求 |
| U08 | 正常结束 | COMPLETED，区分“队列耗尽”与“达到数量上限” | 留在队列中的页面可见，但本次不自动恢复 |
| U09 | 查看数据中心、筛选结果、导出CSV | 查询分页、导出当前筛选对应记录 | 无记录→友好空状态；文件写入失败不破坏数据库 |
| U10 | 重启软件，发现上次异常退出 | 旧PENDING/RUNNING/STOPPING→INTERRUPTED，保留记录 | 不自动恢复抓取；用户可新建一次运行 |

### 1.2 GUI页面清单与状态反馈

1. **任务管理（P0）**：作为默认首页；任务列表与空状态，新建/编辑/删除、启动。编辑时有“高级采集字段”区域，可选输入CSS选择器，无需额外页面；无效选择器直接提示。
2. **运行详情（P0）**：当前URL、URL状态数量、耗时、停止按钮、日志列表，确保运行中GUI可响应。
3. **数据中心（P0）**：按运行/标题筛选、分页、文章详情、PDF链接、导出CSV；缺失字段显示为空。
4. **基础设置（P0）**：查看存储路径和限速参数说明；Robots遵守不可关闭。
5. **独立仪表盘/规则模板与HTML预览/算法图表（P1）**：均不阻碍P0闭环；未实现时不显示无效的导航入口。

**按钮状态**：运行中禁用“启动”；停止中禁用重复“停止”；有活动任务时禁用“编辑/删除”；完成或失败可按新run重新启动。运行计数有数字+含义，不以虚假完成率误导用户。

## 2. 实现边界与网络安全

- 仅支持HTTP/HTTPS；初始抓取范围默认**同一主机名**，默认最大深度3、最多尝试50个不同URL、每个请求10秒超时、最多2次有限重试、并发1。请求间隔默认2000ms，用户可配置的最低间隔为1000ms，实际请求间隔取用户配置与目标网站适用限制中的较严格者。
- 所有目标与重定向均由同一个 `UrlSafetyGuard` 统一判定：NORMAL拒绝内网、环回、链路本地、保留/多播、云元数据地址；LOCAL_DEMO仅额外允许本机环回。开发时验证DNS解析与实际连接目标一致；不要让页面解析器、GUI、下载器分别复制一套IP规则。不要在GUI中暴露“抓取任意本地IP”开关。
- 本地fixture演示使用同一个 `UrlSafetyGuard` 的两种**启动配置**：`NORMAL`（默认，仅公网目标）与 `LOCAL_DEMO`（显式开发/演示命令行启动，仅额外允许127.0.0.1/::1）。这不是在网络模块中另加绕过逻辑；两种配置均须遵守Robots、限速、范围和重定向检查。GUI普通模式不提供关闭安全检查的按钮。
- 不自动携带浏览器Cookie、登录会话、私人认证信息；不要保存请求/响应中的个人敏感数据；关闭环境代理继承或以明确配置控制；使用TLS证书校验。
- HTML只作为文本解析和安全预览（若使用富文本控件，转义文本）；禁止执行采集网页的脚本；限制HTML正文默认5MB；每次运行发现URL总量设置保守上限（建议20000条）以避免大页面造成队列膨胀；限制字段长度和日志大小；防止恶意页面耗尽资源。
- 自动重定向关闭。网页重定向每跳验证URL范围、Robots和IP安全（最多5跳）；对于Robots文件本身的重定向，根据RFC 9309按独立规则处理：允许有限跳转、跨权威时也要做公共地址安全校验，规则归属初始origin。若无法安全处理，拒绝抓取而非忽略Robots。
- RFC 9309：robots.txt 2xx按可解析规则执行；4xx通常被视作不可用，协议允许抓取，但项目对401/403/429采取**更保守**的拒绝策略；5xx、超时、网络不可达**fail closed**；robots缓存不超过24小时（不可达时例外）。Crawl-delay非RFC9309规范字段，但 Python `urllib.robotparser` 提供支持，若有效则尊重较严格的间隔。
- 对429/503考虑Retry-After，有限退避；对403不尝试绕过；Robots禁止的页面绝不请求；所有远程数据仅用于允许的学习和公开采集用途。
- 下载器接受 identity 和 gzip。HTTP 响应的传输字节数与解码后字节数分别受同一上限约束。gzip 校验失败沿用正文读取失败处理，无法读取的 Robots 继续保守拒绝。

## 3. 系统架构与边界

```mermaid
flowchart TD
    GUI[PySide6 GUI] --> SVC[TaskService / ResultService / RuleService]
    SVC --> WORKER[QObject worker on QThread]
    WORKER --> ENGINE[CrawlerEngine]
    ENGINE --> URL[UrlPolicy / SafetyGuard]
    ENGINE --> ROBOTS[RobotsPolicy / RateLimiter]
    ENGINE --> HTTP[Downloader]
    ENGINE --> PARSER[HtmlExtractor]
    ENGINE --> FRONTIER[FrontierStore]
    ENGINE --> REPO[RunRepository]
    FRONTIER --> SQL[(SQLite)]
    REPO --> SQL
    WORKER -- Typed events / Qt signals --> GUI
```

- `core/` 不依赖Qt；`services/` 负责编排；`ui/`负责可视化与输入；`database/`负责SQLite。
- 采用Qt推荐的worker-object模式：QObject移动到QThread，后台以信号返回结果；不得从后台线程直接更新控件；每个线程新建SQLite连接，不跨线程共享连接。
- 爬虫顺序执行：并发=1，减少调度竞争；SQLite WAL + busy_timeout + 每连接外键。
- HTTP耗时任务响应于停止标志，但网络请求不能保证立即被中断，UI明确显示STOPPING，最长响应依赖超时设置。

## 4. 数据库：7表与不变量

详见 `schema.sql`。V1.3-A 使用 SQLite `PRAGMA user_version=3`。计数器由 URL 和结果表派生。

1. `extract_rules.config_json` 保存统一采集规则。运行启动时将完整规则写入快照。
2. `tasks`：可复用任务定义、策略、限制、规则引用。
3. `task_runs`：不可变配置快照（`config_json`），运行状态、结束原因、起止时间；一个任务多次执行形成多个run。
4. `crawl_urls`：同run的待爬前沿、深度、父URL、请求重试次数、访问状态、最终URL信息。
5. `records` 保存文章和自定义结果。每条记录包含来源、类型、页内序号和 JSON 字段，`(run_id, url_id, record_index)` 唯一。快速文章模式每页最多一条。
6. `pdf_links`：每个来源URL发现的PDF链接（不自动下载）。
7. `run_logs`：可按运行/URL关联的结构化事件日志。

### 4.1 关键数据约束

- `UNIQUE(run_id, normalized_url)`：同一次运行内URL去重；跨run允许重新抓取。
- `UNIQUE(run_id, discovery_order)`：保留可重复的发现顺序，BFS取最小、DFS取最大；DFS入队时同级链接逆序插入，使左侧链接优先。
- `UNIQUE INDEX uq_global_active_run ON task_runs((1)) WHERE status IN (...)`：**全局同一时间最多一个活动run**，同时在TaskService校验并避免UI误操作。
- `crawl_urls UNIQUE(run_id,id)` + 各子表复合外键 `(run_id,url_id) -> (run_id,id)`：防止文章、PDF、日志错误地关联到另一个run的URL。父URL也使用复合外键，防止跨run的“父页面”。
- `normalized_final_url`仅作为重定向追踪信息，不施加额外内容去重唯一约束。P0只保证请求的规范化URL去重；两个不同请求URL指向同一最终URL时允许分别记录，避免特殊状态分支。
- 删除 `extract_rules` 时，`tasks.rule_id` 置NULL；已运行的 `task_runs.config_json` 仍保留当时的规则快照。运行中的任务不得编辑或删除。
- 仅允许通过服务层修改 `task_runs.status`，以 `UPDATE ... WHERE status=?` 对比更新，检查合法状态转移。数据库 `CHECK` 保证状态值和终态时间/原因，不保证全部状态迁移规则。
- **无单独“删除URL记录”按钮**；URL记录只随整个run/task删除；运行历史及日志级联清理时需用户二次确认。
- 保存HTML结果、PDF链接、发现的子URL、URL最终状态必须在**同一事务**内完成，提交后才发UI事件。
- `FETCHED` 表示 HTTP 获取和 HTML 处理成功。页面收录条件未命中或没有提取到数据时，访问仍为成功。提取记录数从 `records` 单独统计。

### V1.4-B3 可视化规则设计器

自定义采集可通过独立窗口配置现有 ExtractionRules，确认后只回填任务表单的规则。规则预览与设计器共用受控下载及互斥入口，设计器在原始正文验证规则。WebEngine 只加载进程内静态快照，使用独立无痕配置及隔离选取脚本。浏览器结构修正导致映射不可靠时，禁用对应元素的选取。运行及历史快照仍通过现有任务服务保存。

### V1.4-C 验收期间的展示调整

任务操作列按控件布局及表格内边距分配空间。设计器用同一个提取与诊断结果显示字段统计、样例和链接，记录全文复用数据中心详情。日志显示可读名称并能查看原码与完整内容。关系树的同级节点按网址作视觉排序，继续使用既有发现编号、访问编号和调度器。

### V1.3-A 规则与迁移

- `fields` 是有序的自定义字段列表。字段含唯一 `name`、`selector` 和可选 `attribute`。缺少属性配置时提取文本。列表为空时使用快速文章模式，保留原元数据和 CSS 覆盖方式。
- `record_selector` 为自定义字段提供重复容器，按 DOM 顺序生成记录。留空时在整页提取一条。字段未匹配保存为 null，全部为空的候选不保存。
- `page_selector` 只控制数据收录。`link_selector` 则限制候选链接元素，对 HTML 子链接与 PDF 发现均生效。留空时沿用默认链接提取。链接仍进入既有规范化、范围、去重和网络策略。
- `python -m database.migrate <v2 文件> <新 v3 文件>` 先通过 SQLite Backup API 复制，再在副本的一个事务中迁移规则和文章。旧文章保留主键、来源、字段和时间，其他表及运行快照保留原值。迁移提交前检查外键和数据库完整性。应用启动时对版本不符的旧库提示迁移。

### 4.2 计数器与额度的精确定义

所有统计**从crawl_urls表查询**（而不是多个可漂移的计数列）；无记录的 `SUM` 查询结果应经 `COALESCE` 转为0：

| 名称 | 计算口径 | 显示词语 |
|---|---|---|
| 已发现 | 当前run所有crawl_urls行数（包含种子URL） | 发现URL |
| 已尝试 | `attempt_count > 0` 的不同URL行数 | 已尝试页面 |
| 已成功 | `status = FETCHED` 的行数 | 已处理成功 |
| 已失败 | `status = FAILED` 的行数 | 抓取失败 |
| 已跳过 | `status = SKIPPED` 的行数 | 跳过 |
| 待处理 | `status = QUEUED` 的行数 | 等待处理 |
| 正在处理 | `status = FETCHING` 的行数 | 正在抓取 |
| 数据记录 | records 表中当前 run 的行数 | 文章及自定义结果 |

`attempt_count`在**发送每一次网络请求前**写入（robots.txt请求除外）；同一URL的重试增加attempt_count，但“已尝试页面”最多加1。`max_pages`约束的是不同URL首次发起页面请求的数量；robots.txt、重试、只记录的PDF链接不占此额度。到达上限，run以COMPLETED + MAX_PAGES结束，QUEUED可大于0；UI显示“已达到数量上限”，不得显示“全部网页已完成”。

### 4.3 状态转换

| 当前状态 | 允许下一状态 | 事件 |
|---|---|---|
| PENDING | RUNNING / STOPPED / FAILED / INTERRUPTED | 启动、启动前取消、初始化失败、上次崩溃 |
| RUNNING | STOPPING / COMPLETED / FAILED / INTERRUPTED | 请求停止、自然结束、致命错误、异常退出 |
| STOPPING | STOPPED / FAILED / INTERRUPTED | 停止完成、致命错误、异常退出 |
| STOPPED / COMPLETED / FAILED / INTERRUPTED | 无 | 终态；重跑新建run |

PENDING→STOPPED必须记录 `CANCELLED_BEFORE_START`；RUNNING→STOPPING→STOPPED记录 `USER_STOP`；自然耗尽→`QUEUE_EMPTY`；达到额度→`MAX_PAGES`；致命错误→`FATAL_ERROR`；程序重启恢复旧活动run→`STARTUP_INTERRUPTION`。终态必须有 `ended_at`；不准遗留“永远运行中”的历史记录。

URL状态：QUEUED→FETCHING→FETCHED/FAILED/SKIPPED，也允许 QUEUED→SKIPPED（预检禁止、达到规则限制）以及被停止的FETCHING→SKIPPED(STOP_REQUESTED)。启动时如有被异常遗留的FETCHING，在对应run标记INTERRUPTED时标记SKIPPED(INTERRUPTED)。

### 4.4 稳定的事务边界

- `start_run`：检查全局活动run、读取配置与规则快照、插入PENDING、种子URL入队，同一个事务提交。
- `claim_next`：原子选择待处理URL并改为FETCHING，按BFS/DFS确定顺序。
- `note_attempt_start`：发请求前原子增加 `attempt_count`，开始时间只写一次。
- `commit_page`：一次事务处理URL结果、可选article、PDF链接、新子URL、状态及错误码；若写入失败整个事务回滚，不发成功事件。
- `finish_run`：CAS状态转移、写入结束原因/时间；若崩溃启动时批量修复遗留活动run。
- 禁止在HTTP请求过程中一直持有SQLite写事务，以免锁住UI查询。

## 5. 核心业务接口

接口声明见 `interfaces.py`，只提供Protocol / dataclass / Enum类型约定，不包含具体实现。

**TaskService**：`create_task(draft)`、`get_task`、`list_tasks`、`update_task`、`delete_task`、`start_task`、`request_stop`、`get_run`、`list_runs`。新建使用无ID的`TaskDraft`，保存后才产生ID；运行使用`TaskSnapshot`冻结配置和提取规则。

**ResultService** 提供 `list_records` 和 `export_records_csv`，按运行分页或搜索字段值，CSV 列序取自运行快照。原 `list_articles` 和 `export_csv` 继续提供文章标题搜索、日期筛选与排序。两种 CSV 共用 UTF-8 BOM、公式防护和原子写入机制。

**RuleService**：P0提供创建/编辑可选CSS规则和离线语法校验，与任务编辑框集成；P1再增加独立规则列表、HTML预览与联网试提取。联网试提取必须复用正式任务的Robots与安全检查。

**FrontierStore**：`enqueue_many`、`claim_next`、`note_attempt_start`；预检跳过及其他终态均由`RunRepository.commit_page`统一写入，保证状态与日志/结果一致。

**CrawlerEngine**：`execute(run_id, snapshot, dependencies, emit, stop_token)`；网络与DB都通过依赖注入，方便本地fixture测试；核心层不能 import PySide6。

**RobotsPolicy**：读取缓存的站点规则、以URL和User-Agent返回允许状态/理由及可适用的请求间隔；检查失败默认拒绝。

**Downloader**：一次有大小上限的请求，不自动跟随重定向；外部单独负责robots、重试、DNS/IP安全与限速，避免模块职责混淆。

**HtmlExtractor** 接收下载器解码后的响应正文、最终 URL 和规则快照，统一输出 `ExtractionResult`，包含记录、HTML 链接、PDF 链接、匹配计数和警告。保留无法解析的原始时间文本。

**RunRepository**：`create_run_with_seed`、`transition`、`commit_page`、`append_log`、`stats`、`recover_interrupted`，保证跨表操作原子性。

### 5.1 错误分类（必须统一）

| 错误 | URL处理 | 是否重试 | 日志码 |
|---|---|---|---|
| Robots禁止 | SKIPPED | 否 | ROBOTS_DENIED |
| IP/范围拒绝 | SKIPPED | 否 | SCOPE_OR_IP_BLOCKED |
| 404/大多数4xx | FAILED | 否 | HTTP_CLIENT_ERROR |
| 429/503 | FAILED若最终失败 | 有限退避 + Retry-After | RATE_LIMITED / HTTP_SERVER_ERROR |
| 超时/连接失败 | FAILED若最终失败 | 有限重试 | REQUEST_TIMEOUT / CONNECTION_ERROR |
| HTML无目标字段 | FETCHED | 否 | METADATA_MISSING（WARNING） |
| HTML解析发生不可恢复异常 | FAILED | 无条件不得无限重试 | PARSE_ERROR |
| 响应过大/不是HTML | SKIPPED | 否 | BODY_TOO_LARGE / UNSUPPORTED_CONTENT |
| 用户停止 | URL按实际阶段处理 | 不继续发新请求 | STOP_REQUESTED |

## 6. 可重复的验收体系

- 所有验收用例统一列于 `ACCEPTANCE.md`，每条包含编号、优先级、操作、预期结果和证据。
- `tests/test_schema.py` 只验证数据库设计的关系与约束，不能证明GUI/网络爬虫已工作。每个工作流有真实的可观察验收结果；自动化用例可以合并出具测试报告，不必给每条SQL约束单独截图。
- P0正式验收需 **全部P0用例通过**；P1不影响P0的基础合格判断。
- 本地HTTP fixture应具备：层级链接图、重复URL、Robots禁止页、PDF链接、完整与不完整元数据、404、429/503、302重定向、超时、过大响应、动态渲染提示页。
- BFS/DFS使用完全一致的固定网页图、最大深度、请求间隔、页面预算和缓存条件；记录访问顺序和限制额度下的覆盖差异，而非预设某算法“必然更快”。
- 爬虫验收以本地/授权站点为主要数据来源，现场演示必须可离线复现本地fixture。Windows独立打包需额外验证：数据库可写路径、日志、依赖打包、程序重新打开后历史数据保留。
- 测试报告要保存运行命令、实际输出、时间、截图和失败项；不得把“设计预期”写成“已经通过”。

## 6.1 简洁性与根因修复原则

- 每条业务规则只有**一个明确的拥有者**：URL范围/地址安全归 `UrlPolicy/UrlSafetyGuard`，Robots归 `RobotsPolicy`，任务流转归 `TaskService/RunRepository`，字段提取归 `HtmlExtractor`，数据显示只读仓储结果。
- 出现错误先写出**最小复现**，定位根因，修改拥有该逻辑的模块，增加对应回归测试，并清理旧的临时分支。禁止以新配置开关、特殊URL白名单、重复校验或泛化 `except Exception: pass` 来掩盖错误。
- **分层保护不等于重复规则**：用户界面负责提前提醒、业务层负责流程、数据库负责不可破坏的约束，但同一判定的最终真相只在一个模块中定义。
- 如需新增状态、表、模块或大规模规则，先说明当前结构为何无法解决及替代方案；优先小范围重构，不通过堆叠补丁增加技术债。

## 7. 工程路线与里程碑

1. M0：确认Python可用；冻结V1.2；创建Git版本和项目目录。
2. M1：数据库初始化/仓储/约束测试通过，任务CRUD与状态机完成。
3. M2：URL策略、BFS/DFS、Robots、安全与HTTP组件在fixture上通过测试。
4. M3：核心引擎贯通，能够独立运行真实HTTP采集并保存数据；运行失败可诊断。
5. M4：GUI与后台线程集成，任务创建—执行—停止—查看—导出闭环可操作。
6. M5：P0验收通过、Windows打包验证、报告实验数据和截图完成；时间允许再开发P1。

建议每天提交Git版本，保留可运行基线。不要让Codex第一轮并行实现全部模块。

## 8. 已知限制、未决条件与风险

- JS动态网站、验证码、登录保护不在P0；HTML源中没有的元数据不得伪造。
- `normalized_url`不保证识别内容相同的不同URL，`normalized_final_url`仅用于追踪，第一版不进行内容级去重。
- robots.txt 状态和新站点的约束需要实测；第三方服务器可随时变化。演示应使用可控的fixture。
- 安全防护需通过代码评审和动态验证；“设计写了安全检查”不代表已实现。
- 最终打包/真实GUI窗口未在本设计阶段完成，交由后续M4/M5验证。

## 9. 设计依据与外部技术参考

- RFC 9309 Robots Exclusion Protocol：https://www.rfc-editor.org/rfc/rfc9309.html
- SQLite 复合外键与唯一索引：https://www.sqlite.org/foreignkeys.html
- Python urllib.robotparser：https://docs.python.org/3.11/library/urllib.robotparser.html
- Qt6 QThread worker-object 模式：https://doc.qt.io/qt-6/qthread.html
