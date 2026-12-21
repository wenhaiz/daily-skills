---
name: retro-project
description: 扫描当前项目最近 N 条会话（默认 30 条，建议 20～50 条），对照项目 AGENTS.md 与现有项目文档，提炼反复出现的项目级工程约束与业务/架构稳定事实，清理过时或冗余条款，并检查项目 AGENTS.md / CLAUDE.md 一致性与合并字节预算。当用户要求「复盘项目规则」「把项目约束沉淀到项目文档」「更新项目 AGENTS.md」「提炼这个项目的避坑与约束」「retro-project」时使用。
---

# Retro Project（项目约束与文档沉淀）

让当前项目的 `AGENTS.md` 与项目文档保持高信噪比：从近期项目会话中提炼反复出现的项目专属约束与稳定事实，按双层分流落到正确位置，淘汰过时或冗长旧条款，并守住 `AGENTS.md` / `CLAUDE.md` 一致性与合并字节预算。

## 强制门槛（缺一不可）

1. **严格复现 + 现代码核实**：所有新增或强化候选条款必须在至少 **2 条不同会话** 中出现，且必须对照当前仓库代码、配置或现有文档核实仍然有效。单次偶发要求或已被代码重构推翻的旧结论一律过滤。
2. **双层分流 + 跨项目隔离**：
   - **项目根 `AGENTS.md`**：只收本项目的 AI 协作与工程约束（构建/发版命令、目录与命名约定、测试验收红线、工具/环境限制、模块修改边界等）。
   - **项目现有文档**（如 `docs/ProductFact/`、`docs/` 等，由 Agent 结合仓库实际文档结构选择落点）：收稳定的业务规则、领域约束、接口边界、状态流转与架构决策。
   - **跨项目通用规则**：不写入项目文档，在报告中单列并建议交由 `retro-rules` 沉淀至全局 `~/.agents/AGENTS.md`。
3. **项目基线体检**：先运行脚本 `check-project` 子命令，核验项目根 `AGENTS.md` 分节与总字节占用、全局 + 项目合并字节预算（对照 Codex 32 KiB 上限），以及 `CLAUDE.md`（若存在）是否通过软链或单行 `@AGENTS.md` 与 `AGENTS.md` 对齐（缺 `CLAUDE.md` 不算异常）。
4. **非重复与减量淘汰**：如果某类约束在项目 `AGENTS.md` 或现有文档中已有条款但 AI 仍未落实，不要重复新增同义条款，而是提出**强化原条款措辞**或改用脚本/lint/hook 硬拦截；同时审视现有条款，识别过时、与现状冲突或冗长内容并建议删除或压缩。
5. **只读出 diff，确认后再改**：本 skill 默认全流程只读。严禁未经用户明确确认直接修改或新建任何项目文件。若项目缺少 `AGENTS.md` 或目标文档，可在提案中给出拟新建文件的 diff，但不擅自初始化整套文档目录（需要完整文档体系时建议交给 `project-docs-manager`）。

## 执行流程

说明：下文 `<skill_dir>/scripts/retro_sessions.py` 指本 skill 所在目录下的脚本（如 `~/.agents/skills/retro-project/scripts/retro_sessions.py`、`~/.codex/skills/retro-project/scripts/retro_sessions.py`、`~/.claude/skills/retro-project/scripts/retro_sessions.py` 或仓库内路径）。脚本支持 `--source auto|agy|codex|claude|all`（默认 `auto` 自动匹配当前工具；需跨三端汇总时传 `--source all`）。

1. **项目基线体检与文档盘点**：
   - 运行 `python3 <skill_dir>/scripts/retro_sessions.py check-project --project-root <repo_root>`。
   - 通读项目根 `AGENTS.md`（若存在）并快速浏览仓库已有文档目录（如 `docs/`、`README.md`、模块级 `AGENTS.md`），明确现有文档结构、措辞风格与潜在目标落点。
2. **扫描当前项目近期会话**：
   - 按用户要求条数或默认 `30` 条（范围建议 `20～50`）运行：
     `python3 <skill_dir>/scripts/retro_sessions.py extract --project-root <repo_root> --limit 30 --only-corrections`（跨三端时可加 `--source all`；若在 agy 下未自动带出 `ANTIGRAVITY_PROJECT_ID`，可显式补充 `--project-id <id>`）。
   - 对命中纠偏较多或含关键上下文的会话，按 `session_id` 精读完整轮次（务必保持一致的 `--source`，加 `--session-ids <id...> --max-chars-per-turn 800`，agy 会话需要完整首轮时可加 `--resolve-full`）。
3. **双向对照与代码核实**：
   - **增量与强化**：提炼用户在近期项目会话中反复纠正、补充边界或重复强调的项目约束与领域事实，逐条过「≥ 2 条不同会话复现」「现代码/文档核实有效」「双层归属判定」门槛。
   - **减量与淘汰**：逐节审视现有项目 `AGENTS.md` 及相关目标文档，找出已过时、与当前代码冲突、重复啰嗦或空泛不可验证的旧条款，建议删除或合并压缩。
4. **生成提案与 Unified Diff**：
   - 每条新增/强化/淘汰提案必须附带具体会话链接（如 `[会话标题](conversation://<id>)` 或 `[会话标题](file:///...)`）、用户原话（含 Turn 编号）以及现代码/现有文档核实依据。
   - 按目标文件分别给出完整、可直接审阅的 `unified diff`（若涉及新建文件使用 `--- /dev/null` 格式），并计算项目 `AGENTS.md` 改动前后的单文件及合并字节变化，确认预算可控。
   - 末尾明确询问用户确认（如「确认按以上 diff 更新对应项目文件吗？若只采纳部分条目请告知编号」），等待用户回复后再写文件。

## 输出结构

```markdown
## 1. 项目基线与合并字节预算体检
- 项目根路径、`AGENTS.md` 体积与分节占用、`CLAUDE.md` 对齐状态、全局 + 项目合并字节占用（对照 32 KiB 上限）与异常提醒

## 2. 建议写入/强化到项目 AGENTS.md 的工程约束（附证据）
- [P1] 新增/强化：<一句话可执行约束>
  - 目标小节：`## <小节名>`
  - 复现证据：[会话A](<会话链接>)（Turn X 原话摘录）+ [会话B](<会话链接>)（Turn Y 原话摘录）
  - 现代码核实：<验证过的代码/配置文件路径与现状>
  - 预算影响：+X bytes

## 3. 建议沉淀到项目文档的稳定事实（附证据）
- [F1] 新增/更新：<领域规则 / 架构边界 / 状态流转摘要>
  - 目标文件：`<相对路径>`（已有文件 / 拟新建）
  - 复现证据：[会话A](<会话链接>)（Turn X）+ [会话B](<会话链接>)（Turn Y）
  - 现代码核实：<验证过的代码路径与现状>

## 4. 建议精简或淘汰的旧条款
- [D1] 精简/删除：<目标文件与原条款摘要>
  - 原因：过时 / 与现代码冲突 / 重复 / 空泛不可验证 / 字节冗余
  - 预算影响：-X bytes（如涉及 `AGENTS.md`）

## 5. 已过滤的候选条目（不写入当前项目文档）
- 列出应归属全局 Root `AGENTS.md` 的跨项目规则（建议转 `retro-rules`），以及未达复现门槛或已失效的候选条目

## 6. Unified Diff 提案
- 按文件输出标准 `diff -u` 补丁块（含必要的新建文件 diff），供用户确认后应用
```
