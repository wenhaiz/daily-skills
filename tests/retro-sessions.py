"""Unit tests for retro_sessions.py and install.py platform support."""

from __future__ import annotations

import importlib
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import install as install_mod  # noqa: E402
import retro_sessions  # noqa: E402


class RetroSessionsTests(unittest.TestCase):
    def test_clean_user_content_extracts_tag_and_strips_metadata(self):
        wrapped = (
            "<USER_REQUEST>\n帮我检查一下登录流程\n</USER_REQUEST>\n"
            "<ADDITIONAL_METADATA>\ntime: 2026-12-08\n</ADDITIONAL_METADATA>"
        )
        self.assertEqual(retro_sessions.clean_user_content(wrapped), "帮我检查一下登录流程")

        plain = "直接修一下报错\n<ADDITIONAL_METADATA>ignored</ADDITIONAL_METADATA>"
        self.assertEqual(retro_sessions.clean_user_content(plain), "直接修一下报错")

    def test_parse_transcript_handles_corrupt_lines_and_recovers_full_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            brain = Path(tmp) / "brain"
            logs = brain / "conv-1" / ".system_generated/logs"
            logs.mkdir(parents=True)

            tx_lines = [
                json.dumps(
                    {
                        "step_index": "0",
                        "type": "USER_INPUT",
                        "created_at": "2026-12-08T01:00:00Z",
                        "truncated_fields": ["content"],
                        "content": "<USER_REQUEST>\n被截断的开头",
                    }
                ),
                "{bad json line",
                "[]",
                "null",
                json.dumps(
                    {
                        "step_index": "1",
                        "type": "PLANNER_RESPONSE",
                        "tool_calls": [{"name": "read_file"}, {"name": "run_command"}],
                    }
                ),
                json.dumps(
                    {
                        "step_index": "2",
                        "type": "USER_INPUT",
                        "created_at": "2026-12-08T01:02:00Z",
                        "content": "<USER_REQUEST>\n1\n</USER_REQUEST>",
                    }
                ),
                json.dumps(
                    {
                        "step_index": "3",
                        "type": "USER_INPUT",
                        "created_at": "2026-12-08T01:03:00Z",
                        "content": "<USER_REQUEST>\n不对，改错了，重新检查\n</USER_REQUEST>",
                    }
                ),
                json.dumps({"step_index": "4", "type": "CHECKPOINT"}),
                json.dumps({"step_index": "5", "type": "ERROR_MESSAGE"}),
            ]
            (logs / "transcript.jsonl").write_text("\n".join(tx_lines), encoding="utf-8")

            full_lines = [
                json.dumps(
                    {
                        "step_index": "0",
                        "type": "USER_INPUT",
                        "content": "<USER_REQUEST>\n重来一次：请帮我检查是不是有遗漏\n</USER_REQUEST>",
                    }
                )
            ]
            (logs / "transcript_full.jsonl").write_text("\n".join(full_lines), encoding="utf-8")

            adapter = retro_sessions.AgySessionAdapter(brain_dir=brain, env={})
            records, mode = adapter.list_sessions(limit=10)
            self.assertTrue(mode.startswith("brain_fallback"))
            self.assertEqual(len(records), 1)

            detail = adapter.load_session_detail(records[0], short_chars=20, resolve_full=True)
            self.assertEqual(detail.turn_count, 3)
            self.assertEqual(detail.parse_errors, 3)
            self.assertEqual(detail.planner_responses, 1)
            self.assertEqual(detail.tool_calls, 2)
            self.assertEqual(detail.checkpoints, 1)
            self.assertEqual(detail.errors, 1)
            self.assertEqual(detail.user_turns[0].text, "重来一次：请帮我检查是不是有遗漏")
            self.assertEqual(detail.user_turns[0].correction_hits, [])  # Turn 1 never counts as correction
            self.assertFalse(detail.user_turns[0].truncated)
            self.assertTrue(detail.user_turns[1].is_confirm_reply)
            self.assertFalse(detail.user_turns[1].is_substantive_short)
            self.assertIn("否定/纠偏", detail.user_turns[2].correction_hits)
            self.assertIn("重来/回退", detail.user_turns[2].correction_hits)

    def test_compute_stats_buckets_p90_and_short_turn_split(self):
        records = []
        turn_lengths = [2, 5, 10, 14]
        for idx, count in enumerate(turn_lengths):
            turns = []
            for t in range(1, count + 1):
                if t == 2:
                    text = "1"
                elif t == 3:
                    text = "换个写法"
                elif t == 4:
                    text = "不对，不是这个意思"
                else:
                    text = "这是一条超过二十个字符的正常详细任务指令说明文字"
                turns.append(retro_sessions.classify_user_turn(t, str(t), "2026-12-08T01:00:00Z", text, short_chars=20))
            records.append(
                retro_sessions.SessionRecord(
                    source="agy",
                    session_id=f"s-{idx}",
                    title=f"Bug修复-{idx}",
                    link=f"conversation://s-{idx}",
                    created_at="2026-12-08T01:00:00Z",
                    updated_at="2026-12-08T02:00:00Z",
                    project_id="p",
                    run_state="RUN_STATE_IDLE",
                    archived=False,
                    has_transcript=True,
                    transcript_path=None,
                    discovery_mode="conversation_service",
                    user_turns=turns,
                )
            )

        stats = retro_sessions.compute_stats(records, "conversation_service", long_threshold=12, short_chars=20)
        self.assertEqual(stats["turns"]["buckets"], {"1-3": 1, "4-8": 1, "9-12": 1, ">12": 1})
        self.assertAlmostEqual(stats["turns"]["p90"], 12.8, places=2)
        self.assertEqual(stats["short_turns"]["confirm_replies"], 4)
        self.assertEqual(stats["short_turns"]["substantive_short"], 6)
        self.assertEqual(len(stats["long_sessions"]), 1)
        self.assertEqual(stats["long_sessions"][0]["session_id"], "s-3")

        stats_8 = retro_sessions.compute_stats(records, "conversation_service", long_threshold=8, short_chars=20)
        self.assertEqual(stats_8["turns"]["buckets"], {"1-3": 1, "4-8": 1, ">8": 2})

        turn = retro_sessions.classify_user_turn(2, "2", "", "构建失败原因是不是一样的，别急", short_chars=20)
        self.assertEqual(turn.correction_hits, [])

    def test_inspect_rules_aligned_and_diverged(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            canonical = home / "dotfiles/AGENTS.md"
            canonical.parent.mkdir(parents=True)
            canonical.write_text("## 通用\n- 规则一\n", encoding="utf-8")

            (home / ".agents").mkdir()
            (home / ".agents/AGENTS.md").symlink_to(canonical)
            (home / ".gemini/config").mkdir(parents=True)
            (home / ".gemini/config/AGENTS.md").symlink_to(canonical)
            (home / ".codex").mkdir()
            (home / ".codex/AGENTS.md").symlink_to(canonical)
            (home / ".claude").mkdir()
            (home / ".claude/CLAUDE.md").write_text("@~/.codex/AGENTS.md\n", encoding="utf-8")

            aligned_report = retro_sessions.inspect_rules(home=home)
            self.assertTrue(aligned_report["all_aligned"])
            self.assertEqual(aligned_report["root_agents"]["budget_status"], "healthy (<10 KiB)")

            # Diverge codex mount, add mixed Claude content and legacy GEMINI.md
            (home / ".codex/AGENTS.md").unlink()
            (home / ".codex/AGENTS.md").write_text("other", encoding="utf-8")
            (home / ".claude/CLAUDE.md").write_text("@~/.codex/AGENTS.md\nextra private rule\n", encoding="utf-8")
            (home / ".gemini/GEMINI.md").write_text("legacy", encoding="utf-8")

            diverged_report = retro_sessions.inspect_rules(home=home)
            self.assertFalse(diverged_report["all_aligned"])
            self.assertFalse(diverged_report["mounts"]["codex"]["aligned"])
            self.assertFalse(diverged_report["mounts"]["claude"]["aligned"])
            self.assertEqual(diverged_report["mounts"]["claude"]["kind"], "mixed_at_include")
            self.assertTrue(diverged_report["mounts"]["agy"]["legacy_conflict"])

            missing_report = retro_sessions.inspect_rules(root_agents=home / "missing/AGENTS.md", home=home)
            self.assertEqual(missing_report["root_agents"]["budget_status"], "missing")

    def test_service_listing_blank_title_and_cli_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            adapter = retro_sessions.AgySessionAdapter(
                brain_dir=Path(tmp),
                env={"ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9999", "ANTIGRAVITY_CSRF_TOKEN": "tok", "ANTIGRAVITY_CONVERSATION_ID": "self-id"},
            )
            pages = [
                {
                    "conversations": [
                        {"id": "self-id", "annotations": {"title": "self"}},
                        {"id": "c1", "annotations": {"title": "   "}, "state": {"summary": "Fallback Title"}},
                    ],
                    "nextPageToken": "p2",
                },
                {
                    "conversations": [
                        {"id": "c2", "annotations": {"title": "   "}, "state": {"summary": "  "}},
                    ],
                    "nextPageToken": "",
                },
            ]
            with mock.patch.object(adapter, "_call_service", side_effect=pages):
                records, mode = adapter.list_sessions(limit=5)
            self.assertEqual(mode, "conversation_service")
            self.assertEqual([r.session_id for r in records], ["c1", "c2"])
            self.assertEqual(records[0].title, "Fallback Title")
            self.assertEqual(records[1].title, "c2")

        self.assertEqual(retro_sessions.main(["stats", "--limit", "0"]), 1)
        self.assertEqual(retro_sessions.main(["stats", "--long-threshold", "0"]), 1)

    def test_codex_sqlite_and_rollout_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            codex_dir = Path(tmp) / ".codex"
            codex_dir.mkdir()
            state_db = codex_dir / "state_5.sqlite"
            history_db = codex_dir / "thread_history_1.sqlite"

            con = sqlite3.connect(state_db)
            con.execute(
                "CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT, created_at INTEGER, "
                "updated_at INTEGER, source TEXT, cwd TEXT, title TEXT, first_user_message TEXT, "
                "has_user_event INTEGER, archived INTEGER)"
            )
            con.execute(
                "INSERT INTO threads VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ("t-main", str(codex_dir / "sessions/rollout-main.jsonl"), 1794279600, 1794279700, "vscode", "/proj/a", "修复登录", "帮我看登录", 1, 1),
            )
            con.execute(
                "INSERT INTO threads VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ("t-sub", "", 1794279800, 1794279900, '{"subagent":{"other":"guardian"}}', "/proj/a", "Guardian", "", 0, 1),
            )
            con.commit()
            con.close()

            hcon = sqlite3.connect(history_db)
            hcon.execute(
                "CREATE TABLE thread_items (thread_id TEXT, rollout_ordinal INTEGER, created_at_ms INTEGER, item_type TEXT, item_json TEXT)"
            )
            hcon.executemany(
                "INSERT INTO thread_items VALUES (?, ?, ?, ?, ?)",
                [
                    (
                        "t-main",
                        1,
                        1794279610000,
                        "userMessage",
                        json.dumps({"type": "userMessage", "content": [{"type": "text", "text": "# Context\n\n## My request for Codex:\n修复登录页问题"}]}),
                    ),
                    ("t-main", 2, 1794279620000, "commandExecution", "{}"),
                    ("t-main", 3, 1794279630000, "agentMessage", "{}"),
                    ("t-main", 4, 1794279640000, "contextCompaction", "{}"),
                    (
                        "t-main",
                        5,
                        1794279650000,
                        "userMessage",
                        json.dumps({"type": "userMessage", "content": [{"type": "text", "text": "不对，重新改"}]}),
                    ),
                ],
            )
            hcon.commit()
            hcon.close()

            adapter = retro_sessions.CodexSessionAdapter(codex_dir=codex_dir, env={})
            records, mode = adapter.list_sessions(limit=10)
            self.assertEqual(mode, "codex_sqlite")
            self.assertEqual([r.session_id for r in records], ["t-main"])

            detail = adapter.load_session_detail(records[0], short_chars=20)
            self.assertEqual(detail.turn_count, 2)
            self.assertEqual(detail.user_turns[0].text, "修复登录页问题")
            self.assertEqual(detail.user_turns[0].correction_hits, [])
            self.assertIn("否定/纠偏", detail.user_turns[1].correction_hits)
            self.assertEqual(detail.planner_responses, 1)
            self.assertEqual(detail.tool_calls, 1)
            self.assertEqual(detail.checkpoints, 1)

            # Fallback to rollout (.jsonl and .jsonl.zst), including newer item_completed/UserMessage
            state_db.unlink()
            history_db.unlink()
            sess_dir = codex_dir / "sessions/2026/11"
            sess_dir.mkdir(parents=True)
            rollout_plain = sess_dir / "rollout-2026-11-10T10-00-00-t-roll.jsonl"
            rollout_lines = [
                json.dumps({"type": "session_meta", "timestamp": "2026-11-10T10:00:00Z", "payload": {"id": "t-roll", "cwd": "/proj/my_app", "source": "cli"}}),
                json.dumps({"type": "event_msg", "ordinal": 1, "timestamp": "2026-11-10T10:00:01Z", "payload": {"type": "user_message", "message": "检查脚本"}}),
                json.dumps({"type": "response_item", "payload": {"type": "function_call"}}),
                json.dumps({"type": "response_item", "payload": {"type": "message", "role": "assistant"}}),
                json.dumps({"type": "event_msg", "payload": {"type": "context_compacted"}}),
            ]
            rollout_plain.write_text("\n".join(rollout_lines), encoding="utf-8")

            rollout_new = sess_dir / "rollout-2026-11-16T10-00-00-t-new.jsonl"
            rollout_new_lines = [
                json.dumps({"type": "session_meta", "timestamp": "2026-11-16T10:00:00Z", "payload": {"id": "t-new", "cwd": "/proj/my_app", "source": "vscode"}}),
                json.dumps({"type": "event_msg", "ordinal": 1, "timestamp": "2026-11-16T10:00:01Z", "payload": {"type": "item_completed", "item": {"type": "UserMessage", "content": [{"type": "text", "text": "## My request for Codex:\n新版 rollout 用户消息"}]}}}),
                json.dumps({"type": "event_msg", "ordinal": 2, "payload": {"type": "item_completed", "item": {"type": "CommandExecution"}}}),
                json.dumps({"type": "event_msg", "ordinal": 3, "payload": {"type": "item_completed", "item": {"type": "AgentMessage"}}}),
                json.dumps({"type": "event_msg", "ordinal": 4, "payload": {"type": "item_completed", "item": {"type": "ContextCompaction"}}}),
                json.dumps({"type": "response_item", "payload": {"type": "function_call"}}),  # should not double-count
            ]
            rollout_new.write_text("\n".join(rollout_new_lines), encoding="utf-8")

            rollout_sub = sess_dir / "rollout-2026-11-10T10-05-00-t-sub.jsonl"
            rollout_sub.write_text(
                json.dumps({"type": "session_meta", "payload": {"id": "t-sub", "source": {"subagent": "review"}}}),
                encoding="utf-8",
            )
            try:
                zstd_mod = importlib.import_module("compression.zstd")
                rollout_zst = sess_dir / "rollout-2026-11-10T10-10-00-t-zst.jsonl.zst"
                zst_lines = [
                    json.dumps({"type": "session_meta", "timestamp": "2026-11-10T10:10:00Z", "payload": {"id": "t-zst", "cwd": "/proj/z", "source": "vscode"}}),
                    json.dumps({"type": "event_msg", "ordinal": 1, "payload": {"type": "user_message", "message": "压缩文件读取测试"}}),
                ]
                with zstd_mod.open(rollout_zst, "wt", encoding="utf-8") as fh:
                    fh.write("\n".join(zst_lines))
                has_zst = True
            except ModuleNotFoundError:
                has_zst = False

            fallback_recs, fmode = adapter.list_sessions(limit=10)
            self.assertTrue(fmode.startswith("codex_rollout_fallback"))
            ids = {r.session_id for r in fallback_recs}
            self.assertIn("t-roll", ids)
            self.assertIn("t-new", ids)
            self.assertNotIn("t-sub", ids)
            if has_zst:
                self.assertIn("t-zst", ids)
            for rec in fallback_recs:
                adapter.load_session_detail(rec)
            by_id = {r.session_id: r for r in fallback_recs}
            self.assertEqual(by_id["t-roll"].user_turns[0].text, "检查脚本")
            self.assertEqual(by_id["t-roll"].tool_calls, 1)
            self.assertEqual(by_id["t-roll"].checkpoints, 1)
            self.assertEqual(by_id["t-new"].user_turns[0].text, "新版 rollout 用户消息")
            self.assertEqual(by_id["t-new"].planner_responses, 1)
            self.assertEqual(by_id["t-new"].tool_calls, 1)
            self.assertEqual(by_id["t-new"].checkpoints, 1)
            if has_zst:
                self.assertEqual(by_id["t-zst"].user_turns[0].text, "压缩文件读取测试")

    def test_codex_sqlite_special_path_and_project_filter_and_per_thread_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Parent dir contains '#' to verify URI encoding keeps SQLite strictly read-only
            codex_dir = Path(tmp) / "dir#special" / ".codex"
            sess_dir = codex_dir / "sessions"
            sess_dir.mkdir(parents=True)
            state_db = codex_dir / "state_5.sqlite"
            history_db = codex_dir / "thread_history_1.sqlite"

            rollout_missing_hist = sess_dir / "rollout-miss.jsonl"
            rollout_missing_hist.write_text(
                "\n".join([
                    json.dumps({"type": "session_meta", "payload": {"id": "t-miss", "cwd": "/proj/my_app", "source": "cli"}}),
                    json.dumps({"type": "event_msg", "payload": {"type": "item_completed", "item": {"type": "UserMessage", "content": [{"type": "text", "text": "按条降级读取"}]}}}),
                ]),
                encoding="utf-8",
            )

            con = sqlite3.connect(state_db)
            con.execute(
                "CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT, created_at INTEGER, "
                "updated_at INTEGER, source TEXT, cwd TEXT, title TEXT, first_user_message TEXT, "
                "has_user_event INTEGER, archived INTEGER)"
            )
            con.execute(
                "INSERT INTO threads VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ("t-miss", str(rollout_missing_hist), 1794279600, 1794279700, "cli", "/proj/my_app", "Missing hist", "按条降级读取", 1, 0),
            )
            con.execute(
                "INSERT INTO threads VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ("t-other", "", 1794279600, 1794279650, "cli", "/proj/myXapp", "Should not match my_app", "hi", 1, 0),
            )
            con.commit()
            con.close()

            hcon = sqlite3.connect(history_db)
            hcon.execute(
                "CREATE TABLE thread_items (thread_id TEXT, rollout_ordinal INTEGER, created_at_ms INTEGER, item_type TEXT, item_json TEXT)"
            )
            hcon.commit()
            hcon.close()

            adapter = retro_sessions.CodexSessionAdapter(codex_dir=codex_dir, env={})
            records, mode = adapter.list_sessions(limit=10, project_id="my_app")
            self.assertEqual(mode, "codex_sqlite")
            self.assertEqual([r.session_id for r in records], ["t-miss"])
            detail = adapter.load_session_detail(records[0])
            self.assertEqual(detail.turn_count, 1)
            self.assertEqual(detail.user_turns[0].text, "按条降级读取")
            # Ensure '#' path did not create a stray file next to 'dir#special'
            self.assertFalse((Path(tmp) / "dir").exists())

    def test_claude_adapter_filters_synthetic_and_subagents(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Ancestor dir named 'subagents' must not filter top-level projects
            claude_dir = Path(tmp) / "subagents" / ".claude"
            proj = claude_dir / "projects/-Users-test-app"
            sub_dir = proj / "sess-1/subagents"
            sub_dir.mkdir(parents=True)

            (sub_dir / "agent-123.jsonl").write_text(
                json.dumps({"type": "user", "sessionId": "agent-123", "message": {"role": "user", "content": "subagent msg"}}),
                encoding="utf-8",
            )
            # Broken symlink in projects dir must not crash scanning
            (proj / "broken-link.jsonl").symlink_to(proj / "does-not-exist.jsonl")
            (proj / "empty.jsonl").write_text("", encoding="utf-8")

            main_log = proj / "sess-1.jsonl"
            lines = [
                json.dumps({"type": "ai-title", "aiTitle": "重构[全局]导航"}),
                "[]",
                json.dumps({"type": "user", "sessionId": "sess-1", "cwd": "/Users/test/app", "timestamp": "2026-11-27T04:00:00Z", "isSidechain": False, "message": {"role": "user", "content": "<command-name>/model</command-name>"}}),
                json.dumps({"type": "user", "sessionId": "sess-1", "cwd": "/Users/test/app", "timestamp": "2026-11-27T04:00:02Z", "isSidechain": False, "message": {"role": "user", "content": "<bash-stderr>err</bash-stderr>"}}),
                json.dumps({"type": "user", "sessionId": "sess-1", "cwd": "/Users/test/app", "timestamp": "2026-11-27T04:00:05Z", "isMeta": True, "message": {"role": "user", "content": "Base directory for this skill..."}}),
                json.dumps({"type": "user", "sessionId": "sess-1", "cwd": "/Users/test/app", "timestamp": "2026-11-27T04:00:10Z", "isSidechain": False, "message": {"role": "user", "content": "<pasted_content id=\"1\">\n按文档重构导航\n</pasted_content><system-reminder>ignored</system-reminder>"}}),
                json.dumps({"type": "assistant", "timestamp": "2026-11-27T04:00:20Z", "message": {"id": "msg_1", "role": "assistant", "content": [{"type": "thinking"}]}}),
                json.dumps({"type": "assistant", "timestamp": "2026-11-27T04:00:21Z", "message": {"id": "msg_1", "role": "assistant", "content": [{"type": "tool_use", "name": "Read"}]}}),
                json.dumps({"type": "assistant", "timestamp": "2026-11-27T04:00:21Z", "isSidechain": True, "message": {"id": "msg_side", "role": "assistant", "content": [{"type": "text", "text": "sidechain"}]}}),
                json.dumps({"type": "assistant", "timestamp": "2026-11-27T04:00:21Z", "isApiErrorMessage": True, "message": {"id": "msg_err", "model": "<synthetic>", "role": "assistant", "content": [{"type": "text", "text": "err"}]}}),
                json.dumps({"type": "user", "sessionId": "sess-1", "timestamp": "2026-11-27T04:00:22Z", "message": {"role": "user", "content": [{"type": "tool_result", "content": "ok"}]}}),
                json.dumps({"type": "system", "subtype": "compact_boundary", "timestamp": "2026-11-27T04:00:30Z"}),
                json.dumps({"type": "user", "sessionId": "sess-1", "timestamp": "2026-11-27T04:00:40Z", "isSidechain": False, "message": {"role": "user", "content": "<task-notification>done</task-notification>"}}),
                json.dumps({"type": "user", "sessionId": "sess-1", "timestamp": "2026-11-27T04:01:00Z", "isSidechain": False, "message": {"role": "user", "content": "不对，不要改这个文件"}}),
            ]
            main_log.write_text("\n".join(lines), encoding="utf-8")

            adapter = retro_sessions.ClaudeSessionAdapter(claude_dir=claude_dir, env={})
            records, mode = adapter.list_sessions(limit=10)
            self.assertEqual(mode, "claude_projects")
            self.assertEqual({r.session_id for r in records}, {"sess-1", "empty"})

            detail = adapter.load_session_detail(next(r for r in records if r.session_id == "sess-1"), short_chars=20)
            self.assertEqual(detail.title, "重构[全局]导航")
            self.assertEqual(detail.turn_count, 2)
            self.assertEqual(detail.user_turns[0].text, "按文档重构导航")
            self.assertIn("否定/纠偏", detail.user_turns[1].correction_hits)
            self.assertEqual(detail.planner_responses, 1)  # deduplicated by msg_1; excludes sidechain & synthetic err
            self.assertEqual(detail.tool_calls, 1)
            self.assertEqual(detail.checkpoints, 1)
            self.assertEqual(detail.errors, 1)
            self.assertEqual(detail.parse_errors, 1)

    def test_auto_source_routing_and_all_sources_merge(self):
        class FakeAdapter(retro_sessions.SessionSourceAdapter):
            def __init__(self, name: str, updated_at: str):
                self.name = name
                self.implemented = True
                self._updated = updated_at

            def is_available(self) -> bool:
                return True

            def list_sessions(self, limit, include_archived=False, include_self=False, project_id=None, session_ids=None):
                return [
                    retro_sessions.SessionRecord(
                        source=self.name,
                        session_id=f"{self.name}-1",
                        title=f"Title [{self.name}]",
                        link=f"{self.name}://1",
                        created_at=self._updated,
                        updated_at=self._updated,
                        project_id="",
                        run_state="",
                        archived=False,
                        has_transcript=True,
                        transcript_path=None,
                        discovery_mode=f"{self.name}_mock",
                    )
                ], f"{self.name}_mock"

            def load_session_detail(self, record, short_chars=20, resolve_full=False):
                record.user_turns = [retro_sessions.classify_user_turn(1, "1", record.updated_at, "详细任务描述大于二十个字符示例文本", short_chars)]
                return record

        fake_registry = {
            "agy": FakeAdapter("agy", "2026-12-08T01:00:00.900Z"),
            "codex": FakeAdapter("codex", "2026-12-08T01:00:00Z"),
            "claude": FakeAdapter("claude", "2026-12-08T08:30:00+08:00"),  # == 00:30 UTC
        }
        # Inner CLI markers win even if ANTIGRAVITY_LS_ADDRESS is inherited from host terminal
        self.assertEqual(
            retro_sessions.select_adapter("auto", adapters=fake_registry, env={"ANTIGRAVITY_LS_ADDRESS": "1:2", "CLAUDECODE": "1"}).name,
            "claude",
        )
        self.assertEqual(
            retro_sessions.select_adapter("auto", adapters=fake_registry, env={"ANTIGRAVITY_LS_ADDRESS": "1:2", "CODEX_THREAD_ID": "abc"}).name,
            "codex",
        )
        self.assertEqual(
            retro_sessions.select_adapter("auto", adapters=fake_registry, env={"ANTIGRAVITY_LS_ADDRESS": "1:2"}).name,
            "agy",
        )
        with self.assertRaises(ValueError):
            retro_sessions.select_adapter("agy", adapters={})

        merged, mode = retro_sessions.load_all_sources(
            limit=3,
            include_archived=False,
            include_self=False,
            project_id=None,
            session_ids=None,
            short_chars=20,
            resolve_full=False,
            adapters=fake_registry,
        )
        self.assertTrue(mode.startswith("all ("))
        # UTC order: agy (01:00:00.900Z) > codex (01:00:00Z) > claude (00:30:00Z)
        self.assertEqual([r.source for r in merged], ["agy", "codex", "claude"])
        md = retro_sessions.format_extract_markdown(retro_sessions.build_extract_payload(merged, mode, False, 100))
        self.assertIn("[Title \\[agy\\]](agy://1)", md)

        # AgyService session_ids fallback must not emit ghost record when ID belongs to another tool
        with tempfile.TemporaryDirectory() as tmp:
            agy = retro_sessions.AgySessionAdapter(
                brain_dir=Path(tmp),
                env={"ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9999", "ANTIGRAVITY_CSRF_TOKEN": "tok"},
            )
            with mock.patch.object(agy, "_call_service", side_effect=OSError("not found")):
                ghost_recs, _ = agy.list_sessions(limit=5, session_ids=["claude-only-id"])
            self.assertEqual(ghost_recs, [])

    def test_inspect_project_claude_alignment_and_combined_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            proj = root / "repo"
            (home / ".agents").mkdir(parents=True)
            proj.mkdir()

            global_agents = home / ".agents/AGENTS.md"
            global_agents.write_text("## 全局\n- 通用规则\n", encoding="utf-8")

            # Missing project AGENTS.md and absent CLAUDE.md
            missing_report = retro_sessions.inspect_project(project_root=proj, home=home)
            self.assertFalse(missing_report["project_agents"]["exists"])
            self.assertEqual(missing_report["claude_md"]["status"], "absent (ok)")
            self.assertTrue(missing_report["all_ok"])

            # Present AGENTS.md, absent CLAUDE.md -> OK
            proj_agents = proj / "AGENTS.md"
            proj_agents.write_text("## 项目约束\n- 规则一\n", encoding="utf-8")
            absent_claude = retro_sessions.inspect_project(project_root=proj, home=home)
            self.assertTrue(absent_claude["project_agents"]["exists"])
            self.assertEqual(absent_claude["claude_md"]["status"], "absent (ok)")
            self.assertEqual(
                absent_claude["budget"]["combined_bytes"],
                absent_claude["budget"]["global_bytes"] + absent_claude["budget"]["project_bytes"],
            )
            self.assertTrue(absent_claude["all_ok"])

            # CLAUDE.md via @AGENTS.md -> aligned
            claude_md = proj / "CLAUDE.md"
            claude_md.write_text("@AGENTS.md\n", encoding="utf-8")
            at_aligned = retro_sessions.inspect_project(project_root=proj, home=home)
            self.assertEqual(at_aligned["claude_md"]["status"], "aligned")
            self.assertTrue(at_aligned["claude_md"]["aligned"])

            # CLAUDE.md via symlink -> aligned
            claude_md.unlink()
            claude_md.symlink_to(proj_agents)
            sym_aligned = retro_sessions.inspect_project(project_root=proj, home=home)
            self.assertEqual(sym_aligned["claude_md"]["status"], "aligned")
            self.assertTrue(sym_aligned["all_ok"])

            # CLAUDE.md mixed content -> diverged
            claude_md.unlink()
            claude_md.write_text("@AGENTS.md\n私有额外内容\n", encoding="utf-8")
            diverged = retro_sessions.inspect_project(project_root=proj, home=home)
            self.assertEqual(diverged["claude_md"]["status"], "diverged")
            self.assertFalse(diverged["claude_md"]["aligned"])
            self.assertFalse(diverged["all_ok"])

            # Warning 24-32 KiB combined budget
            claude_md.unlink()
            proj_agents.write_text("a" * (25 * 1024), encoding="utf-8")
            warn = retro_sessions.inspect_project(project_root=proj, home=home)
            self.assertEqual(warn["budget"]["status"], "warning (24-32 KiB / 32 KiB)")
            self.assertTrue(warn["all_ok"])

            # Over 32 KiB combined budget -> over_budget
            proj_agents.write_text("a" * (33 * 1024), encoding="utf-8")
            over = retro_sessions.inspect_project(project_root=proj, home=home)
            self.assertEqual(over["budget"]["status"], "over_budget (>32 KiB)")
            self.assertFalse(over["all_ok"])
            self.assertIn("项目级规则挂载与字节预算体检", retro_sessions.format_project_markdown(over))

            # Broken symlink AGENTS.md -> all_ok False and markdown reports broken symlink
            proj_agents.unlink()
            proj_agents.symlink_to(proj / "nonexistent.md")
            broken_rep = retro_sessions.inspect_project(project_root=proj, home=home)
            self.assertTrue(broken_rep["project_agents"]["broken"])
            self.assertFalse(broken_rep["all_ok"])
            self.assertIn("失效软链", retro_sessions.format_project_markdown(broken_rep))

            # Missing project_root raises ValueError; CLI returns 1 for missing dir and 0 for valid dir
            with self.assertRaises(ValueError):
                retro_sessions.inspect_project(project_root=root / "does-not-exist", home=home)
            self.assertEqual(retro_sessions.main(["check-project", "--project-root", str(root / "does-not-exist")]), 1)
            proj_agents.unlink()
            proj_agents.write_text("## 规则\n- ok\n", encoding="utf-8")
            self.assertEqual(retro_sessions.main(["check-project", "--project-root", str(proj), "--root-agents", str(global_agents), "--format", "json"]), 0)

    def test_project_root_filtering_across_codex_claude_and_agy(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target_repo = base / "app"
            sibling_repo = base / "app-v2"
            upper_repo = base / "App"
            sub_dir = target_repo / "packages/web"
            symlink_alias = base / "app-link"
            target_repo.mkdir()
            sibling_repo.mkdir()
            sub_dir.mkdir(parents=True)
            symlink_alias.symlink_to(target_repo)

            # Codex SQLite + rollout fallback + case-sensitive SUBSTR + symlink cwd
            codex_dir = base / ".codex"
            codex_dir.mkdir()
            state_db = codex_dir / "state_5.sqlite"
            con = sqlite3.connect(state_db)
            con.execute(
                "CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT, created_at INTEGER, "
                "updated_at INTEGER, source TEXT, cwd TEXT, title TEXT, first_user_message TEXT, "
                "has_user_event INTEGER, archived INTEGER)"
            )
            con.executemany(
                "INSERT INTO threads VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    ("c-root", "", 1794279600, 1794279700, "cli", str(target_repo), "Root", "hi", 1, 0),
                    ("c-sub", "", 1794279600, 1794279690, "cli", str(sub_dir), "Sub", "hi", 1, 0),
                    ("c-sib", "", 1794279600, 1794279680, "cli", str(sibling_repo), "Sibling", "hi", 1, 0),
                    ("c-upper", "", 1794279600, 1794279670, "cli", str(upper_repo / "sub"), "Upper", "hi", 1, 0),
                ],
            )
            con.commit()
            con.close()

            codex_adapter = retro_sessions.CodexSessionAdapter(codex_dir=codex_dir, env={})
            recs, mode = codex_adapter.list_sessions(limit=10, project_root=str(target_repo))
            self.assertEqual(mode, "codex_sqlite")
            self.assertEqual({r.session_id for r in recs}, {"c-root", "c-sub"})

            # Rollout fallback filtering + symlink cwd matching
            state_db.unlink()
            sess_dir = codex_dir / "sessions"
            sess_dir.mkdir()
            (sess_dir / "rollout-sym.jsonl").write_text(
                json.dumps({"type": "session_meta", "payload": {"id": "r-sym", "cwd": str(symlink_alias / "packages/web"), "source": "cli"}}),
                encoding="utf-8",
            )
            (sess_dir / "rollout-sib.jsonl").write_text(
                json.dumps({"type": "session_meta", "payload": {"id": "r-sib", "cwd": str(sibling_repo), "source": "cli"}}),
                encoding="utf-8",
            )
            roll_recs, rmode = codex_adapter.list_sessions(limit=10, project_root=str(target_repo.resolve()))
            self.assertTrue(rmode.startswith("codex_rollout_fallback"))
            self.assertEqual([r.session_id for r in roll_recs], ["r-sym"])

            # Claude projects: cwd match + no-cwd dir-name fallback must not match sibling app-v2
            claude_dir = base / ".claude"
            p_root = claude_dir / "projects" / retro_sessions._encode_claude_project_dir(str(target_repo))
            p_sib = claude_dir / "projects" / retro_sessions._encode_claude_project_dir(str(sibling_repo))
            p_root.mkdir(parents=True)
            p_sib.mkdir(parents=True)
            (p_root / "cl-1.jsonl").write_text(
                json.dumps({"type": "user", "sessionId": "cl-1", "cwd": str(sub_dir), "message": {"role": "user", "content": "ok"}}),
                encoding="utf-8",
            )
            (p_root / "cl-nocwd.jsonl").write_text(
                json.dumps({"type": "user", "sessionId": "cl-nocwd", "message": {"role": "user", "content": "no cwd in target"}}),
                encoding="utf-8",
            )
            (p_sib / "cl-2.jsonl").write_text(
                json.dumps({"type": "user", "sessionId": "cl-2", "cwd": str(sibling_repo), "message": {"role": "user", "content": "ok"}}),
                encoding="utf-8",
            )
            (p_sib / "cl-sib-nocwd.jsonl").write_text(
                json.dumps({"type": "user", "sessionId": "cl-sib-nocwd", "message": {"role": "user", "content": "no cwd in sibling"}}),
                encoding="utf-8",
            )
            claude_adapter = retro_sessions.ClaudeSessionAdapter(claude_dir=claude_dir, env={})
            crecs, _ = claude_adapter.list_sessions(limit=10, project_root=str(target_repo))
            self.assertEqual({r.session_id for r in crecs}, {"cl-1", "cl-nocwd"})

            # Agy: uses ANTIGRAVITY_PROJECT_ID only when PWD matches project_root; skips on mismatch or service error
            agy_with_env = retro_sessions.AgySessionAdapter(
                brain_dir=base / "brain",
                env={
                    "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9999",
                    "ANTIGRAVITY_CSRF_TOKEN": "tok",
                    "ANTIGRAVITY_PROJECT_ID": "proj-123",
                    "PWD": str(sub_dir),
                },
            )
            with mock.patch.object(agy_with_env, "_call_service", return_value={"conversations": [{"id": "a1", "metadata": {"projectId": "proj-123"}}]}) as mocked:
                arecs, amode = agy_with_env.list_sessions(limit=5, project_root=str(target_repo))
            self.assertEqual(amode, "conversation_service")
            self.assertEqual([r.session_id for r in arecs], ["a1"])
            self.assertEqual(mocked.call_args[0][1]["projectId"], "proj-123")

            agy_wrong_pwd = retro_sessions.AgySessionAdapter(
                brain_dir=base / "brain",
                env={
                    "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9999",
                    "ANTIGRAVITY_CSRF_TOKEN": "tok",
                    "ANTIGRAVITY_PROJECT_ID": "proj-123",
                    "PWD": str(sibling_repo),
                },
            )
            wrong_recs, wrong_mode = agy_wrong_pwd.list_sessions(limit=5, project_root=str(target_repo))
            self.assertEqual(wrong_recs, [])
            self.assertIn("agy_project_filter_unavailable", wrong_mode)

            # --source all with both project_root and project_id keeps Codex/Claude results while passing project_id to agy
            with mock.patch.object(agy_wrong_pwd, "_call_service", return_value={"conversations": [{"id": "a2", "metadata": {"projectId": "explicit-agy-pid"}}]}):
                all_recs, _ = retro_sessions.load_all_sources(
                    limit=10,
                    include_archived=False,
                    include_self=False,
                    project_id="explicit-agy-pid",
                    session_ids=None,
                    short_chars=20,
                    resolve_full=False,
                    adapters={"agy": agy_wrong_pwd, "codex": codex_adapter, "claude": claude_adapter},
                    project_root=str(target_repo),
                )
            self.assertEqual({r.session_id for r in all_recs}, {"a2", "r-sym", "cl-1", "cl-nocwd"})


class InstallPlatformTests(unittest.TestCase):
    def test_resolve_destination_platforms(self):
        home = Path.home()
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CODEX_HOME", None)
            self.assertEqual(install_mod.resolve_destination("codex", None), (home / ".codex/skills").resolve())
        self.assertEqual(install_mod.resolve_destination("claude", None), (home / ".claude/skills").resolve())
        self.assertEqual(install_mod.resolve_destination("agents", None), (home / ".agents/skills").resolve())
        self.assertEqual(install_mod.resolve_destination("agy", None), (home / ".agents/skills").resolve())
        self.assertEqual(install_mod.resolve_destination("agy", "/tmp/custom-skills"), Path("/tmp/custom-skills").resolve())

    def test_install_symlink_and_copy_dereferences_shared_script(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest_sym = Path(tmp) / "sym"
            install_mod.install("retro-rules", "symlink", dest_sym, replace=False)
            linked = dest_sym / "retro-rules"
            self.assertTrue(linked.is_symlink())
            self.assertTrue((linked / "scripts/retro_sessions.py").is_file())

            dest_copy = Path(tmp) / "copy"
            install_mod.install("retro-rules", "copy", dest_copy, replace=False)
            copied_script = dest_copy / "retro-rules/scripts/retro_sessions.py"
            self.assertTrue(copied_script.is_file())
            self.assertFalse(copied_script.is_symlink())

            # Switching an existing symlink install to copy --replace must materialize real files
            install_mod.install("retro-rules", "copy", dest_sym, replace=True)
            self.assertFalse(linked.is_symlink())
            self.assertTrue(linked.is_dir())
            self.assertFalse((linked / "scripts/retro_sessions.py").is_symlink())


if __name__ == "__main__":
    unittest.main()
