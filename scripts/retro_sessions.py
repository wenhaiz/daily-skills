#!/usr/bin/env python3
"""Read-only session extraction, collaboration stats, and root AGENTS.md checks."""

from __future__ import annotations

import argparse
import importlib
import json
import math
import os
import re
import sqlite3
import subprocess
import sys
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Optional

USER_REQUEST_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)
METADATA_RE = re.compile(r"<ADDITIONAL_METADATA>.*?</ADDITIONAL_METADATA>", re.DOTALL)
SYSTEM_TAG_RE = re.compile(r"</?(?:USER_REQUEST|ADDITIONAL_METADATA)>")
HEADING_RE = re.compile(r"^##\s+(.+)$")
CODEX_REQUEST_MARKER = "## My request for Codex:"
CLAUDE_SYNTHETIC_PREFIXES = (
    "<task-notification>",
    "<command-name>",
    "<command-message>",
    "<local-command-stdout>",
    "<local-command-stderr>",
    "<local-command-caveat>",
    "<bash-stdout>",
    "<bash-stderr>",
    "<system-reminder>",
)
CLAUDE_SHELL_TAG_RE = re.compile(r"</?(?:pasted_content(?:\s+[^>]*)?|bash-input)>")
CLAUDE_INLINE_REMINDER_RE = re.compile(r"<system-reminder>.*?</system-reminder>", re.DOTALL)

CONFIRM_REPLIES = {
    "1",
    "ok",
    "okay",
    "yes",
    "y",
    "go",
    "proceed",
    "continue",
    "lgtm",
    "继续",
    "好的",
    "好",
    "行",
    "可以",
    "同意",
    "确认",
    "收到",
    "没问题",
    "按这个来",
    "就按这个",
    "开始",
}

CORRECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("否定/纠偏", re.compile(r"(?:不对|(?<![是不])不是|错了|搞错了|理解错了|不是让你|不是这个意思)")),
    ("重来/回退", re.compile(r"(?:重来|重新|重做|回退|还原|恢复|撤回|推翻)")),
    ("禁止/停止", re.compile(r"(?:^|[，。！？\s])(?:不要|别再|别用|别写|别改|别动|别加|别删|禁止|停止|先别|不用了)")),
    ("跑偏/遗漏", re.compile(r"(?:偏了|跑偏|漏了|遗漏|没生效|没改到|怎么还是|依然|还是老样子)")),
    ("重复提醒", re.compile(r"(?:我之前说过|刚才说过|说过很多次|又忘了|还是没有|再说一遍)")),
    ("过度复杂", re.compile(r"(?:太复杂|过度设计|简化|别搞这么复杂|太重了|没必要)")),
    ("英文纠偏", re.compile(r"\b(?:wrong|instead|revert|undo|stop doing|not what i)\b", re.IGNORECASE)),
]

THEME_KEYWORDS: list[tuple[str, tuple[str, ...]]] = [
    ("UI/截图/测试验收", ("ui", "截图", "录屏", "模拟器", "preview", "swiftui", "布局", "页面", "渲染")),
    ("构建/发版/CI", ("构建", "打包", "发版", "release", "ci", "gradle", "xcode", "tag", "签名")),
    ("文档/Plan/规范", ("plan", "文档", "agents.md", "规范", "skill", "changelog", "readme", "规则")),
    ("数据/埋点/接口", ("神策", "sql", "api", "接口", "飞书", "lark", "base", "同步", "字段")),
    ("Bug排查/重构", ("bug", "报错", "修复", "崩溃", "crash", "重构", "性能", "内存", "线程")),
    ("Git/分支/脚本", ("git", "commit", "mr", "pr", "分支", "脚本", "hook", "install")),
]


@dataclass
class UserTurn:
    """Single user message turn parsed from a conversation transcript."""

    turn_index: int
    step_index: str
    created_at: str
    text: str
    char_count: int
    is_confirm_reply: bool
    is_substantive_short: bool
    correction_hits: list[str] = field(default_factory=list)
    truncated: bool = False


@dataclass
class SessionRecord:
    """Normalized conversation metadata and parsed transcript metrics."""

    source: str
    session_id: str
    title: str
    link: str
    created_at: str
    updated_at: str
    project_id: str
    run_state: str
    archived: bool
    has_transcript: bool
    transcript_path: Optional[str]
    discovery_mode: str
    user_turns: list[UserTurn] = field(default_factory=list)
    planner_responses: int = 0
    tool_calls: int = 0
    checkpoints: int = 0
    errors: int = 0
    parse_errors: int = 0

    @property
    def turn_count(self) -> int:
        return len(self.user_turns)

    @property
    def correction_turn_count(self) -> int:
        return sum(1 for turn in self.user_turns if turn.correction_hits)

    @property
    def correction_density(self) -> float:
        if not self.user_turns:
            return 0.0
        return self.correction_turn_count / len(self.user_turns)


class SessionSourceAdapter(ABC):
    """Protocol for pluggable conversation history sources."""

    name: str
    implemented: bool = True

    @abstractmethod
    def is_available(self) -> bool:
        """Return True when this source exists on the local machine."""

    @abstractmethod
    def list_sessions(
        self,
        limit: int,
        include_archived: bool = False,
        include_self: bool = False,
        project_id: Optional[str] = None,
        session_ids: Optional[list[str]] = None,
        project_root: Optional[str] = None,
    ) -> tuple[list[SessionRecord], str]:
        """Return recent session records (newest first) and discovery mode string."""

    @abstractmethod
    def load_session_detail(
        self,
        record: SessionRecord,
        short_chars: int = 20,
        resolve_full: bool = False,
    ) -> SessionRecord:
        """Populate transcript metrics and user turns on a SessionRecord."""


def clean_user_content(raw: str) -> str:
    """Extract clean user prompt text from USER_INPUT content."""
    if not raw:
        return ""
    match = USER_REQUEST_RE.search(raw)
    if match:
        text = match.group(1)
    else:
        text = METADATA_RE.sub("", raw)
        text = SYSTEM_TAG_RE.sub("", text)
    return text.strip()


def normalize_for_confirm(text: str) -> str:
    return re.sub(r"[\s。！!.,，？?]+", "", text).lower()


def classify_user_turn(
    turn_index: int,
    step_index: str,
    created_at: str,
    text: str,
    short_chars: int,
    truncated: bool = False,
) -> UserTurn:
    """Classify a user turn into confirm reply, substantive short, and correction hits."""
    char_count = len(text)
    normalized = normalize_for_confirm(text)
    is_confirm = normalized in CONFIRM_REPLIES
    is_substantive_short = (not is_confirm) and (0 < char_count <= short_chars)
    # Turn 1 precedes any assistant output, so correction signals only apply from Turn 2 onward.
    hits = [label for label, pattern in CORRECTION_PATTERNS if pattern.search(text)] if turn_index > 1 else []
    return UserTurn(
        turn_index=turn_index,
        step_index=step_index,
        created_at=created_at,
        text=text,
        char_count=char_count,
        is_confirm_reply=is_confirm,
        is_substantive_short=is_substantive_short,
        correction_hits=hits,
        truncated=truncated,
    )


def _lookup_full_contents(full_path: Path, target_steps: set[str]) -> dict[str, str]:
    """Stream transcript_full.jsonl to recover truncated USER_INPUT contents."""
    recovered: dict[str, str] = {}
    if not target_steps or not full_path.is_file():
        return recovered
    with full_path.open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict) or obj.get("type") != "USER_INPUT":
                continue
            step = str(obj.get("step_index") if obj.get("step_index") is not None else "")
            if step in target_steps:
                recovered[step] = clean_user_content(str(obj.get("content") or ""))
                if len(recovered) == len(target_steps):
                    break
    return recovered


def _iso_from_mtime(path: Path) -> str:
    return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _safe_mtime(path: Path) -> Optional[float]:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def _sort_by_mtime_desc(paths: Iterable[Path]) -> list[Path]:
    pair_list = []
    for p in paths:
        mt = _safe_mtime(p)
        if mt is not None:
            pair_list.append((mt, p))
    pair_list.sort(key=lambda item: item[0], reverse=True)
    return [p for _, p in pair_list]


def _parse_iso_timestamp(value: str) -> float:
    """Parse ISO-8601 timestamp (including Z or +HH:MM offsets) to UTC epoch seconds."""
    if not value:
        return 0.0
    try:
        normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return 0.0


def _md_escape_link_text(title: str) -> str:
    return title.replace("[", "\\[").replace("]", "\\]")


def _project_root_candidates(project_root: str) -> list[str]:
    """Return deduplicated normalized absolute forms of project_root."""
    raw_path = Path(project_root).expanduser()
    candidates: list[str] = []
    for candidate in (Path(os.path.abspath(str(raw_path))), raw_path.resolve()):
        norm = os.path.normpath(str(candidate))
        if norm and norm not in candidates:
            candidates.append(norm)
    return candidates


def _cwd_matches_project_root(cwd: str, project_root: str) -> bool:
    """Return True when cwd equals project_root or is a subdirectory of it."""
    if not cwd or not project_root:
        return False
    norm_cwd = os.path.normpath(cwd.strip())
    cwd_candidates = [norm_cwd]
    try:
        cwd_path = Path(norm_cwd)
        if cwd_path.exists():
            resolved_cwd = os.path.normpath(str(cwd_path.resolve()))
            if resolved_cwd not in cwd_candidates:
                cwd_candidates.append(resolved_cwd)
    except OSError:
        pass
    root_candidates = _project_root_candidates(project_root)
    for c in cwd_candidates:
        for root in root_candidates:
            if c == root:
                return True
            prefix = "/" if root == "/" else root + "/"
            if c.startswith(prefix):
                return True
    return False


def _encode_claude_project_dir(path_str: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "-", path_str)


def _claude_dir_matches_project_root(dir_name: str, project_root: str) -> bool:
    """Match Claude project dir name strictly (exact match avoids sibling collisions)."""
    if not dir_name or not project_root:
        return False
    for root in _project_root_candidates(project_root):
        if dir_name == _encode_claude_project_dir(root):
            return True
    return False


def _sqlite_ro_uri(db_path: Path) -> str:
    return f"{db_path.resolve().as_uri()}?mode=ro"


def _unix_to_iso(value: object) -> str:
    """Convert Unix seconds/milliseconds or ISO string to ISO-8601 UTC string."""
    if value is None or value == "":
        return ""
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return ""
        try:
            num = float(stripped)
        except ValueError:
            return stripped
    elif isinstance(value, (int, float)):
        num = float(value)
    else:
        return ""
    if num > 1e12:
        num /= 1000.0
    try:
        return datetime.fromtimestamp(num, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OverflowError, OSError, ValueError):
        return ""


def _clean_codex_user_text(raw: str) -> str:
    """Strip IDE context header when Codex wraps request with '## My request for Codex:'."""
    if not raw:
        return ""
    idx = raw.find(CODEX_REQUEST_MARKER)
    if idx != -1:
        return raw[idx + len(CODEX_REQUEST_MARKER) :].strip()
    return raw.strip()


def _read_zst_lines(path: Path) -> list[str]:
    """Decompress .zst text lines using Python 3.14 stdlib or zstd CLI fallback."""
    try:
        zstd_mod = importlib.import_module("compression.zstd")
        with zstd_mod.open(path, "rt", encoding="utf-8", errors="replace") as handle:
            return handle.read().splitlines()
    except ModuleNotFoundError:
        try:
            result = subprocess.run(
                ["zstd", "-dc", str(path)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        except FileNotFoundError as exc:
            raise RuntimeError(
                f"无法读取压缩日志 {path.name}：当前 Python 无 compression.zstd 且未安装 zstd 命令"
            ) from exc
        if result.returncode != 0:
            raise OSError(f"zstd decompression failed for {path}: {result.stderr.strip()}")
        return result.stdout.splitlines()


def _read_zst_first_line(path: Path) -> str:
    """Stream only the first line from a .zst file to avoid full decompression."""
    try:
        zstd_mod = importlib.import_module("compression.zstd")
        with zstd_mod.open(path, "rt", encoding="utf-8", errors="replace") as handle:
            return handle.readline()
    except ModuleNotFoundError:
        try:
            proc = subprocess.Popen(
                ["zstd", "-dc", str(path)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        except FileNotFoundError as exc:
            raise RuntimeError(
                f"无法读取压缩日志 {path.name}：当前 Python 无 compression.zstd 且未安装 zstd 命令"
            ) from exc
        try:
            assert proc.stdout is not None
            first = proc.stdout.readline()
            proc.terminate()
            proc.wait(timeout=2)
            return first
        finally:
            if proc.poll() is None:
                proc.kill()


class AgySessionAdapter(SessionSourceAdapter):
    """Adapter for Antigravity CLI ConversationService + brain transcript logs."""

    name = "agy"
    implemented = True

    def __init__(
        self,
        brain_dir: Optional[Path] = None,
        env: Optional[dict[str, str]] = None,
        http_timeout: float = 5.0,
    ) -> None:
        self.brain_dir = brain_dir or (Path.home() / ".gemini/antigravity-cli/brain")
        self.env = env if env is not None else dict(os.environ)
        self.http_timeout = http_timeout

    def is_available(self) -> bool:
        has_api = bool(self.env.get("ANTIGRAVITY_LS_ADDRESS") and self.env.get("ANTIGRAVITY_CSRF_TOKEN"))
        return has_api or self.brain_dir.is_dir()

    def _call_service(self, method: str, payload: dict) -> dict:
        addr = self.env.get("ANTIGRAVITY_LS_ADDRESS", "")
        csrf = self.env.get("ANTIGRAVITY_CSRF_TOKEN", "")
        if not addr or not csrf:
            raise RuntimeError("missing ANTIGRAVITY_LS_ADDRESS or ANTIGRAVITY_CSRF_TOKEN")
        base = addr if addr.startswith(("http://", "https://")) else f"http://{addr}"
        url = f"{base.rstrip('/')}/product.v1.ConversationService/{method}"
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Connect-Protocol-Version": "1",
                "x-antigravity-csrf-token": csrf,
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.http_timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _transcript_path_for(self, session_id: str) -> Path:
        return self.brain_dir / session_id / ".system_generated/logs/transcript.jsonl"

    def _record_from_api_item(self, item: dict, discovery_mode: str, fallback_id: str = "") -> SessionRecord:
        cid = str(item.get("id") or fallback_id or "")
        metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        annotations = item.get("annotations") if isinstance(item.get("annotations"), dict) else {}
        state = item.get("state") if isinstance(item.get("state"), dict) else {}
        raw_title = str(annotations.get("title") or "").strip() or str(state.get("summary") or "").strip() or cid
        title = raw_title.splitlines()[0] if raw_title else cid
        tx_path = self._transcript_path_for(cid) if cid else None
        has_tx = bool(tx_path and tx_path.is_file())
        return SessionRecord(
            source=self.name,
            session_id=cid,
            title=title[:120],
            link=f"conversation://{cid}",
            created_at=str(metadata.get("createTime") or ""),
            updated_at=str(state.get("updateTime") or ""),
            project_id=str(metadata.get("projectId") or ""),
            run_state=str(state.get("runState") or ""),
            archived=bool(annotations.get("archived", False)),
            has_transcript=has_tx,
            transcript_path=str(tx_path) if has_tx and tx_path else None,
            discovery_mode=discovery_mode,
        )

    def _list_via_service(
        self,
        limit: int,
        include_archived: bool,
        include_self: bool,
        project_id: Optional[str],
        session_ids: Optional[list[str]],
    ) -> list[SessionRecord]:
        self_id = self.env.get("ANTIGRAVITY_CONVERSATION_ID", "")
        if session_ids:
            records: list[SessionRecord] = []
            for sid in session_ids:
                try:
                    conv = self._call_service("GetConversation", {"conversationId": sid})
                    item = conv.get("conversation") or conv
                    if not isinstance(item, dict):
                        item = {}
                    records.append(self._record_from_api_item(item, "conversation_service", fallback_id=sid))
                except (OSError, urllib.error.URLError, json.JSONDecodeError, RuntimeError):
                    tx_path = self._transcript_path_for(sid)
                    if not tx_path.is_file():
                        continue
                    records.append(
                        SessionRecord(
                            source=self.name,
                            session_id=sid,
                            title=sid,
                            link=f"conversation://{sid}",
                            created_at="",
                            updated_at=_iso_from_mtime(tx_path),
                            project_id="",
                            run_state="",
                            archived=False,
                            has_transcript=True,
                            transcript_path=str(tx_path),
                            discovery_mode="brain_fallback",
                        )
                    )
            return records

        if limit <= 0:
            return []
        records = []
        page_token = ""
        while len(records) < limit:
            page_size = min(100, max(20, limit - len(records) + 5))
            payload: dict = {"pageSize": page_size, "includeArchived": include_archived}
            if page_token:
                payload["pageToken"] = page_token
            if project_id:
                payload["projectId"] = project_id
            data = self._call_service("ListConversations", payload)
            batch = data.get("conversations") or []
            for item in batch:
                cid = str(item.get("id", ""))
                if not cid:
                    continue
                if not include_self and cid == self_id:
                    continue
                records.append(self._record_from_api_item(item, "conversation_service"))
                if len(records) >= limit:
                    break
            page_token = str(data.get("nextPageToken") or "")
            if not page_token or not batch:
                break
        return records

    def _list_via_brain_fallback(
        self,
        limit: int,
        include_archived: bool,
        include_self: bool,
        project_id: Optional[str],
        session_ids: Optional[list[str]],
        reason: str,
    ) -> tuple[list[SessionRecord], str]:
        self_id = self.env.get("ANTIGRAVITY_CONVERSATION_ID", "")
        ignored_filters = []
        if project_id:
            ignored_filters.append("project_id")
        if include_archived:
            ignored_filters.append("include_archived")
        filter_note = f"; ignored {', '.join(ignored_filters)}" if ignored_filters else ""
        mode = f"brain_fallback ({reason}{filter_note})"
        if not self.brain_dir.is_dir() or (not session_ids and limit <= 0):
            return [], mode

        if session_ids:
            candidates = []
            for sid in session_ids:
                tx = self._transcript_path_for(sid)
                if tx.is_file():
                    candidates.append(tx)
        else:
            candidates = _sort_by_mtime_desc(self.brain_dir.glob("*/.system_generated/logs/transcript.jsonl"))

        records: list[SessionRecord] = []
        for tx_path in candidates:
            sid = tx_path.parent.parent.parent.name
            if not session_ids and not include_self and sid == self_id:
                continue
            records.append(
                SessionRecord(
                    source=self.name,
                    session_id=sid,
                    title=sid,
                    link=f"conversation://{sid}",
                    created_at="",
                    updated_at=_iso_from_mtime(tx_path),
                    project_id="",
                    run_state="",
                    archived=False,
                    has_transcript=True,
                    transcript_path=str(tx_path),
                    discovery_mode=mode,
                )
            )
            if not session_ids and len(records) >= limit:
                break
        return records, mode

    def list_sessions(
        self,
        limit: int,
        include_archived: bool = False,
        include_self: bool = False,
        project_id: Optional[str] = None,
        session_ids: Optional[list[str]] = None,
        project_root: Optional[str] = None,
    ) -> tuple[list[SessionRecord], str]:
        effective_project_id = project_id
        if not session_ids and project_root and not effective_project_id:
            env_pid = self.env.get("ANTIGRAVITY_PROJECT_ID", "").strip()
            env_cwd = self.env["PWD"] if "PWD" in self.env else os.getcwd()
            if env_pid and _cwd_matches_project_root(env_cwd, project_root):
                effective_project_id = env_pid
            else:
                return [], "agy_project_filter_unavailable (need --project-id or ANTIGRAVITY_PROJECT_ID)"
        try:
            records = self._list_via_service(limit, include_archived, include_self, effective_project_id, session_ids)
            if records and all(r.discovery_mode == "brain_fallback" for r in records):
                return records, "brain_fallback (GetConversation fallback)"
            return records, "conversation_service"
        except (OSError, urllib.error.URLError, json.JSONDecodeError, RuntimeError) as error:
            if not session_ids and project_root:
                return [], f"brain_fallback ({error}; skipped: project_root requires ConversationService)"
            return self._list_via_brain_fallback(
                limit, include_archived, include_self, effective_project_id, session_ids, str(error)
            )

    def load_session_detail(
        self,
        record: SessionRecord,
        short_chars: int = 20,
        resolve_full: bool = False,
    ) -> SessionRecord:
        if not record.transcript_path:
            return record
        tx_path = Path(record.transcript_path)
        if not tx_path.is_file():
            record.has_transcript = False
            return record

        raw_turns: list[tuple[str, str, str, bool]] = []
        truncated_steps: set[str] = set()
        planner_responses = 0
        tool_calls = 0
        checkpoints = 0
        errors = 0
        parse_errors = 0
        first_ts = ""
        last_ts = ""

        with tx_path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    parse_errors += 1
                    continue
                if not isinstance(obj, dict):
                    parse_errors += 1
                    continue

                ts = str(obj.get("created_at") or "")
                if ts:
                    if not first_ts:
                        first_ts = ts
                    last_ts = ts

                event_type = obj.get("type")
                if event_type == "USER_INPUT":
                    step_idx = str(obj.get("step_index") if obj.get("step_index") is not None else "")
                    truncated_fields = obj.get("truncated_fields")
                    truncated = isinstance(truncated_fields, list) and ("content" in truncated_fields)
                    if truncated and resolve_full and step_idx:
                        truncated_steps.add(step_idx)
                    text = clean_user_content(str(obj.get("content") or ""))
                    raw_turns.append((step_idx, ts, text, truncated))
                elif event_type == "PLANNER_RESPONSE":
                    planner_responses += 1
                    calls = obj.get("tool_calls") or []
                    if isinstance(calls, list):
                        tool_calls += len(calls)
                elif event_type == "CHECKPOINT":
                    checkpoints += 1
                elif event_type == "ERROR_MESSAGE":
                    errors += 1

        full_map = _lookup_full_contents(tx_path.parent / "transcript_full.jsonl", truncated_steps)
        turns: list[UserTurn] = []
        for idx, (step_idx, ts, text, truncated) in enumerate(raw_turns, start=1):
            final_text = full_map.get(step_idx, text)
            turns.append(
                classify_user_turn(
                    turn_index=idx,
                    step_index=step_idx,
                    created_at=ts,
                    text=final_text,
                    short_chars=short_chars,
                    truncated=truncated and (step_idx not in full_map),
                )
            )

        record.user_turns = turns
        record.planner_responses = planner_responses
        record.tool_calls = tool_calls
        record.checkpoints = checkpoints
        record.errors = errors
        record.parse_errors = parse_errors
        if not record.created_at and first_ts:
            record.created_at = first_ts
        if not record.updated_at and last_ts:
            record.updated_at = last_ts
        if record.title == record.session_id and turns:
            first_line = turns[0].text.splitlines()[0] if turns[0].text else record.session_id
            record.title = first_line[:60]
        return record


class CodexSessionAdapter(SessionSourceAdapter):
    """Adapter for Codex sessions (state_5.sqlite + thread_history_1.sqlite + rollout fallback)."""

    name = "codex"
    implemented = True

    def __init__(
        self,
        codex_dir: Optional[Path] = None,
        env: Optional[dict[str, str]] = None,
    ) -> None:
        self.codex_dir = codex_dir or (Path.home() / ".codex")
        self.env = env if env is not None else dict(os.environ)

    def _state_db(self) -> Path:
        return self.codex_dir / "state_5.sqlite"

    def _history_db(self) -> Path:
        return self.codex_dir / "thread_history_1.sqlite"

    def is_available(self) -> bool:
        return (
            self._state_db().is_file()
            or (self.codex_dir / "sessions").is_dir()
            or (self.codex_dir / "archived_sessions").is_dir()
            or (self.codex_dir / "session_index.jsonl").is_file()
        )

    def _resolve_rollout_path(self, raw_path: Optional[str]) -> Optional[Path]:
        if not raw_path:
            return None
        candidate = Path(raw_path)
        if candidate.is_file():
            return candidate
        zst_candidate = Path(f"{raw_path}.zst")
        if zst_candidate.is_file():
            return zst_candidate
        return None

    def _load_session_index_titles(self) -> dict[str, str]:
        index_path = self.codex_dir / "session_index.jsonl"
        titles: dict[str, str] = {}
        if not index_path.is_file():
            return titles
        with index_path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict) and obj.get("id") and obj.get("thread_name"):
                    titles[str(obj["id"])] = str(obj["thread_name"]).strip()
        return titles

    def _list_via_sqlite(
        self,
        limit: int,
        include_self: bool,
        project_id: Optional[str],
        session_ids: Optional[list[str]],
        project_root: Optional[str] = None,
    ) -> list[SessionRecord]:
        db_path = self._state_db()
        if not db_path.is_file():
            raise FileNotFoundError(str(db_path))

        self_id = self.env.get("CODEX_THREAD_ID", "")
        con = sqlite3.connect(_sqlite_ro_uri(db_path), uri=True, timeout=2.0)
        try:
            cur = con.cursor()
            if session_ids:
                placeholders = ",".join("?" for _ in session_ids)
                sql = (
                    "SELECT id, rollout_path, created_at, updated_at, cwd, title, first_user_message, archived "
                    f"FROM threads WHERE id IN ({placeholders}) ORDER BY updated_at DESC"
                )
                rows = cur.execute(sql, session_ids).fetchall()
            else:
                clauses = ["source NOT LIKE '%subagent%'", "(has_user_event = 1 OR COALESCE(first_user_message, '') != '')"]
                params: list[object] = []
                if not include_self and self_id:
                    clauses.append("id != ?")
                    params.append(self_id)
                if project_id:
                    clauses.append("INSTR(cwd, ?) > 0")
                    params.append(project_id)
                if project_root:
                    root_clauses = []
                    for root in _project_root_candidates(project_root):
                        prefix = "/" if root == "/" else root + "/"
                        root_clauses.append("(cwd = ? OR SUBSTR(cwd, 1, ?) = ?)")
                        params.append(root)
                        params.append(len(prefix))
                        params.append(prefix)
                    clauses.append("(" + " OR ".join(root_clauses) + ")")
                params.append(limit)
                sql = (
                    "SELECT id, rollout_path, created_at, updated_at, cwd, title, first_user_message, archived "
                    f"FROM threads WHERE {' AND '.join(clauses)} ORDER BY updated_at DESC LIMIT ?"
                )
                rows = cur.execute(sql, params).fetchall()
        finally:
            con.close()

        has_history_db = self._history_db().is_file()
        records: list[SessionRecord] = []
        for sid, rollout_raw, created_at, updated_at, cwd, title, first_msg, archived in rows:
            rollout_file = self._resolve_rollout_path(rollout_raw)
            clean_title = str(title or "").strip() or str(first_msg or "").strip() or str(sid)
            clean_title = clean_title.splitlines()[0][:120]
            link = f"file://{rollout_file}" if rollout_file else f"codex://{sid}"
            records.append(
                SessionRecord(
                    source=self.name,
                    session_id=str(sid),
                    title=clean_title,
                    link=link,
                    created_at=_unix_to_iso(created_at),
                    updated_at=_unix_to_iso(updated_at),
                    project_id=str(cwd or ""),
                    run_state="",
                    archived=bool(archived),
                    has_transcript=bool(has_history_db or rollout_file),
                    transcript_path=str(rollout_file) if rollout_file else None,
                    discovery_mode="codex_sqlite",
                )
            )
        return records

    def _read_rollout_meta(self, path: Path) -> Optional[dict]:
        try:
            if path.suffix == ".zst":
                first_line = _read_zst_first_line(path)
            else:
                with path.open("r", encoding="utf-8", errors="replace") as handle:
                    first_line = handle.readline()
            obj = json.loads(first_line) if first_line.strip() else {}
            if not isinstance(obj, dict) or obj.get("type") != "session_meta":
                return None
            payload = obj.get("payload")
            return payload if isinstance(payload, dict) else None
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            return None

    def _list_via_rollout_fallback(
        self,
        limit: int,
        include_self: bool,
        project_id: Optional[str],
        session_ids: Optional[list[str]],
        reason: str,
        project_root: Optional[str] = None,
    ) -> tuple[list[SessionRecord], str]:
        mode = f"codex_rollout_fallback ({reason})"
        if not session_ids and limit <= 0:
            return [], mode

        candidates: list[Path] = []
        for folder_name in ("sessions", "archived_sessions"):
            folder = self.codex_dir / folder_name
            if folder.is_dir():
                candidates.extend(folder.rglob("rollout-*.jsonl"))
                candidates.extend(folder.rglob("rollout-*.jsonl.zst"))
        candidates = _sort_by_mtime_desc(candidates)

        index_titles = self._load_session_index_titles()
        self_id = self.env.get("CODEX_THREAD_ID", "")
        target_ids = set(session_ids) if session_ids else None
        records: list[SessionRecord] = []

        for path in candidates:
            meta = self._read_rollout_meta(path)
            if not meta:
                continue
            src = meta.get("source")
            if isinstance(src, dict) and "subagent" in src:
                continue
            sid = str(meta.get("id") or meta.get("session_id") or "")
            if not sid:
                continue
            if target_ids is not None:
                if sid not in target_ids:
                    continue
            elif not include_self and sid == self_id:
                continue
            cwd = str(meta.get("cwd") or "")
            if target_ids is None:
                if project_id and project_id not in cwd:
                    continue
                if project_root and not _cwd_matches_project_root(cwd, project_root):
                    continue

            title = index_titles.get(sid, sid).splitlines()[0][:120]
            records.append(
                SessionRecord(
                    source=self.name,
                    session_id=sid,
                    title=title,
                    link=f"file://{path}",
                    created_at=str(meta.get("timestamp") or ""),
                    updated_at=_iso_from_mtime(path),
                    project_id=cwd,
                    run_state="",
                    archived=("archived_sessions" in path.parts),
                    has_transcript=True,
                    transcript_path=str(path),
                    discovery_mode=mode,
                )
            )
            if target_ids is None and len(records) >= limit:
                break
            if target_ids is not None and len(records) >= len(target_ids):
                break
        return records, mode

    def list_sessions(
        self,
        limit: int,
        include_archived: bool = False,
        include_self: bool = False,
        project_id: Optional[str] = None,
        session_ids: Optional[list[str]] = None,
        project_root: Optional[str] = None,
    ) -> tuple[list[SessionRecord], str]:
        del include_archived  # Codex archives completed threads by default; include all non-subagent sessions.
        try:
            records = self._list_via_sqlite(limit, include_self, project_id, session_ids, project_root=project_root)
            return records, "codex_sqlite"
        except (OSError, sqlite3.Error) as error:
            return self._list_via_rollout_fallback(
                limit, include_self, project_id, session_ids, str(error), project_root=project_root
            )

    def _load_detail_from_history_db(
        self,
        record: SessionRecord,
        short_chars: int,
    ) -> bool:
        db_path = self._history_db()
        if not db_path.is_file():
            return False
        con = sqlite3.connect(_sqlite_ro_uri(db_path), uri=True, timeout=2.0)
        try:
            rows = con.execute(
                "SELECT rollout_ordinal, created_at_ms, item_type, item_json "
                "FROM thread_items WHERE thread_id = ? ORDER BY rollout_ordinal ASC",
                (record.session_id,),
            ).fetchall()
        finally:
            con.close()

        if not rows:
            return False

        turns: list[UserTurn] = []
        planner_responses = 0
        tool_calls = 0
        checkpoints = 0
        parse_errors = 0
        tool_item_types = {
            "commandExecution",
            "fileChange",
            "mcpToolCall",
            "webSearch",
            "collabAgentToolCall",
            "imageView",
            "imageGeneration",
        }

        for ordinal, created_ms, item_type, item_json in rows:
            if item_type == "userMessage":
                try:
                    obj = json.loads(item_json)
                except (json.JSONDecodeError, TypeError):
                    parse_errors += 1
                    continue
                if not isinstance(obj, dict):
                    parse_errors += 1
                    continue
                blocks = obj.get("content") if isinstance(obj.get("content"), list) else []
                parts = [
                    str(b.get("text") or "")
                    for b in blocks
                    if isinstance(b, dict) and b.get("type") == "text" and b.get("text")
                ]
                text = _clean_codex_user_text("\n".join(parts))
                if not text:
                    continue
                turns.append(
                    classify_user_turn(
                        turn_index=len(turns) + 1,
                        step_index=str(ordinal),
                        created_at=_unix_to_iso(created_ms),
                        text=text,
                        short_chars=short_chars,
                    )
                )
            elif item_type == "agentMessage":
                planner_responses += 1
            elif item_type in tool_item_types:
                tool_calls += 1
            elif item_type == "contextCompaction":
                checkpoints += 1

        record.user_turns = turns
        record.planner_responses = planner_responses
        record.tool_calls = tool_calls
        record.checkpoints = checkpoints
        record.parse_errors = parse_errors
        record.has_transcript = True
        if record.title == record.session_id and turns:
            record.title = turns[0].text.splitlines()[0][:60]
        return True

    def _load_detail_from_rollout(self, record: SessionRecord, short_chars: int) -> None:
        if not record.transcript_path:
            record.has_transcript = False
            return
        tx_path = Path(record.transcript_path)
        if not tx_path.is_file():
            record.has_transcript = False
            return

        try:
            lines = (
                _read_zst_lines(tx_path)
                if tx_path.suffix == ".zst"
                else tx_path.read_text(encoding="utf-8", errors="replace").splitlines()
            )
        except OSError:
            record.has_transcript = False
            return

        legacy_turns: list[UserTurn] = []
        item_turns: list[UserTurn] = []
        legacy_assistant = 0
        item_assistant = 0
        legacy_tools = 0
        item_tools = 0
        legacy_compacts = 0
        item_compacts = 0
        parse_errors = 0
        tool_payload_types = {"function_call", "custom_tool_call", "web_search_call", "local_shell_call"}
        item_tool_types = {
            "CommandExecution",
            "FileChange",
            "McpToolCall",
            "WebSearch",
            "CollabAgentToolCall",
            "ImageView",
            "ImageGeneration",
        }

        for idx, line in enumerate(lines):
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                parse_errors += 1
                continue
            if not isinstance(obj, dict):
                parse_errors += 1
                continue

            ev_type = obj.get("type")
            ts = str(obj.get("timestamp") or "")
            ordinal = str(obj.get("ordinal") if obj.get("ordinal") is not None else idx)
            payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
            p_type = payload.get("type")

            if ev_type == "event_msg":
                if p_type == "user_message":
                    text = _clean_codex_user_text(str(payload.get("message") or ""))
                    if text:
                        legacy_turns.append(
                            classify_user_turn(
                                turn_index=len(legacy_turns) + 1,
                                step_index=ordinal,
                                created_at=ts,
                                text=text,
                                short_chars=short_chars,
                            )
                        )
                elif p_type == "item_completed":
                    item = payload.get("item")
                    if not isinstance(item, dict):
                        continue
                    item_type = item.get("type")
                    if item_type == "UserMessage":
                        blocks = item.get("content") if isinstance(item.get("content"), list) else []
                        parts = [
                            str(b.get("text") or "")
                            for b in blocks
                            if isinstance(b, dict) and b.get("type") == "text" and b.get("text")
                        ]
                        text = _clean_codex_user_text("\n".join(parts))
                        if text:
                            item_turns.append(
                                classify_user_turn(
                                    turn_index=len(item_turns) + 1,
                                    step_index=ordinal,
                                    created_at=ts,
                                    text=text,
                                    short_chars=short_chars,
                                )
                            )
                    elif item_type == "AgentMessage":
                        item_assistant += 1
                    elif item_type in item_tool_types:
                        item_tools += 1
                    elif item_type == "ContextCompaction":
                        item_compacts += 1
                elif p_type in ("context_compacted", "compacted"):
                    legacy_compacts += 1
            elif ev_type == "compacted":
                legacy_compacts += 1
            elif ev_type == "response_item":
                if p_type == "message" and payload.get("role") == "assistant":
                    legacy_assistant += 1
                elif p_type in tool_payload_types:
                    legacy_tools += 1

        # Prefer newer item_completed events when present; fall back to legacy event_msg/response_item.
        turns = item_turns if item_turns else legacy_turns
        record.user_turns = turns
        record.planner_responses = item_assistant if item_assistant else legacy_assistant
        record.tool_calls = item_tools if item_tools else legacy_tools
        record.checkpoints = item_compacts if item_compacts else legacy_compacts
        record.parse_errors = parse_errors
        record.has_transcript = True
        if record.title == record.session_id and turns:
            record.title = turns[0].text.splitlines()[0][:60]

    def load_session_detail(
        self,
        record: SessionRecord,
        short_chars: int = 20,
        resolve_full: bool = False,
    ) -> SessionRecord:
        del resolve_full
        try:
            if self._load_detail_from_history_db(record, short_chars):
                return record
        except (OSError, sqlite3.Error):
            pass
        self._load_detail_from_rollout(record, short_chars)
        return record


def _clean_claude_user_text(content: object) -> str:
    """Extract real user prompt text from Claude message.content, filtering synthetic events."""
    if isinstance(content, str):
        raw = content
    elif isinstance(content, list):
        parts = []
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "text":
                continue
            text_val = str(block.get("text") or "")
            stripped_block = text_val.lstrip()
            if not stripped_block or stripped_block.startswith(CLAUDE_SYNTHETIC_PREFIXES):
                continue
            parts.append(text_val)
        raw = "\n".join(parts)
    else:
        return ""

    stripped = CLAUDE_INLINE_REMINDER_RE.sub("", raw).lstrip()
    if not stripped or stripped.startswith(CLAUDE_SYNTHETIC_PREFIXES):
        return ""
    cleaned = CLAUDE_SHELL_TAG_RE.sub("", stripped).strip()
    return cleaned


class ClaudeSessionAdapter(SessionSourceAdapter):
    """Adapter for Claude Code project session transcripts (~/.claude/projects/**/*.jsonl)."""

    name = "claude"
    implemented = True

    def __init__(
        self,
        claude_dir: Optional[Path] = None,
        env: Optional[dict[str, str]] = None,
    ) -> None:
        self.claude_dir = claude_dir or (Path.home() / ".claude")
        self.env = env if env is not None else dict(os.environ)

    def _projects_dir(self) -> Path:
        return self.claude_dir / "projects"

    def is_available(self) -> bool:
        proj = self._projects_dir()
        return proj.is_dir() and any(proj.rglob("*.jsonl"))

    def _is_top_level_session(self, path: Path, proj_dir: Path) -> bool:
        try:
            rel_parts = path.relative_to(proj_dir).parts
        except ValueError:
            rel_parts = path.parts
        return "subagents" not in rel_parts and not path.name.startswith("agent-")

    def _probe_session_header(self, path: Path) -> tuple[str, str]:
        """Quickly inspect sessionId and cwd from early lines without reading whole file."""
        session_id = path.stem
        cwd = ""
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for idx, line in enumerate(handle):
                if idx >= 25:
                    break
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(obj, dict):
                    continue
                if obj.get("sessionId"):
                    session_id = str(obj["sessionId"])
                if obj.get("cwd"):
                    cwd = str(obj["cwd"])
                if session_id != path.stem and cwd:
                    break
        return session_id, cwd

    def list_sessions(
        self,
        limit: int,
        include_archived: bool = False,
        include_self: bool = False,
        project_id: Optional[str] = None,
        session_ids: Optional[list[str]] = None,
        project_root: Optional[str] = None,
    ) -> tuple[list[SessionRecord], str]:
        del include_archived
        mode = "claude_projects"
        proj_dir = self._projects_dir()
        if not proj_dir.is_dir() or (not session_ids and limit <= 0):
            return [], mode

        candidates = _sort_by_mtime_desc(
            p for p in proj_dir.rglob("*.jsonl") if self._is_top_level_session(p, proj_dir)
        )

        self_id = self.env.get("CLAUDE_SESSION_ID", "")
        target_ids = set(session_ids) if session_ids else None
        records: list[SessionRecord] = []

        for path in candidates:
            sid, cwd = self._probe_session_header(path)
            if target_ids is not None:
                if sid not in target_ids and path.stem not in target_ids:
                    continue
            elif not include_self and self_id and sid == self_id:
                continue

            if target_ids is None:
                if project_id and (project_id not in cwd and project_id not in path.parent.name):
                    continue
                if project_root:
                    matched = _cwd_matches_project_root(cwd, project_root) if cwd else _claude_dir_matches_project_root(path.parent.name, project_root)
                    if not matched:
                        continue

            records.append(
                SessionRecord(
                    source=self.name,
                    session_id=sid,
                    title=sid,
                    link=f"file://{path}",
                    created_at="",
                    updated_at=_iso_from_mtime(path),
                    project_id=cwd,
                    run_state="",
                    archived=False,
                    has_transcript=True,
                    transcript_path=str(path),
                    discovery_mode=mode,
                )
            )
            if target_ids is None and len(records) >= limit:
                break
            if target_ids is not None and len(records) >= len(target_ids):
                break
        return records, mode

    def load_session_detail(
        self,
        record: SessionRecord,
        short_chars: int = 20,
        resolve_full: bool = False,
    ) -> SessionRecord:
        del resolve_full
        if not record.transcript_path:
            record.has_transcript = False
            return record
        tx_path = Path(record.transcript_path)
        if not tx_path.is_file():
            record.has_transcript = False
            return record

        turns: list[UserTurn] = []
        seen_assistant_ids: set[str] = set()
        anon_assistant_count = 0
        tool_calls = 0
        checkpoints = 0
        errors = 0
        parse_errors = 0
        summary_title = ""
        first_ts = ""
        last_ts = ""

        with tx_path.open("r", encoding="utf-8", errors="replace") as handle:
            for idx, line in enumerate(handle):
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    parse_errors += 1
                    continue
                if not isinstance(obj, dict):
                    parse_errors += 1
                    continue

                ts = str(obj.get("timestamp") or "")
                if ts:
                    if not first_ts:
                        first_ts = ts
                    last_ts = ts

                if not record.project_id and obj.get("cwd"):
                    record.project_id = str(obj["cwd"])
                if obj.get("isApiErrorMessage"):
                    errors += 1

                ev_type = obj.get("type")
                if ev_type == "ai-title" and obj.get("aiTitle"):
                    summary_title = str(obj["aiTitle"]).strip()
                elif ev_type == "summary" and obj.get("summary") and not summary_title:
                    summary_title = str(obj["summary"]).strip()
                elif ev_type == "system":
                    subtype = obj.get("subtype")
                    if subtype in ("compact_boundary", "microcompact_boundary"):
                        checkpoints += 1
                    elif subtype == "api_error":
                        errors += 1
                elif ev_type == "assistant" and not obj.get("isSidechain") and not obj.get("isApiErrorMessage"):
                    msg = obj.get("message")
                    if isinstance(msg, dict) and msg.get("model") != "<synthetic>":
                        msg_id = str(msg.get("id") or "")
                        if msg_id:
                            seen_assistant_ids.add(msg_id)
                        else:
                            anon_assistant_count += 1
                        blocks = msg.get("content")
                        if isinstance(blocks, list):
                            tool_calls += sum(
                                1 for b in blocks if isinstance(b, dict) and b.get("type") == "tool_use"
                            )
                elif ev_type == "user" and not obj.get("isMeta") and not obj.get("isSidechain"):
                    msg = obj.get("message")
                    if not isinstance(msg, dict):
                        continue
                    text = _clean_claude_user_text(msg.get("content"))
                    if not text:
                        continue
                    turns.append(
                        classify_user_turn(
                            turn_index=len(turns) + 1,
                            step_index=str(idx),
                            created_at=ts,
                            text=text,
                            short_chars=short_chars,
                        )
                    )

        record.user_turns = turns
        record.planner_responses = len(seen_assistant_ids) + anon_assistant_count
        record.tool_calls = tool_calls
        record.checkpoints = checkpoints
        record.errors = errors
        record.parse_errors = parse_errors
        if first_ts:
            record.created_at = first_ts
        if last_ts:
            record.updated_at = last_ts
        if summary_title:
            record.title = summary_title.splitlines()[0][:120]
        elif record.title == record.session_id and turns:
            record.title = turns[0].text.splitlines()[0][:60]
        return record


def build_adapters(env: Optional[dict[str, str]] = None) -> dict[str, SessionSourceAdapter]:
    return {
        "agy": AgySessionAdapter(env=env),
        "codex": CodexSessionAdapter(env=env),
        "claude": ClaudeSessionAdapter(env=env),
    }


def select_adapter(
    source: str,
    adapters: Optional[dict[str, SessionSourceAdapter]] = None,
    env: Optional[dict[str, str]] = None,
) -> SessionSourceAdapter:
    environ = env if env is not None else os.environ
    registry = adapters if adapters is not None else build_adapters(env=dict(environ))
    if source == "auto":
        # Prefer inner CLI markers before outer terminal host (e.g. Claude/Codex running inside agy terminal).
        if environ.get("CLAUDECODE") or environ.get("CLAUDE_CODE_ENTRYPOINT") or environ.get("CLAUDE_SESSION_ID"):
            preferred = ["claude", "agy", "codex"]
        elif environ.get("CODEX_THREAD_ID") or environ.get("CODEX_SANDBOX") or environ.get("CODEX_CI"):
            preferred = ["codex", "agy", "claude"]
        elif environ.get("ANTIGRAVITY_LS_ADDRESS") or environ.get("ANTIGRAVITY_CONVERSATION_ID"):
            preferred = ["agy", "codex", "claude"]
        else:
            preferred = ["agy", "codex", "claude"]
        for key in preferred:
            candidate = registry.get(key)
            if candidate and candidate.implemented and candidate.is_available():
                return candidate
        raise RuntimeError("未找到可用的会话数据源（检查 agy / ~/.codex / ~/.claude 会话目录）")
    adapter = registry.get(source)
    if adapter is None:
        raise ValueError(f"未知数据源: {source}")
    if adapters is None and not adapter.is_available():
        raise RuntimeError(f"数据源 {source} 在当前环境不可用（未检测到对应会话目录或服务）")
    return adapter


def percentile(values: list[int], q: float) -> float:
    """Linear-interpolated percentile on non-empty integer list."""
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    pos = (len(ordered) - 1) * q
    low = math.floor(pos)
    high = math.ceil(pos)
    if low == high:
        return float(ordered[low])
    return ordered[low] + (ordered[high] - ordered[low]) * (pos - low)


def _median(values: list[int]) -> float:
    return percentile(values, 0.5)


def _infer_themes(record: SessionRecord) -> list[str]:
    corpus_parts = [record.title]
    if record.user_turns:
        corpus_parts.append(record.user_turns[0].text[:300])
    corpus = " ".join(corpus_parts).lower()
    matched = [theme for theme, keywords in THEME_KEYWORDS if any(kw in corpus for kw in keywords)]
    return matched or ["其他/综合"]


def compute_stats(
    records: list[SessionRecord],
    discovery_mode: str,
    long_threshold: int = 12,
    short_chars: int = 20,
) -> dict:
    """Compute quantitative collaboration statistics across parsed SessionRecord items."""
    valid = [r for r in records if r.has_transcript and r.turn_count > 0]
    turn_counts = [r.turn_count for r in valid]

    if long_threshold <= 3:
        buckets = {f"1-{long_threshold}": 0, f">{long_threshold}": 0}
        for count in turn_counts:
            if count <= long_threshold:
                buckets[f"1-{long_threshold}"] += 1
            else:
                buckets[f">{long_threshold}"] += 1
    elif long_threshold <= 8:
        mid_key = f"4-{long_threshold}"
        buckets = {"1-3": 0, mid_key: 0, f">{long_threshold}": 0}
        for count in turn_counts:
            if count <= 3:
                buckets["1-3"] += 1
            elif count <= long_threshold:
                buckets[mid_key] += 1
            else:
                buckets[f">{long_threshold}"] += 1
    else:
        mid_key = f"9-{long_threshold}"
        buckets = {"1-3": 0, "4-8": 0, mid_key: 0, f">{long_threshold}": 0}
        for count in turn_counts:
            if count <= 3:
                buckets["1-3"] += 1
            elif count <= 8:
                buckets["4-8"] += 1
            elif count <= long_threshold:
                buckets[mid_key] += 1
            else:
                buckets[f">{long_threshold}"] += 1

    all_turns = [t for r in valid for t in r.user_turns]
    total_turns = len(all_turns)
    confirm_turns = sum(1 for t in all_turns if t.is_confirm_reply)
    substantive_short_turns = sum(1 for t in all_turns if t.is_substantive_short)
    correction_turns = sum(1 for t in all_turns if t.correction_hits)

    signal_counter: Counter[str] = Counter()
    theme_stats: dict[str, dict[str, int]] = {}
    for r in valid:
        for t in r.user_turns:
            for hit in t.correction_hits:
                signal_counter[hit] += 1
        if r.correction_turn_count > 0:
            for theme in _infer_themes(r):
                entry = theme_stats.setdefault(theme, {"sessions": 0, "correction_turns": 0})
                entry["sessions"] += 1
                entry["correction_turns"] += r.correction_turn_count

    long_sessions = sorted(
        [r for r in valid if r.turn_count > long_threshold],
        key=lambda r: (r.turn_count, r.tool_calls),
        reverse=True,
    )
    high_rework_sessions = sorted(
        [r for r in valid if r.correction_turn_count > 0],
        key=lambda r: (r.correction_turn_count, r.correction_density, r.turn_count),
        reverse=True,
    )

    timestamps = [t for r in valid for t in (r.created_at, r.updated_at) if t]
    if timestamps:
        span = {
            "start": min(timestamps, key=_parse_iso_timestamp),
            "end": max(timestamps, key=_parse_iso_timestamp),
        }
    else:
        span = {"start": "", "end": ""}

    def _brief(r: SessionRecord) -> dict:
        samples = [
            {
                "turn": t.turn_index,
                "hits": t.correction_hits,
                "excerpt": t.text.replace("\n", " ")[:140],
            }
            for t in r.user_turns
            if t.correction_hits
        ][:3]
        return {
            "source": r.source,
            "session_id": r.session_id,
            "title": r.title,
            "link": r.link,
            "turns": r.turn_count,
            "correction_turns": r.correction_turn_count,
            "correction_density": round(r.correction_density, 3),
            "tool_calls": r.tool_calls,
            "checkpoints": r.checkpoints,
            "updated_at": r.updated_at,
            "correction_samples": samples,
        }

    source_counts = dict(Counter(r.source for r in valid))

    return {
        "discovery_mode": discovery_mode,
        "source_breakdown": source_counts,
        "scanned_sessions": len(records),
        "valid_transcripts": len(valid),
        "missing_transcripts": len(records) - len(valid),
        "time_span": span,
        "thresholds": {"long_threshold": long_threshold, "short_chars": short_chars},
        "turns": {
            "total": total_turns,
            "mean": round(total_turns / len(valid), 2) if valid else 0.0,
            "median": round(_median(turn_counts), 2),
            "p90": round(percentile(turn_counts, 0.9), 2),
            "max": max(turn_counts) if turn_counts else 0,
            "buckets": buckets,
        },
        "short_turns": {
            "confirm_replies": confirm_turns,
            "confirm_ratio": round(confirm_turns / total_turns, 3) if total_turns else 0.0,
            "substantive_short": substantive_short_turns,
            "substantive_short_ratio": round(substantive_short_turns / total_turns, 3) if total_turns else 0.0,
        },
        "corrections": {
            "turns_with_signals": correction_turns,
            "turn_ratio": round(correction_turns / total_turns, 3) if total_turns else 0.0,
            "sessions_with_signals": len(high_rework_sessions),
            "signal_breakdown": dict(signal_counter.most_common()),
            "themes": sorted(
                [{"theme": k, **v} for k, v in theme_stats.items()],
                key=lambda x: (x["correction_turns"], x["sessions"]),
                reverse=True,
            ),
        },
        "long_sessions": [_brief(r) for r in long_sessions[:10]],
        "high_rework_sessions": [_brief(r) for r in high_rework_sessions[:10]],
    }


def format_stats_markdown(stats: dict) -> str:
    turns = stats["turns"]
    short = stats["short_turns"]
    corr = stats["corrections"]
    span = stats["time_span"]
    lines = [
        "# 会话定量统计报告",
        "",
        f"- 发现模式：`{stats['discovery_mode']}`",
        (
            "- 来源分布：" + "，".join(f"`{k}`: {v} 条" for k, v in stats["source_breakdown"].items())
            if stats.get("source_breakdown")
            else "- 来源分布：无"
        ),
        f"- 扫描会话：{stats['scanned_sessions']} 条（有效 transcript：{stats['valid_transcripts']} 条，缺失/空：{stats['missing_transcripts']} 条）",
        f"- 时间跨度：{span['start'] or '-'} ~ {span['end'] or '-'}",
        "",
        "## 轮数分布（按用户发言轮次计）",
        "",
        f"- 总轮数：{turns['total']}｜均值：{turns['mean']}｜中位数：{turns['median']}｜P90：{turns['p90']}｜最大：{turns['max']}",
        "- 分桶：" + "，".join(f"`{k}` 轮：{v} 条" for k, v in turns["buckets"].items()),
        "",
        f"## 短指令拆分（≤ {stats['thresholds']['short_chars']} 字符）",
        "",
        f"- 确认/继续类短回复（如 `1`、`继续`、`ok`）：{short['confirm_replies']} 轮（占比 {short['confirm_ratio']:.1%}）",
        f"- 实质短指令（非确认类）：{short['substantive_short']} 轮（占比 {short['substantive_short_ratio']:.1%}）",
        "",
        "## 纠偏/返工信号",
        "",
        f"- 命中轮次：{corr['turns_with_signals']} / {turns['total']} 轮（{corr['turn_ratio']:.1%}），涉及 {corr['sessions_with_signals']} 条会话",
    ]
    if corr["signal_breakdown"]:
        lines.append("- 信号类型：" + "，".join(f"{k}({v})" for k, v in corr["signal_breakdown"].items()))
    if corr["themes"]:
        lines.append("- 高频返工主题：" + "，".join(f"{t['theme']}({t['sessions']}会话/{t['correction_turns']}轮)" for t in corr["themes"][:6]))

    lines.extend(["", f"## 超长会话榜单（> {stats['thresholds']['long_threshold']} 轮）", ""])
    if not stats["long_sessions"]:
        lines.append("- 无")
    else:
        for item in stats["long_sessions"]:
            safe_title = _md_escape_link_text(item["title"])
            lines.append(
                f"- [{item['source']}] [{safe_title}]({item['link']}) — {item['turns']} 轮，纠偏 {item['correction_turns']} 轮，"
                f"工具调用 {item['tool_calls']} 次，压缩 {item['checkpoints']} 次（{item['updated_at']}）"
            )

    lines.extend(["", "## 高返工密度会话排行", ""])
    if not stats["high_rework_sessions"]:
        lines.append("- 无")
    else:
        for item in stats["high_rework_sessions"]:
            safe_title = _md_escape_link_text(item["title"])
            lines.append(
                f"- [{item['source']}] [{safe_title}]({item['link']}) — 纠偏 {item['correction_turns']}/{item['turns']} 轮"
                f"（{item['correction_density']:.0%}）"
            )
            for sample in item["correction_samples"]:
                lines.append(f"  - Turn {sample['turn']} [{','.join(sample['hits'])}]: {sample['excerpt']}")
    return "\n".join(lines)


def build_extract_payload(
    records: list[SessionRecord],
    discovery_mode: str,
    only_corrections: bool,
    max_chars_per_turn: int,
) -> dict:
    sessions_out = []
    for r in records:
        selected_turns = []
        for t in r.user_turns:
            if only_corrections and t.turn_index != 1 and not t.correction_hits:
                continue
            excerpt = t.text
            if max_chars_per_turn > 0 and len(excerpt) > max_chars_per_turn:
                excerpt = excerpt[:max_chars_per_turn] + "…[已截断]"
            selected_turns.append(
                {
                    "turn_index": t.turn_index,
                    "created_at": t.created_at,
                    "char_count": t.char_count,
                    "is_confirm_reply": t.is_confirm_reply,
                    "is_substantive_short": t.is_substantive_short,
                    "correction_hits": t.correction_hits,
                    "truncated_in_log": t.truncated,
                    "text": excerpt,
                }
            )
        sessions_out.append(
            {
                "source": r.source,
                "session_id": r.session_id,
                "title": r.title,
                "link": r.link,
                "created_at": r.created_at,
                "updated_at": r.updated_at,
                "total_turns": r.turn_count,
                "correction_turns": r.correction_turn_count,
                "tool_calls": r.tool_calls,
                "checkpoints": r.checkpoints,
                "has_transcript": r.has_transcript,
                "turns": selected_turns,
            }
        )
    return {
        "discovery_mode": discovery_mode,
        "only_corrections": only_corrections,
        "count": len(sessions_out),
        "sessions": sessions_out,
    }


def format_extract_markdown(payload: dict) -> str:
    lines = [
        "# 会话用户轮次提取",
        "",
        f"- 发现模式：`{payload['discovery_mode']}`｜会话数：{payload['count']}｜仅保留首轮与纠偏轮：`{payload['only_corrections']}`",
    ]
    for s in payload["sessions"]:
        safe_title = _md_escape_link_text(s["title"])
        lines.extend(
            [
                "",
                f"## [{s['source']}] [{safe_title}]({s['link']})",
                f"- ID: `{s['session_id']}`｜轮数：{s['total_turns']}｜纠偏命中：{s['correction_turns']}｜工具：{s['tool_calls']}｜更新：{s['updated_at'] or '-'}",
            ]
        )
        if not s["has_transcript"]:
            lines.append("- *无会话日志*")
            continue
        for t in s["turns"]:
            tags = []
            if t["turn_index"] == 1:
                tags.append("首轮")
            if t["correction_hits"]:
                tags.append("纠偏:" + ",".join(t["correction_hits"]))
            if t["is_confirm_reply"]:
                tags.append("确认回复")
            elif t["is_substantive_short"]:
                tags.append("短指令")
            badge = f" [{' | '.join(tags)}]" if tags else ""
            body = t["text"].replace("\n", " ")
            lines.append(f"- **Turn {t['turn_index']}**{badge}: {body}")
    return "\n".join(lines)


def _split_sections(content: str) -> list[dict]:
    """Split markdown by level-2 headings outside fenced code blocks."""
    sections: list[dict] = []
    current_title = "(preamble)"
    current_lines: list[str] = []
    in_fence = False
    for line in content.splitlines(keepends=True):
        stripped = line.lstrip()
        if stripped.startswith(("```", "~~~")):
            in_fence = not in_fence
        m = None if in_fence else HEADING_RE.match(line.rstrip("\r\n"))
        if m:
            if current_lines:
                text = "".join(current_lines)
                sections.append({"heading": current_title, "bytes": len(text.encode("utf-8")), "lines": len(current_lines)})
            current_title = m.group(1).strip()
            current_lines = [line]
        else:
            current_lines.append(line)
    if current_lines:
        text = "".join(current_lines)
        sections.append({"heading": current_title, "bytes": len(text.encode("utf-8")), "lines": len(current_lines)})
    return sections


def _inspect_mount_symlink(path: Path) -> dict:
    exists = path.exists() or path.is_symlink()
    is_symlink = path.is_symlink()
    resolved = str(path.resolve()) if path.exists() else ""
    broken = is_symlink and not path.exists()
    if is_symlink:
        kind = "symlink"
    elif path.is_file():
        kind = "file"
    elif path.is_dir():
        kind = "directory"
    else:
        kind = "missing"
    return {
        "path": str(path),
        "kind": kind,
        "exists": exists,
        "broken": broken,
        "resolved": resolved,
        "bytes": path.resolve().stat().st_size if path.exists() and path.resolve().is_file() else 0,
    }


def _inspect_claude_mount(path: Path, home: Path) -> dict:
    if not path.exists() and not path.is_symlink():
        return {"path": str(path), "kind": "missing", "exists": False, "broken": False, "resolved": "", "bytes": 0}
    if path.is_symlink():
        return _inspect_mount_symlink(path)
    if path.is_dir():
        return {"path": str(path), "kind": "directory", "exists": True, "broken": False, "resolved": str(path.resolve()), "bytes": 0}
    content = path.read_text(encoding="utf-8", errors="replace")
    non_empty_lines = [line.strip() for line in content.splitlines() if line.strip()]
    stripped = "\n".join(non_empty_lines)
    ref_target = ""
    broken = False
    kind = "inline_file"
    if non_empty_lines and non_empty_lines[0].startswith("@"):
        raw_ref = non_empty_lines[0][1:].strip()
        ref_path = (home / raw_ref[2:]) if raw_ref.startswith("~/") else (path.parent / raw_ref)
        if ref_path.exists():
            ref_target = str(ref_path.resolve())
        else:
            broken = True
        kind = "at_include" if len(non_empty_lines) == 1 else "mixed_at_include"
    return {
        "path": str(path),
        "kind": kind,
        "exists": True,
        "broken": broken,
        "raw_content": stripped,
        "resolved": ref_target if kind == "at_include" else "",
        "bytes": len(content.encode("utf-8")),
    }


def inspect_rules(root_agents: Optional[Path] = None, home: Optional[Path] = None) -> dict:
    """Inspect root AGENTS.md byte budget and agy/Codex/Claude mount consistency."""
    home_dir = (home or Path.home()).expanduser()
    canonical_link = (root_agents or (home_dir / ".agents/AGENTS.md")).expanduser()
    canonical_exists = canonical_link.exists() and canonical_link.resolve().is_file()
    canonical_resolved = str(canonical_link.resolve()) if canonical_exists else ""
    content = canonical_link.read_text(encoding="utf-8", errors="replace") if canonical_exists else ""
    total_bytes = len(content.encode("utf-8"))

    if not canonical_exists:
        budget_status = "missing"
    elif total_bytes < 10 * 1024:
        budget_status = "healthy (<10 KiB)"
    elif total_bytes <= 16 * 1024:
        budget_status = "warning (10-16 KiB)"
    else:
        budget_status = "over_budget (>16 KiB)"

    agy_mount = _inspect_mount_symlink(home_dir / ".gemini/config/AGENTS.md")
    gemini_legacy = home_dir / ".gemini/GEMINI.md"
    gemini_legacy_bytes = gemini_legacy.stat().st_size if gemini_legacy.is_file() else 0
    codex_mount = _inspect_mount_symlink(home_dir / ".codex/AGENTS.md")
    claude_mount = _inspect_claude_mount(home_dir / ".claude/CLAUDE.md", home_dir)

    mounts = {
        "agy": {
            **agy_mount,
            "aligned": bool(canonical_resolved and agy_mount["resolved"] == canonical_resolved),
            "legacy_gemini_md": str(gemini_legacy),
            "legacy_gemini_md_bytes": gemini_legacy_bytes,
            "legacy_conflict": gemini_legacy_bytes > 0,
        },
        "codex": {
            **codex_mount,
            "aligned": bool(canonical_resolved and codex_mount["resolved"] == canonical_resolved),
        },
        "claude": {
            **claude_mount,
            "aligned": bool(canonical_resolved and claude_mount["resolved"] == canonical_resolved),
        },
    }
    all_aligned = all(m["aligned"] and not m.get("broken") for m in mounts.values())

    return {
        "root_agents": {
            "path": str(canonical_link),
            "exists": canonical_exists,
            "is_symlink": canonical_link.is_symlink(),
            "resolved": canonical_resolved,
            "bytes": total_bytes,
            "chars": len(content),
            "lines": len(content.splitlines()),
            "budget_status": budget_status,
            "codex_combined_limit_bytes": 32 * 1024,
            "sections": _split_sections(content),
        },
        "mounts": mounts,
        "all_aligned": all_aligned,
    }


def format_rules_markdown(report: dict) -> str:
    root = report["root_agents"]
    mounts = report["mounts"]
    lines = [
        "# 全局规则挂载与字节预算体检",
        "",
        "## Root AGENTS.md",
        f"- 入口路径：`{root['path']}`（symlink={root['is_symlink']}）",
        f"- 规范源文件：`{root['resolved'] or 'MISSING'}`",
        f"- 体积：{root['bytes']} bytes（{root['bytes'] / 1024:.2f} KiB）｜{root['chars']} 字符｜{root['lines']} 行",
        f"- 预算健康度：**{root['budget_status']}**（Codex 全局+项目文档合并默认上限 32 KiB）",
        "",
        "### 各小节字节占用",
    ]
    for sec in root["sections"]:
        lines.append(f"- `{sec['heading']}`: {sec['bytes']} bytes（{sec['lines']} 行）")

    lines.extend(["", "## 三端挂载链路检查", ""])
    for tool in ("agy", "codex", "claude"):
        m = mounts[tool]
        status = "对齐" if m["aligned"] and not m.get("broken") else "异常/未对齐"
        extra = ""
        if tool == "agy" and m.get("legacy_conflict"):
            extra = f"；警告：`{m['legacy_gemini_md']}` 非空（{m['legacy_gemini_md_bytes']} bytes）可能产生额外注入"
        lines.append(
            f"- **{tool}**: `{m['path']}` [{m['kind']}] -> `{m['resolved'] or 'MISSING'}` — **{status}**{extra}"
        )
    lines.append(f"- 总结：三端是否共用同一规范源：**{'是' if report['all_aligned'] else '否（需检查分叉）'}**")
    return "\n".join(lines)


def inspect_project(
    project_root: Optional[Path] = None,
    root_agents: Optional[Path] = None,
    home: Optional[Path] = None,
) -> dict:
    """Inspect project-level AGENTS.md / CLAUDE.md consistency and combined byte budget."""
    home_dir = (home or Path.home()).expanduser()
    proj_dir = (project_root or Path.cwd()).expanduser().resolve()
    if not proj_dir.is_dir():
        raise ValueError(f"项目根目录不存在或不是目录：{proj_dir}")
    proj_agents = proj_dir / "AGENTS.md"
    proj_broken = proj_agents.is_symlink() and not proj_agents.exists()
    proj_exists = proj_agents.exists() and proj_agents.resolve().is_file()
    proj_resolved = str(proj_agents.resolve()) if proj_exists else ""
    proj_content = proj_agents.read_text(encoding="utf-8", errors="replace") if proj_exists else ""
    proj_bytes = len(proj_content.encode("utf-8"))

    claude_mount = _inspect_claude_mount(proj_dir / "CLAUDE.md", home_dir)
    if claude_mount["kind"] == "missing":
        claude_aligned = True
        claude_status = "absent (ok)"
    elif proj_exists and claude_mount["resolved"] == proj_resolved and not claude_mount.get("broken"):
        claude_aligned = True
        claude_status = "aligned"
    else:
        claude_aligned = False
        claude_status = "diverged"

    global_link = (root_agents or (home_dir / ".agents/AGENTS.md")).expanduser()
    global_exists = global_link.exists() and global_link.resolve().is_file()
    global_resolved = str(global_link.resolve()) if global_exists else ""
    global_bytes = len(global_link.read_text(encoding="utf-8", errors="replace").encode("utf-8")) if global_exists else 0

    limit_bytes = 32 * 1024
    combined_bytes = global_bytes + proj_bytes
    remaining_bytes = limit_bytes - combined_bytes
    if combined_bytes < 24 * 1024:
        budget_status = "healthy (<24 KiB / 32 KiB)"
    elif combined_bytes <= limit_bytes:
        budget_status = "warning (24-32 KiB / 32 KiB)"
    else:
        budget_status = "over_budget (>32 KiB)"

    return {
        "project_root": str(proj_dir),
        "project_agents": {
            "path": str(proj_agents),
            "exists": proj_exists,
            "is_symlink": proj_agents.is_symlink(),
            "broken": proj_broken,
            "resolved": proj_resolved,
            "bytes": proj_bytes,
            "chars": len(proj_content),
            "lines": len(proj_content.splitlines()),
            "sections": _split_sections(proj_content),
        },
        "claude_md": {
            **claude_mount,
            "aligned": claude_aligned,
            "status": claude_status,
        },
        "global_agents": {
            "path": str(global_link),
            "exists": global_exists,
            "resolved": global_resolved,
            "bytes": global_bytes,
        },
        "budget": {
            "project_bytes": proj_bytes,
            "global_bytes": global_bytes,
            "combined_bytes": combined_bytes,
            "codex_combined_limit_bytes": limit_bytes,
            "remaining_bytes": remaining_bytes,
            "status": budget_status,
        },
        "all_ok": (not proj_broken) and claude_aligned and combined_bytes <= limit_bytes,
    }


def format_project_markdown(report: dict) -> str:
    proj = report["project_agents"]
    claude = report["claude_md"]
    glob = report["global_agents"]
    budget = report["budget"]
    lines = [
        "# 项目级规则挂载与字节预算体检",
        "",
        f"- 项目根目录：`{report['project_root']}`",
        "",
        "## 项目 AGENTS.md",
    ]
    if proj["exists"]:
        lines.extend(
            [
                f"- 入口路径：`{proj['path']}`（symlink={proj['is_symlink']}）",
                f"- 规范源文件：`{proj['resolved']}`",
                f"- 体积：{proj['bytes']} bytes（{proj['bytes'] / 1024:.2f} KiB）｜{proj['chars']} 字符｜{proj['lines']} 行",
                "",
                "### 各小节字节占用",
            ]
        )
        for sec in proj["sections"]:
            lines.append(f"- `{sec['heading']}`: {sec['bytes']} bytes（{sec['lines']} 行）")
    elif proj.get("broken"):
        lines.append(f"- 状态：**失效软链（broken symlink）**（`{proj['path']}` 指向的目标不存在）")
    else:
        lines.append(f"- 状态：**缺失**（`{proj['path']}` 尚不存在，可在提案中给出新建 diff）")

    lines.extend(["", "## 项目 CLAUDE.md 一致性"])
    if claude["status"] == "absent (ok)":
        lines.append(f"- `{claude['path']}`：不存在（正常，不强制要求）")
    elif claude["status"] == "aligned":
        lines.append(f"- `{claude['path']}` [{claude['kind']}] -> `{claude['resolved']}` — **已与 AGENTS.md 对齐**")
    else:
        lines.append(
            f"- `{claude['path']}` [{claude['kind']}] -> `{claude['resolved'] or 'UNRESOLVED'}` — **异常/未对齐**（建议改为软链或单行 `@AGENTS.md`）"
        )

    lines.extend(
        [
            "",
            "## 全局 + 项目合并字节预算",
            f"- 全局 Root AGENTS.md：`{glob['resolved'] or glob['path']}`（{budget['global_bytes']} bytes / {budget['global_bytes'] / 1024:.2f} KiB）",
            f"- 项目 AGENTS.md：{budget['project_bytes']} bytes（{budget['project_bytes'] / 1024:.2f} KiB）",
            f"- 合并体积：**{budget['combined_bytes']} bytes（{budget['combined_bytes'] / 1024:.2f} KiB）**｜剩余额度：{budget['remaining_bytes']} bytes（上限 32 KiB）",
            f"- 预算健康度：**{budget['status']}**",
        ]
    )
    return "\n".join(lines)


def _load_and_parse(
    adapter: SessionSourceAdapter,
    limit: int,
    include_archived: bool,
    include_self: bool,
    project_id: Optional[str],
    session_ids: Optional[list[str]],
    short_chars: int,
    resolve_full: bool,
    project_root: Optional[str] = None,
) -> tuple[list[SessionRecord], str]:
    kwargs: dict[str, object] = {
        "limit": limit,
        "include_archived": include_archived,
        "include_self": include_self,
        "project_id": project_id,
        "session_ids": session_ids,
    }
    if project_root is not None:
        kwargs["project_root"] = project_root
    records, mode = adapter.list_sessions(**kwargs)
    for rec in records:
        adapter.load_session_detail(rec, short_chars=short_chars, resolve_full=resolve_full)
    return records, mode


def load_all_sources(
    limit: int,
    include_archived: bool,
    include_self: bool,
    project_id: Optional[str],
    session_ids: Optional[list[str]],
    short_chars: int,
    resolve_full: bool,
    adapters: Optional[dict[str, SessionSourceAdapter]] = None,
    project_root: Optional[str] = None,
) -> tuple[list[SessionRecord], str]:
    """Query all available adapters and merge records newest-first up to limit."""
    registry = adapters if adapters is not None else build_adapters()
    combined: list[SessionRecord] = []
    mode_parts: list[str] = []
    for name, adapter in registry.items():
        if not adapter.implemented or not adapter.is_available():
            continue
        # When both project_root and project_id are passed in --source all mode,
        # keep project_id scoped to agy so Codex/Claude filter cleanly by project_root.
        adapter_project_id = project_id if (not project_root or name == "agy") else None
        recs, mode = _load_and_parse(
            adapter=adapter,
            limit=limit,
            include_archived=include_archived,
            include_self=include_self,
            project_id=adapter_project_id,
            session_ids=session_ids,
            short_chars=short_chars,
            resolve_full=resolve_full,
            project_root=project_root,
        )
        mode_parts.append(f"{name}:{mode}({len(recs)})")
        combined.extend(recs)
    if not mode_parts:
        raise RuntimeError("未找到可用的会话数据源（检查 agy / ~/.codex / ~/.claude 会话目录）")
    combined.sort(key=lambda r: _parse_iso_timestamp(r.updated_at or r.created_at or ""), reverse=True)
    if not session_ids:
        combined = combined[:limit]
    return combined, f"all ({', '.join(mode_parts)})"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Read-only conversation scanner, stats calculator, and AGENTS.md mount checker."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def add_common_query_args(p: argparse.ArgumentParser, default_limit: int) -> None:
        p.add_argument("--source", choices=("auto", "agy", "codex", "claude", "all"), default="auto")
        p.add_argument("--limit", type=int, default=default_limit)
        p.add_argument("--include-archived", action="store_true")
        p.add_argument("--include-self", action="store_true")
        p.add_argument("--project-id", default=None)
        p.add_argument("--project-root", default=None)
        p.add_argument("--format", choices=("markdown", "json"), default="markdown")

    p_stats = sub.add_parser("stats", help="Compute quantitative session statistics.")
    add_common_query_args(p_stats, default_limit=50)
    p_stats.add_argument("--long-threshold", type=int, default=12)
    p_stats.add_argument("--short-chars", type=int, default=20)

    p_extract = sub.add_parser("extract", help="Extract user turns and correction signals.")
    add_common_query_args(p_extract, default_limit=30)
    p_extract.add_argument("--session-ids", nargs="+", default=None)
    p_extract.add_argument("--only-corrections", action="store_true")
    p_extract.add_argument("--max-chars-per-turn", type=int, default=400)
    p_extract.add_argument("--resolve-full", action="store_true")
    p_extract.add_argument("--short-chars", type=int, default=20)

    p_rules = sub.add_parser("check-rules", help="Check root AGENTS.md byte budget and tool mounts.")
    p_rules.add_argument("--root-agents", default=None)
    p_rules.add_argument("--format", choices=("markdown", "json"), default="markdown")

    p_project = sub.add_parser("check-project", help="Check project AGENTS.md / CLAUDE.md consistency and combined budget.")
    p_project.add_argument("--project-root", default=".")
    p_project.add_argument("--root-agents", default=None)
    p_project.add_argument("--format", choices=("markdown", "json"), default="markdown")

    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "check-rules":
            root_path = Path(args.root_agents).expanduser() if args.root_agents else None
            report = inspect_rules(root_agents=root_path)
            if args.format == "json":
                print(json.dumps(report, ensure_ascii=False, indent=2))
            else:
                print(format_rules_markdown(report))
            return 0

        if args.command == "check-project":
            proj_path = Path(args.project_root).expanduser() if args.project_root else None
            root_path = Path(args.root_agents).expanduser() if args.root_agents else None
            report = inspect_project(project_root=proj_path, root_agents=root_path)
            if args.format == "json":
                print(json.dumps(report, ensure_ascii=False, indent=2))
            else:
                print(format_project_markdown(report))
            return 0

        if args.limit <= 0:
            raise ValueError("--limit 必须大于 0")
        if args.short_chars <= 0:
            raise ValueError("--short-chars 必须大于 0")
        if args.command == "stats" and args.long_threshold <= 0:
            raise ValueError("--long-threshold 必须大于 0")

        if args.source == "all":
            if args.command == "stats":
                records, mode = load_all_sources(
                    limit=args.limit,
                    include_archived=args.include_archived,
                    include_self=args.include_self,
                    project_id=args.project_id,
                    session_ids=None,
                    short_chars=args.short_chars,
                    resolve_full=False,
                    project_root=args.project_root,
                )
            else:
                records, mode = load_all_sources(
                    limit=args.limit,
                    include_archived=args.include_archived,
                    include_self=args.include_self,
                    project_id=args.project_id,
                    session_ids=args.session_ids,
                    short_chars=args.short_chars,
                    resolve_full=args.resolve_full,
                    project_root=args.project_root,
                )
        else:
            adapter = select_adapter(args.source)
            records, mode = _load_and_parse(
                adapter=adapter,
                limit=args.limit,
                include_archived=args.include_archived,
                include_self=args.include_self,
                project_id=args.project_id,
                session_ids=None if args.command == "stats" else args.session_ids,
                short_chars=args.short_chars,
                resolve_full=False if args.command == "stats" else args.resolve_full,
                project_root=args.project_root,
            )

        if args.command == "stats":
            stats = compute_stats(
                records,
                discovery_mode=mode,
                long_threshold=args.long_threshold,
                short_chars=args.short_chars,
            )
            if args.format == "json":
                print(json.dumps(stats, ensure_ascii=False, indent=2))
            else:
                print(format_stats_markdown(stats))
            return 0

        if args.command == "extract":
            payload = build_extract_payload(
                records,
                discovery_mode=mode,
                only_corrections=args.only_corrections,
                max_chars_per_turn=args.max_chars_per_turn,
            )
            if args.format == "json":
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            else:
                print(format_extract_markdown(payload))
            return 0
    except (ValueError, NotImplementedError, RuntimeError, OSError) as error:
        print(f"ERROR {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
