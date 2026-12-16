# SpiderLab v1.5.0 · 源码版

SpiderLab 是一个 Windows 桌面静态网页采集工具。本版提供在网页快照上点选 CSS 字段、追踪实际访问顺序和将本地结果导出为 CSV 的完整流程。

- 支持快速文章采集、自定义字段及属性、单页多记录与分页规则。
- 可视化规则设计器提供匹配高亮、重复容器推荐及结构化验证。
- 支持 BFS / DFS、运行日志、停止与历史查询，访问分析可比较运行和回放请求顺序。
- 使用本地 SQLite，支持动态列、CSV 导出以及备份并升级 v2 数据库。

## 获取和运行

在本 Release 中使用 GitHub 提供的 **Source code (zip)** 或 **Source code (tar.gz)**。源码运行需要 Python 3.11，Windows x64 上可按 README 安装依赖并运行 `python -m ui`。本版仅提供源码。Windows 免安装候选包已通过本机验收，第三方组件的分发条件仍待确认，未作为附件提供。 [源码运行与构建](https://github.com/fanqie612/SpiderLab/blob/v1.5.0/README.md)

## 实测与限制

- 源码沿用 106 项回归通过记录。与本标签运行代码和构建配置一致的 Windows 候选包已在 Windows 11 x64、150% 缩放下验证中文路径、原生拼音、规则设计器、多页采集、CSV、BFS / DFS 对比、重启及数据库持久化。
- Windows 候选 EXE 未签名。干净 Windows、无参数首启及候选包 100% 缩放待验收。
- 采集面向公开静态 HTML。动态渲染、登录与验证码不在当前能力范围。请遵守站点的 Robots、访问条款和内容使用许可。 [验收记录](https://github.com/fanqie612/SpiderLab/blob/v1.5.0/VALIDATION.txt)

原创代码采用 MIT License。第三方组件沿用各自许可。 [MIT License](https://github.com/fanqie612/SpiderLab/blob/v1.5.0/LICENSE) · [第三方组件声明](https://github.com/fanqie612/SpiderLab/blob/v1.5.0/release/THIRD_PARTY.txt)
