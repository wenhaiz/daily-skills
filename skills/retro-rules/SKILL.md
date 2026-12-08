---
name: retro-rules
description: 扫描最近 N 条会话（默认 30 条，建议 20～50 条），对照全局 Root AGENTS.md（~/.agents/AGENTS.md），提炼反复纠正但未沉淀的跨项目共性规则，清理过时或冗长旧规则，并检查 agy、Codex、Claude 三端挂载与字节预算。当用户要求「复盘规则」「进化 AGENTS.md」「沉淀通用规则」「清理过时规则」「看看最近哪些纠偏值得写进全局规则」时使用。
---

# Retro Rules（全局规则进化）

让全局 Root `AGENTS.md`（默认 `~/.agents/AGENTS.md`）保持高信噪比：只吸纳真正跨项目的通用规则，淘汰已经过时、冗长或与现状冲突的条款，并守住多工具挂载一致性与字节预算。

## 强制门槛（缺一不可）

1. **只提跨项目通用规则**：候选规则必须在至少 2 个不同任务/场景中体现复用价值。单项目目录结构、特定框架 API、特定业务表名或一次性任务偏好，一律过滤，只标明建议归属到对应项目级 `AGENTS.md` 或 skill，严禁塞进全局 Root `AGENTS.md`。
2. **检查各工具挂载链路与字节预算**：先运行脚本 `check-rules` 子命令，核验 `agy`（`~/.gemini/config/AGENTS.md` 及 `~/.gemini/GEMINI.md` 是否冲突）、`Codex`（`~/.codex/AGENTS.md`）与 `Claude`（`~/.claude/CLAUDE.md`）是否指向同一规范源，并评估当前各小节字节占用与总预算（健康 `< 10 KiB`，警戒 `10～16 KiB`，注意 Codex 全局与项目文档合并默认上限 32 KiB）。
3. **非重复原则**：如果某类错误在当前 `AGENTS.md` 中已有对应条款但 AI 仍未落实，不要重复新增同义规则，而是提出**强化原条款措辞**或改用工具/脚本/hook 硬拦截。
4. **只输出 diff 提案，确认后再改**：本 skill 默认全流程只读。严禁未经用户明确确认直接修改 `~/.agents/AGENTS.md`（或其真实目标文件）及任何挂载软链。

## 执行流程

说明：下文 `<skill_dir>/scripts/retro_sessions.py` 指本 skill 所在目录下的脚本（如 `~/.agents/skills/retro-rules/scripts/retro_sessions.py`、`~/.codex/skills/retro-rules/scripts/retro_sessions.py`、`~/.claude/skills/retro-rules/scripts/retro_sessions.py` 或仓库内路径）。脚本支持 `--source auto|agy|codex|claude|all`（默认 `auto` 自动匹配当前工具；需跨三端汇总时传 `--source all`）。

1. **体检规则基线**：
   - 运行 `python3 <skill_dir>/scripts/retro_sessions.py check-rules`。
   - 通读 `~/.agents/AGENTS.md` 全文，掌握现有规则结构、措辞风格与字节分布。
2. **扫描近期会话**：
   - 按用户要求条数或默认 `30` 条（范围建议 `20～50`）运行：
     `python3 <skill_dir>/scripts/retro_sessions.py extract --limit 30 --only-corrections`（跨三端时可加 `--source all`）
   - 对命中纠偏较多或含关键背景的会话，按 `session_id` 精读完整轮次（务必保持一致的 `--source`，加 `--session-ids <id...> --max-chars-per-turn 800`，agy 会话需要完整首轮时可加 `--resolve-full`）。
3. **双向对照分析**：
   - **增量与强化**：找出用户在近期会话中反复纠正、打断、补充边界或重复强调的行为规范，逐条过「跨项目通用性」与「可验证性」门槛。
   - **减量与淘汰**：逐节审视现有 `AGENTS.md`，找出已过时、重复啰嗦、空泛口号（如无法判断是否遵守的抽象描述）或与新工具能力冲突的旧规则，建议删除或合并压缩。
4. **生成提案与 Unified Diff**：
   - 每条新增/强化/淘汰提案必须附带具体会话链接（如 `[会话标题](conversation://<id>)` 或 `[会话标题](file:///...)`）和用户原话或现有条款行号作为证据。
   - 给出完整、可直接审阅的 `unified diff`（对照真实目标路径），并计算改动前后字节变化，确认预算可控。
   - 末尾明确询问用户确认（如「确认按以上 diff 修改 `<真实路径>` 吗？若只采纳部分条目请告知编号」），等待用户回复后再写文件。

## 输出结构

```markdown
## 1. 全局挂载与字节预算体检
- 规范源路径、三端（agy / Codex / Claude）挂载对齐情况、总字节与分节占用、异常或冲突提醒

## 2. 建议新增或强化的跨项目规则（附证据）
- [R1] 新增/强化：<一句话可执行规则>
  - 目标小节：`## <小节名>`
  - 跨项目证据：[会话A](<会话链接>)（Turn X 原话摘录）+ [会话B](<会话链接>)（Turn Y 原话摘录）
  - 预算影响：+X bytes

## 3. 建议精简或淘汰的旧规则
- [D1] 精简/删除：<原条款位置与摘要>
  - 原因：过时 / 重复 / 空泛不可验证 / 字节冗余
  - 预算影响：-X bytes

## 4. 已过滤的单项目/局部规则（不进入 Root）
- 列出被门槛拦下的候选规则及建议去向（某项目 `AGENTS.md` 或某个 `SKILL.md`）

## 5. Unified Diff 提案
- 标准 `diff -u` 补丁块，供用户确认后应用
```
