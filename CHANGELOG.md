# Changelog
## retro-project 1.0.0 - 2026-12-21

- 新增 `retro-project`：扫描当前项目近期会话（默认 30 条），以严格复现（≥ 2 条不同会话）与现代码核实为门槛，将项目级工程约束与业务/架构稳定事实双层分流到项目 `AGENTS.md` 与项目文档，淘汰过时条款并先输出 `unified diff` 提案。
- 扩展共享脚本 `scripts/retro_sessions.py`：新增 `check-project` 子命令（检查项目根 `AGENTS.md` / `CLAUDE.md` 一致性与全局 + 项目 32 KiB 合并字节预算）以及 `extract` / `stats` 的 `--project-root` 路径边界过滤。

## retro-task 1.1.0 - 2026-12-08

- 输出新增「本次真实输入回顾」章节（最初提示词原文 + 后续逐轮用户输入及极简性质标签），紧邻「理想开场提示词」呈现以便直观对比。
- 明确用户原话忠实还原原则（不润色、排除触发复盘的最后一轮、仅对大段粘贴物做省略标注、敏感信息脱敏）及上下文压缩时只读本地会话日志补齐的兜底策略。

## retro-rules / retro-me / retro-task 1.0.0 - 2026-12-08

- 新增 `retro-rules`：扫描近期会话提炼跨项目共性规则，清理过时或冗长旧条款，检查 agy / Codex / Claude 三端挂载与字节预算，并先输出 diff 提案。
- 新增 `retro-me`：先跑定量统计（轮数分布、确认回复与实质短指令拆分、纠偏信号与返工主题），再结合原话证据做严格个人协作诊断并支持轻量历史账本闭环。
- 新增 `retro-task`：在单任务返工或超 8 轮结束时量化弯路轮数与缺失前置决策点，生成无事后诸葛亮的理想开场提示词。
- 新增共享脚本 `scripts/retro_sessions.py`，统一提供 `agy`、`Codex`（SQLite + `.jsonl`/`.jsonl.zst` rollout）与 `Claude Code`（`~/.claude/projects/`）三端会话提取、定量统计、跨端合并（`--source all`）及规则挂载体检。

## simplicity-review 1.0.0 - 2026-09-07

- 新增需求评审 skill：评审需求文档、PRD 或功能方案，主动挑战过度设计并提出有依据的反对意见。
- 输出包含产品意图确认、按严重程度排序的反对意见、第一批最小集和可延期清单。
- 附过度设计信号清单，覆盖边缘场景规则、第一批全要、特例叠加、与核心原则冲突等常见模式。


## 未发布

- 将 `simplicity-review` 迁移至工作侧 `grimoire` 仓库。

- `scripts/install.py` 与 `scripts/install-remote.sh` 新增 `--platform agy|agents`（安装到 `~/.agents/skills/`），远程安装改用 `cp -RL` 以解引用共享脚本的相对符号链接。

- 新增每页右下角浅色文字水印，可自定义文字、不透明度和字号，随样式自动保存。

- 封面高亮默认加粗至 30 px，样式菜单新增独立粗细滑块，随尺寸配置自动保存。

- Markdown 分页支持独立一行的三个及以上横线，兼容 `------` 和 `- - -`。

- Markdown 来源改用 macOS 系统文件选择窗口，无需手填路径，取消选择保留当前文件。

- 修复 Markdown 实时同步时修改标题或同名页正文导致高亮范围丢失的问题，并保存迁移后的设置。

## social-image-studio 1.0.0 - 2026-10-01

- 新增 Markdown 实时预览模式，保存源文件后自动同步，兼容二级标题分页、Obsidian 本地图片和参考资料；网页仅调整样式与导出。

- 新增本地社交图片工作台，支持封面、正文、拖动页面排序、浏览器草稿保存和 JSON 导入导出。
- 支持 1242 × 1656 与 1280 × 2124 两种尺寸，各保存一套样式；全局悬浮菜单可调整标题与正文字号、行距、字间距、边距和强调色。
- 使用苹方标题和正文，封面内容块居中、文字左对齐，灰色副标题支持多行；正文支持无标题续页和简单 Markdown 列表。
- 支持标题指定文字的手绘下划线，文字位于划线上层；跨行或未匹配时显示橙色提示。
- 正文支持本地图片插入、宽度调整、圆角、阴影和浅灰色说明；底部说明与参考资料支持多行。
- 预览和 PNG 导出共用 Canvas 渲染，溢出时阻止导出；全部页面可导出带时间的 ZIP。
- 本地服务禁用静态缓存及普通访问日志，初始化请求设置超时；浏览器刷新偶发卡住仍未确认根因。

## image-compress 1.0.0 - 2026-07-28

- 迁入 PNG 图片压缩 skill，默认使用 `oxipng -o 4` 进行无损优化。
- 支持用户明确允许后的 `pngquant` 轻度有损 fallback，并通过缓存跳过未修改的历史图片。

## project-docs-manager 1.2.0 - 2026-07-28

- 将 Plan 定义为自包含、持续更新、以可观察结果为目标的活文档，并区分普通 Plan 与完整 ExecPlan。
- 增加项目侧 `PLANS.md` 合同和 Plan 模板，覆盖生成、实施、验证、收口和归档流程。
- 增加 v3 迁移合同及 manifest 路径检查，保留已有历史 Plan 并在恢复活动 Plan 时增量升级。

## refine-code 1.0.0 - 2026-07-28

- 新增基于证据的代码改进工作流，覆盖可靠性、可扩展性、可维护性以及行为契约保护。

## ios-swiftui-ui-quality 1.0.0 - 2026-07-25

- 新增 SwiftUI 专属 UI 质量工作流，覆盖 Preview、Dynamic Type、VoiceOver、Reduce Motion、模拟器/真机画面检查与稳定 UI Test。

## ui-quality-workflow 1.0.0 - 2026-07-25

- 新增通用 UI 质量工作流，覆盖设计契约、状态和无障碍检查、真实画面证据与残余风险记录。

## release-readiness-review 1.0.0 - 2026-07-25

- 新增跨平台发版门禁，提供风险清单、结构化报告和 GO/NO-GO/waiver 决策规则。

## product-team-facilitation 1.0.0 - 2026-07-25

- 新增跨职能产品决策主持流程，按需引入产品、技术、数据、增长和运营角色。

## project-docs-manager 1.1.0 - 2026-07-16

- 新增 Plan 归档契约：明确完成的 Plan 移到 `<plans>/archived/`。
- 初始化时创建归档目录入口，并在 manifest 中单独记录归档路径。
- 增加 v2 迁移说明，要求归档后同步更新仓库内引用。

## project-docs-manager 1.0.0 - 2026-07-16

- 建立 Ideas、Plans、ProductFact、Changelog 文档生命周期。
- 支持现有文档审计、安全初始化和契约版本迁移。
- 提供通用文档模板和 ProductFact freshness 检查。
