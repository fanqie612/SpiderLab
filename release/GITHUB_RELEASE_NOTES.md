# SpiderLab v1.5.0 — Windows x64 免安装版

候选版本将任务管理、静态网页采集、可视化规则设计器和历史分析打包为 Windows 桌面程序。当前提供源码，Windows 安装包待完成分发审核。

## 功能

- 快速文章采集、自定义 CSS 字段与属性提取、分页链接发现和单页多记录采集。
- 网页快照点选、匹配高亮、重复容器推荐、结构化验证及规则回填。
- BFS / DFS、实时运行日志、停止与历史查询、发现关系树和实际访问顺序回放。
- 本地 SQLite、动态结果列、CSV 导出与 v2 备份升级到独立 v3 副本。

## 下载和启动

完成分发审核且 Release 发布后，在 **Assets** 中选取 `SpiderLab-1.5.0-windows-x64.zip` 及 `SpiderLab-1.5.0-windows-x64.zip.sha256`。可用 PowerShell `Get-FileHash .\SpiderLab-1.5.0-windows-x64.zip -Algorithm SHA256` 核对摘要。完整解压，双击 `SpiderLab.exe`，并保留相邻的 `_internal` 目录。程序自带 Python 和 Qt WebEngine。数据库使用当前用户的应用数据目录或先前选定的位置。

## 已验证与限制

- 本机 Windows 11 x64，从项目外中文路径运行。验证了 150% 缩放下的正常和窄窗口、两页自定义采集和 CSV、停止、BFS / DFS 回放、数据库备份升级、重启历史与 WebEngine 进程释放。
- EXE 未签名。干净 Windows、无参数首次启动及发布包 100% 缩放待验收。
- 采集和设计器使用静态 HTML。动态渲染、登录与验证码不在能力范围。请遵守站点的 Robots、访问条款及数据使用许可。

> 发布前核对附件与最终校验文件，确认公开范围和第三方分发条款后，删除本草稿提示再使用本说明。
