---
name: retro-task
description: 单任务结束且经历返工或超过 8 轮交互时使用。对照最终成品或代码改动与中间走过的弯路，量化多走的轮数和缺失的前置决策点，并生成一版可直接复制的「理想开场提示词」。当用户说「重来一次怎么说」「复盘刚才的提示词」「为什么这次绕了弯路」「怎么一轮说清楚」「总结一下这次任务的开场词」时使用。
---

# Retro Task（单任务重来一次怎么说）

把一次「多轮拉扯才交付的任务」压缩成可复用的下一次开场模版：算清弯路成本、找出开场漏掉的决策点，并给出一版站在开场视角、真实可执行的理想提示词。

## 适用场景

- 当前单任务刚刚收尾，且满足任一条件：用户交互超过 **8 轮**，或过程中出现明显方向纠偏、推翻重做、遗漏约束导致的返工。
- 默认复盘当前会话；如果用户指定了其他历史会话 ID（`agy` / `Codex` / `Claude Code`），可优先借助本机已安装的 `retro-me` 或 `retro-rules` 目录下的 `scripts/retro_sessions.py extract --source <agy|codex|claude> --session-ids <id> --max-chars-per-turn 0 --resolve-full` 提取，或按对应工具本地日志只读读取：
  - **agy**：`~/.gemini/antigravity-cli/brain/<id>/.system_generated/logs/transcript.jsonl`（剥离 `<USER_REQUEST>` / `<ADDITIONAL_METADATA>` 标签；若 `USER_INPUT` 的 `truncated_fields` 含 `"content"`，改读同目录 `transcript_full.jsonl` 对应 `step_index`）。
  - **Codex**：只读查询 `~/.codex/thread_history_1.sqlite`（`thread_items` 中 `item_type = 'userMessage'`），或读取对应 `rollout-*.jsonl` / `.jsonl.zst` 的新版 `event_msg` (`payload.type = "item_completed"`, `item.type = "UserMessage"`) 与旧版 `event_msg` (`payload.type = "user_message"`)。
  - **Claude Code**：读取 `~/.claude/projects/**/<id>.jsonl`（跳过 `subagents/` 与 `agent-*.jsonl`），仅取 `type == "user"`、非 `isMeta`/`isSidechain`、非 `tool_result` 块且非 `<task-notification>`/`<command-name>` 等系统标签的消息。

## 核心原则（严禁事后诸葛亮）

1. **只保留「开场当时就能知道或能提出」的信息**：
   - 绝不能把执行中途才发现的内部文件行号、具体变量名或隐藏 bug 根因硬塞进「理想开场提示词」里。
   - 对于开场时不可能知道的未知数，在理想开场提示词中转化为**前置探测动作**（例如：「先只读排查 X 的真实数据结构并汇报边界，确认后再开始修改」）。
2. **诚实区分两类轮次**：
   - **可消除的弯路**：开场本可以明确的目标、边界、非目标、约束、验证方式或交付格式未说清，导致后续纠偏。
   - **合理的探索轮**：在真实需求逐步看清后才产生的合理调整，不强行压缩为 1 轮。

## 执行流程

1. **锁定最终成品与生效约束**：
   - 从当前对话及只读检查（如适用：`git status`、`git diff --stat`）确认这次最终交付了什么、真正生效的硬约束和验收标准是什么。
2. **还原时间线与量化弯路**：
   - 统计实际用户总轮数，标出关键拐点轮次（哪一轮改变了方向、哪一轮补充了原本应该前置的规则或范围）。
   - 计算：`实际轮数` vs `估算理想轮数` vs `可节省轮数`。
3. **提炼缺失的前置决策点（按多耗轮数降序）**：
   - 每条写清：缺失了什么决策点、在第几轮暴露、直接导致多耗了几轮。
4. **重写「理想开场提示词」**：
   - 独立代码块输出，**可直接复制使用**。
   - 要素完整但不冗长：任务目标、范围与非目标、关键硬约束（环境/规范/只读或副作用边界）、验收标准、分步或确认节奏。
5. **沉淀 1～2 条开场 10 秒自检清单**：
   - 针对同类任务，给出下一次敲回车前只需 10 秒就能核对的检查点。

## 输出格式

````markdown
## 1. 终态与弯路量化
- 最终交付物：<一句话概括>
- 轮数账单：实际 `X` 轮｜合理探索 `Y` 轮｜可节省弯路 `Z` 轮（理想约 `X-Z` 轮）
- 关键拐点：Turn A（发生了什么）-> Turn B（发生了什么）

## 2. 缺失的前置决策点（按浪费轮数排序）
1. **<决策点名称>**（第 X 轮暴露，多耗约 N 轮）：开场未明确什么，导致 AI 做了什么错误假设。

## 3. 理想开场提示词（可直接复制）
```text
...
```

## 4. 同类任务开场 10 秒自检
- [ ] ...
- [ ] ...
````
