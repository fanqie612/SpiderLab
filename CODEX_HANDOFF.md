# Codex 接手开发协议 / SpiderLab V1.2

## 开始工作前（必须）

1. 首先阅读 `DESIGN.md`、`UI_FLOW.md`、`schema.sql`、`interfaces.py`、`ACCEPTANCE.md` 和 `CHANGELOG.md`。
2. 只使用V1.2文件作为最新设计；不要同时使用V1.1中旧schema/旧interface。
3. 确认Windows的Python版本（目标3.11）、pip、Git及是否有现成数据库；已有数据库先备份，不要直接覆盖。

## 分阶段交付（一次只做一个阶段）

- **M1** 仅做工程骨架、SQLite schema v2初始化、7表仓储操作、状态机服务层以及对应pytest/unittest测试。不得同时实现GUI或网络爬虫。
- **M2** 再实现URL规范化/安全防护、Robots、RateLimiter、Downloader、BFS/DFS、提取器；全部用本地fixture验收。
- **M3** 任务服务+CrawlerEngine，跑通命令行采集与原子提交、错误处理。
- **M4** 使用PySide6 worker-object+QThread接入UI，完成任务管理（含可选CSS字段输入）/运行监测/数据中心；不先做高级仪表盘。
- **M5** 完成P0全量测试、Windows打包、报告数据；有余力做P1。

## 架构与质量红线

- 核心层不依赖Qt；禁止跨线程共享sqlite3.Connection。
- 任何与URL相关的HTTP请求（含robots和重定向）必须受范围、安全与限速控制；对公网目标默认拒绝私有/环回等地址；仅测试fixture可显式放行loopback。
- robots解析不可关闭；错误处理fail closed；不要绕过验证码或登录；不要收集敏感凭据。
- GUI必须使用真实DB数据，禁止虚构的统计图或把模拟数据写成真实爬取结果。
- 遇到错误时先复现并定位根因，在负责该逻辑的原模块修正并补回归测试；不要堆特殊情况、增加第二套验证、用开关绕过问题。不能不经确认擅自更改schema和公共接口。
- 重要操作使用事务；服务层不允许修改活跃任务；终态不得缺结束原因和时间。
- 所有代码用Git提交；每完成阶段提供测试命令、实际输出、尚未通过的用例与下阶段建议。

## 可直接在Codex中发送的第一条指令

请严格按照当前仓库根目录下的项目中的 SpiderLab V1.2 设计文件执行第一阶段 M1。先阅读 `DESIGN.md`、`UI_FLOW.md`、`schema.sql`、`interfaces.py`、`ACCEPTANCE.md`。这是新数据库设计版本2；如已有旧数据库请备份，不要直接覆盖。检查Windows Python、Git环境后初始化项目目录与虚拟环境，实现SQLite数据库连接管理、七表初始化、任务CRUD、规则引用、运行快照、全局单活动run、状态转换、URL去重、复合外键约束与数据库仓储接口。编写并真实运行自动化测试，至少覆盖DB01–DB15和业务层合法/非法状态转换。不要做GUI、真实HTTP请求、BFS/DFS或AI功能。完成后给出文件清单、测试命令与原始摘要、尚未解决问题，并提交一次Git记录。不要宣称未执行的测试通过。
