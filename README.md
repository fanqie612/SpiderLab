# SpiderLab

SpiderLab 是一款本地 Windows 网页采集工具。它适合采集公开目录、图书列表、名言和文章元数据，也可用来观察 BFS 与 DFS 的实际访问差异。可从网页快照点选字段，验证一页会保存哪些记录，再启动正式采集，最后导出 CSV。

**English** · SpiderLab is a Windows desktop scraper for public, static HTML. Build CSS extraction rules from a visual snapshot, preview records, run BFS or DFS crawls, and inspect or export results stored in local SQLite.

[可视化规则指南](VISUAL_GUIDE.md) · [验收记录](VALIDATION.txt) · [v1.5.0 发布说明](release/GITHUB_RELEASE_NOTES.md)

![Windows 实拍：可视化规则设计器的网页快照、字段统计和结构化结果](evidence/v1.4-c/validation.png)

<details>
<summary>更多 Windows 实拍：任务管理、规则编辑、数据中心和 BFS / DFS 对比</summary>

**任务管理**

![任务列表与启动、历史、编辑、删除操作](evidence/v1.4-c/tasks-after-100-normal.png)

**可视化选取与规则编辑**

![静态网页快照中的元素高亮与右侧规则编辑区](evidence/v1.4-c/designer.png)

**数据中心**

![数据中心按历史配置展示自定义采集结果](evidence/v1.4-b3/local-data.png)

**访问顺序对比**

![六页本地实验的 BFS 和 DFS 统计与访问顺序](evidence/v1.4-c/analysis-comparison.png)

</details>

## 核心功能

- **两种采集方式**　快速模式读取页面元数据，自定义模式支持 CSS 字段、属性提取、重复记录容器、页面收录条件和链接发现。可手动编辑、载入模板或从静态网页快照点选元素。
- **先验证，再采集**　设计器展示候选选择器、匹配高亮、容器与记录数量、字段缺失和歧义、预览行及分页目标。预览与正式采集共用提取器。
- **运行可追溯**　支持 BFS / DFS、深度和页面上限、停止、实时日志、历史详情。访问分析按实际页面请求事件回放，可比较两次运行的顺序和统计。
- **本地结果管理**　SQLite 保存任务、运行快照和结果。数据中心按历史快照展示列，支持筛选、分页、全文和 PDF 链接。CSV 使用 UTF-8 BOM 并防护电子表格公式注入。

## v1.5.0 下载与 Windows x64 构建

[GitHub v1.5.0 Release](https://github.com/fanqie612/SpiderLab/releases/tag/v1.5.0) 提供源码归档。Windows x64 免安装候选包已通过本机验收，第三方分发条件仍待确认，本版本仅提供源码。

取得通过分发审核的程序 ZIP 后，可对照同名 `.zip.sha256` 核对摘要。完整解压后双击 `SpiderLab.exe`。移动程序时请保留相邻的 `_internal`。程序自带 Python 和 Qt WebEngine。数据库位于当前 Windows 用户的应用数据目录或既有自选路径，实际位置可在「基础设置」查看。启动检测到 v2 时可备份并升级到独立 v3 副本。

```powershell
Get-FileHash .\SpiderLab-1.5.0-windows-x64.zip -Algorithm SHA256
```

## 从源码运行与构建

使用 Windows x64 和 Python 3.11。`requirements-visual.txt` 包含桌面程序及可视化设计器依赖。仅需手动配置和常规采集时可安装 `requirements.txt`。

```powershell
py -3.11 -m venv .venv
$py = '.\.venv\Scripts\python.exe'
& $py -m pip install -r requirements-visual.txt
& $py -m ui
```

离线复现时，在一个终端运行 `& $py tests\http_fixture.py`，在另一个终端运行 `& .\.venv\Scripts\python.exe -m ui --local-demo --db .\gui-demo.sqlite3`，将测试站输出的起始 URL 填入任务表单。测试与构建命令从仓库根目录执行。第二条命令组使用独立环境和全新的构建目录。

```powershell
& $py -X utf8 -m unittest discover -s tests -q
& $py -m pip check
```

```powershell
py -3.11 -m venv .runtime/v15-build-env
$buildPy = '.\.runtime\v15-build-env\Scripts\python.exe'
& $buildPy -m pip install -r requirements-windows-build.txt
& $buildPy -m pip check
& $buildPy -X utf8 release/build_windows.py .runtime/v15/build
& $buildPy -X utf8 release/export_zip.py .runtime/v15/build/dist/SpiderLab .runtime/v15/release
```

归档脚本在本地生成 Windows ZIP 与校验文件。运行流程、测试站、SQL 迁移与构建记录可参阅 [界面流程](UI_FLOW.md)、[设计基准](DESIGN.md) 和 [验收记录](VALIDATION.txt)。

## 架构

```mermaid
flowchart LR
    UI[PySide6 桌面界面] --> S[任务、采集与结果服务]
    UI --> V[Qt WebEngine 静态快照]
    S --> C[Python 采集核心]
    C --> H[Requests 与 BeautifulSoup / SoupSieve]
    S --> D[SQLite 仓储]
    C --> D
```

桌面层使用 `QObject` 和 `QThread` 执行网络访问和查询。采集核心独立于 Qt，处理 URL 范围、Robots、限速、HTTP 和提取。仓储以事务保存页面状态、子链接和结果，按运行隔离历史数据。WebEngine 只在设计器呈现受控的静态快照，同一快照内的选择、匹配和验证复用已下载的 HTML。网页脚本和外部资源加载、导航与下载受隔离策略限制。

## 实测结果

| 场景 | 已有验收结果 |
| --- | --- |
| Quotes to Scrape 公网人工验收 | 2 页、20 条，失败和跳过均为 0，耗时 6.641 秒。CSV 为 UTF-8 BOM，两个来源各 10 条。 |
| Books to Scrape 公网人工验收 | 成功抓取 10 页，数据中心正常显示，导出 CSV 已用 Excel 打开。 |
| V1.5 同站 BFS / DFS 本地实验 | BFS 为 `A–B–C–D–E–F`，DFS 为 `A–B–D–E–C–F`，均成功 6 页、保存 2 条文章及 1 条 PDF 链接。 |
| V1.5 Windows 包实跑 | 中文路径启动，自定义采集 2 页、6 条，CSV 与 SQLite 逐行核对一致。停止保留已提交结果，重启可查历史。 |

源码回归记录为 V1.4-C 的 106 项通过。V1.5 Windows 候选包另行完成成品验收与 `pip check`，包括 Windows 原生拼音输入。本次源码发布沿用上述结果。[试验过程](VALIDATION.txt) · [Windows 成品机器可读结果](evidence/v1.5/verification.json)

## 能力边界与合规

- 面向服务器直接返回的公开静态 HTML。依赖 JavaScript 渲染的正文、登录后内容、验证码和无限滚动不在当前能力范围。PDF 结果以链接形式展示。
- 本机 Windows 11 x64 实测覆盖 150% 缩放下的正常和窄窗口。当前 EXE 未签名。干净 Windows、无参数首次启动及发布包 100% 缩放待验证。
- 仅采集有权访问和使用的数据，遵守站点条款、`robots.txt` 和适用频率限制。转发或公开采集结果前，另行核对内容授权。练习可使用内置回环站点或公开练习站。 [Web Scraping Sandbox](https://toscrape.com/)

当前候选包的构建已排除 Qt Virtual Keyboard，保留 Windows 原生输入及 Qt WebEngine 依赖。正式发布仍需确认对应源码的提供方式和分发授权。 [Qt 官方许可说明](https://doc.qt.io/qt-6/licensing.html)

SpiderLab 原创代码采用 [MIT License](LICENSE)，版权所有者为 `fanqie612`。第三方组件的许可证和对应来源见 [发行组件声明](release/THIRD_PARTY.txt)。
