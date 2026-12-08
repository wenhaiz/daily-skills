# 实施计划：新增 retro-rules、retro-me、retro-task 三个复盘类 Skill

## 1. 目标与范围
在 `/Users/wenhai/Code/Personal/daily-skills` 新增 3 个复盘类 skill，共享同一套会话读取与统计脚本，补齐安装脚本对 `~/.agents/skills/` 的平台支持，通过全部校验与真实只读冒烟测试，并将 3 个新 skill 以 `--mode symlink` 安装到 `~/.agents/skills/`。暂不执行 `git commit` 和打 tag。

## 2. 关键架构与规范
- **共享脚本单一事实源**：
  - 规范实现写在 `scripts/retro_sessions.py`（纯 Python 3 标准库，零外部依赖）。
  - `skills/retro-rules/scripts/retro_sessions.py` 与 `skills/retro-me/scripts/retro_sessions.py` 均为相对符号链接 `../../../scripts/retro_sessions.py`。
  - `scripts/install-remote.sh` 中将 `cp -R` 升级为 `cp -RL`，确保远程 tarball 安装也能解引用为独立文件。
- **校验硬约束（`scripts/validate.py`）**：
  - `SKILL.md` frontmatter 只支持单行 `key: value`。
  - `agents/openai.yaml` 必须严格为 4 行，`short_description` 长度在 25～64 字符之间，`default_prompt` 必须包含 `$<skill-name>`。
  - skill 目录内不能出现 `README.md`、`CHANGELOG.md`、`INSTALLATION_GUIDE.md`。
- **公共能力扩展口**：
  - 抽象 `SessionSourceAdapter` 协议，已落地 `AgySessionAdapter`（`ConversationService` + `brain` 降级）、`CodexSessionAdapter`（只读 `state_5.sqlite`/`thread_history_1.sqlite` + `.jsonl`/`.jsonl.zst` rollout 降级）与 `ClaudeSessionAdapter`（`~/.claude/projects/`），支持 `--source auto|agy|codex|claude|all`。

## 3. 交付文件清单
- `scripts/retro_sessions.py`
- `skills/retro-rules/SKILL.md`、`agents/openai.yaml`、`scripts/retro_sessions.py`（symlink）
- `skills/retro-me/SKILL.md`、`agents/openai.yaml`、`references/ledger-template.md`、`scripts/retro_sessions.py`（symlink）
- `skills/retro-task/SKILL.md`、`agents/openai.yaml`
- `scripts/install.py`、`scripts/install-remote.sh`、`skills.json`、`README.md`、`CHANGELOG.md`
- `tests/retro-sessions.py`

## 4. 验证方案
1. `python3 scripts/validate.py` 全部通过。
2. `python3 -m unittest tests/retro-sessions.py tests/social-image-studio-pagination.py` 全部通过。
3. 在仓库目录和已安装的 `~/.agents/skills/` 路径下分别对 `stats`、`extract`、`check-rules` 进行真实只读冒烟测试。
4. 独立只读 Subagent 进行代码与规范审查。
