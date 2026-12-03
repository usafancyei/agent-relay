import asyncio
import contextlib
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from agent_relay.catalog import (Rpc, agy, agy_rows, claude_rows, codex, collect, pages,
                                 project_root, recent_sessions, record, session_project)
from agent_relay.cli import launch_directory


class CatalogTests(unittest.IsolatedAsyncioTestCase):
    async def test_codex_merges_newest_five_without_fetching_history_pages(self):
        client = AsyncMock()

        @contextlib.asynccontextmanager
        async def rpc(*_):
            yield client

        def newest(stamps):
            return {"data": [{"id": f"thread-{n}", "updatedAt": n} for n in stamps], "nextCursor": "older"}

        client.call.side_effect = [{}, newest([12, 9, 6, 3, 1]), newest([12, 10, 8, 7, 4])]
        with patch("agent_relay.catalog.rpc_process", rpc):
            batches = [batch async for batch in codex()]
        self.assertEqual([[r["updated"] for r in batch] for batch in batches], [[12, 10, 9, 8, 7]])
        list_calls = [call.args[1] for call in client.call.await_args_list if call.args[0] == "thread/list"]
        self.assertEqual([(p["archived"], p["limit"], p["sortKey"]) for p in list_calls],
                         [(False, 5, "updated_at"), (True, 5, "updated_at")])

    def test_claude_stops_reading_session_files_after_five_distinct_valid_results(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for project in ("a", "b"):
                (root / project).mkdir()
            for n in range(9):
                path = root / "a" / f"s{n}.jsonl"
                path.touch()
                os.utime(path, (100 + n, 100 + n))
            duplicate = root / "b" / "s7.jsonl"
            duplicate.touch()
            os.utime(duplicate, (110, 110))

            reader = Mock(side_effect=lambda p: p.stem)
            def parse(sid, lite):
                if sid != "s8":  # SDK filters out sidechains.
                    return SimpleNamespace(session_id=sid)

            internal = SimpleNamespace(sessions=SimpleNamespace(
                _get_projects_dir=lambda: root, _validate_uuid=lambda sid: True,
                _read_session_lite=reader, _parse_session_info_from_lite=parse))
            sdk = SimpleNamespace(list_sessions=Mock(side_effect=AssertionError("unexpected full listing")))
            with patch.dict(sys.modules, {"claude_agent_sdk": sdk, "claude_agent_sdk._internal": internal}):
                self.assertEqual([r["id"] for r in claude_rows()], ["s7", "s6", "s5", "s4", "s3"])
            self.assertEqual([call.args[0].stem for call in reader.call_args_list],
                             ["s7", "s8", "s6", "s5", "s4", "s3"])

    def test_agy_top_five_backfills_missing_file_and_compares_absolute_times(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, AGENT_RELAY_AGY_DIR=tmp):
            root = Path(tmp)
            saved = root / "conversations"
            saved.mkdir()
            with contextlib.closing(sqlite3.connect(root / "conversation_summaries.db")) as db:
                db.executescript(Path(__file__).with_name("agy_index.sql").read_text())
                for n in range(8):
                    db.execute("INSERT INTO conversation_summaries VALUES (?, '', '[]', ?, 1, NULL)",
                               (f"s{n}", f"2026-11-27 08:00:00.00000{n}+08:00"))
                    if n < 7:
                        (saved / f"s{n}.db").touch()
                db.execute("INSERT INTO conversation_summaries VALUES ('utc', '', '[]', ?, 1, NULL)",
                           ("2026-11-27 00:01:00+00:00",))
                (saved / "utc.db").touch()
                db.commit()
            self.assertEqual([row["id"] for row in agy_rows()], ["utc", "s6", "s5", "s4", "s3"])
            self.assertEqual(len(agy_rows(None)), 8)

    async def test_one_invalid_row_does_not_discard_other_sessions(self):
        client = AsyncMock()

        @contextlib.asynccontextmanager
        async def rpc(*_):
            yield client

        client.call.side_effect = [{}, {"data": [None, {"id": "bad id"}, {"id": "active"}]},
                                   {"data": [{"id": "archived"}]}]
        with patch("agent_relay.catalog.rpc_process", rpc):
            rows = [r async for page in codex() for r in page]
            self.assertEqual([r["id"] for r in rows], ["active", "archived"])

        sdk = SimpleNamespace(list_sessions=lambda: [None, SimpleNamespace(session_id="bad id"),
                              SimpleNamespace(session_id="old", last_modified=None),
                              SimpleNamespace(session_id="new", last_modified=32000, summary="summary")])
        with patch.dict(sys.modules, claude_agent_sdk=sdk):
            self.assertEqual([(r["id"], r["updated"], r["title"]) for r in claude_rows(None)],
                             [("old", 0, ""), ("new", 32, "summary")])

    async def test_agy_reads_live_local_metadata_and_skips_stale_entries(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, AGENT_RELAY_AGY_DIR=directory), \
             patch("asyncio.create_subprocess_exec", side_effect=AssertionError("unexpected process")):
            base = Path(directory)
            saved = base / "conversations"
            saved.mkdir()
            path = base / "conversation_summaries.db"
            with contextlib.closing(sqlite3.connect(path)) as writer:
                writer.execute("PRAGMA journal_mode=WAL")
                writer.executescript(Path(__file__).with_name("agy_index.sql").read_text())
                for sid, count, parent in [("old", 1, ""), ("gone", 2, ""), ("child", 1, "old"),
                                           ("empty", 0, None), ("bad id", 2, "")]:
                    writer.execute("INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?)",
                                   (sid, "旧标题", '["file:///a%20b"]', None, count, parent))
                writer.commit()
                for name in ("agy-ref.db", "old.pb", "child.db", "empty.db", "bad id.db"):
                    (saved / name).touch()
                rows = {r["id"]: r async for group in agy() for r in group}
                self.assertEqual(set(rows), {"old", "agy-ref"})
                self.assertEqual(rows["old"], record("agy", "old", "旧标题", "/a b", None))
                self.assertEqual(rows["agy-ref"], record("agy", "agy-ref", "", "/demo",
                                                        "2026-11-25T17:02:03Z"))
            files = set(base.iterdir())
            self.assertEqual({r["id"]: r for r in agy_rows()}, rows)
            self.assertEqual(set(base.iterdir()), files)
            path.unlink()
            with self.assertRaisesRegex(RuntimeError, "找不到本地"):
                agy_rows()
            self.assertFalse(path.exists())

    async def test_rpc_ignores_banner_and_unrelated_json_before_response(self):
        reader = asyncio.StreamReader()
        reader.feed_data(b'banner\n\xff\ntrue\n[]\n{"id":0,"result":{}}\n{"id":1,"result":{"rows":[]}}\n')
        reader.feed_eof()
        client = Rpc(SimpleNamespace(stdout=reader, stdin=Mock(drain=AsyncMock())))
        self.assertEqual(await client.call("session/list", {}), {"rows": []})

    async def test_pagination_passes_opaque_cursor_and_keeps_filters(self):
        client = AsyncMock()
        client.call.side_effect = [{"rows": [1], "nextCursor": "opaque"}, {"rows": [2]}]
        actual = [r async for r in pages(client, "list", {"limit": 1}, "rows")]
        self.assertEqual(actual, [[1], [2]])
        client.call.assert_awaited_with("list", {"limit": 1, "cursor": "opaque"})

    async def test_repeated_cursor_terminates(self):
        client = AsyncMock()
        client.call.return_value = {"rows": [], "nextCursor": "same"}
        with self.assertRaisesRegex(ValueError, "游标"):
            async for _ in pages(client, "list", {}, "rows"):
                pass

    async def test_one_failed_source_keeps_other_results(self):
        async def good(limit):
            yield [record("agy", "abc", None, "/project", "2026-11-26T01:00:00Z")]

        async def bad(limit):
            raise TimeoutError()
            yield

        events = []
        with patch.dict("agent_relay.catalog.PROVIDERS", agy=good, codex=bad):
            await collect(["agy", "codex"], events.append)
        self.assertGreater(events[0]["rows"][0]["updated"], 0)
        self.assertEqual(events[-1]["source"], "codex")
        self.assertIn("超时", events[-1]["error"])

    def test_untrusted_id_cannot_inject_keys(self):
        for identifier in ("a\r", "a\n", "a\x1b[1~", ""):
            with self.assertRaises(ValueError):
                record("codex", identifier, "", "", 0)

    def test_recent_quota_before_project_priority_and_grouping(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve() / "repo"
            (root / ".git").mkdir(parents=True)
            sub = root / "src"
            sub.mkdir()
            alias = root.parent / "alias"
            alias.symlink_to(sub, target_is_directory=True)
            nested = sub / "nested"
            nested.mkdir()
            (nested / ".git").touch()
            sibling = str(root) + "-tools"
            rows = [record("codex", f"x{i}", "", sibling, 100 + i) for i in range(6)]
            rows += [record("codex", "old", "", str(sub), 1), record("agy", "current", "", str(root), 2),
                     record("agy", "nested", "", str(nested), 103.5)]
            self.assertEqual(project_root(str(alias)), str(root))
            self.assertEqual(project_root(str(nested)), str(nested))
            self.assertEqual(project_root(sibling), sibling)
            self.assertEqual(launch_directory("codex", ["--model", "test", "--cd", str(alias)]), str(alias))
            self.assertEqual([r["id"] for r in recent_sessions(rows, str(alias))],
                             ["current", "x5", "x4", "nested", "x3", "x2", "x1"])
            self.assertEqual([r["id"] for r in recent_sessions(rows, str(sub), by_project=True)],
                             ["current", "x5", "x4", "x3", "x2", "x1", "nested"])

    def test_agy_multi_workspace_matches_any_workspace_for_priority_and_grouping(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, AGENT_RELAY_AGY_DIR=tmp):
            root = Path(tmp).resolve()
            alpha = root / "alpha"
            beta = root / "beta"
            beta_sub = beta / "src"
            gamma = root / "gamma"
            for repo in (alpha, beta):
                (repo / ".git").mkdir(parents=True)
            beta_sub.mkdir(parents=True)
            gamma.mkdir()
            saved = root / "conversations"
            saved.mkdir()
            with contextlib.closing(sqlite3.connect(root / "conversation_summaries.db")) as db:
                db.executescript(Path(__file__).with_name("agy_index.sql").read_text())
                uris = json.dumps([
                    "https://example.invalid/ignored",
                    alpha.as_uri(),
                    alpha.as_uri(),
                    beta_sub.as_uri(),
                ])
                db.execute("INSERT INTO conversation_summaries VALUES ('multi', '审计', ?, ?, 3, '')",
                           (uris, "2026-12-03 10:00:00+08:00"))
                db.commit()
            for name in ("agy-ref.db", "multi.db"):
                (saved / name).touch()

            loaded = {row["id"]: row for row in agy_rows()}
            multi = loaded["multi"]
            self.assertEqual(multi["project"], str(alpha))
            self.assertEqual(multi["projects"], [str(alpha), str(beta_sub)])
            self.assertEqual(session_project(multi, str(beta)), str(beta_sub))
            self.assertEqual(session_project(multi, str(alpha)), str(alpha))
            self.assertEqual(session_project(multi, str(gamma)), str(alpha))

            rows = [
                multi,
                record("claude", "beta-claude", "修复", str(beta), "2026-12-03T10:05:00+08:00"),
                record("codex", "gamma-codex", "其他", str(gamma), "2026-12-03T10:04:00+08:00"),
                record("codex", "alpha-codex", "主仓", str(alpha), "2026-12-03T09:00:00+08:00"),
            ]
            self.assertEqual([r["id"] for r in recent_sessions(rows, str(beta))],
                             ["beta-claude", "multi", "gamma-codex", "alpha-codex"])
            self.assertEqual([r["id"] for r in recent_sessions(rows, str(beta_sub), by_project=True)],
                             ["beta-claude", "multi", "gamma-codex", "alpha-codex"])
            self.assertEqual([r["id"] for r in recent_sessions(rows, str(alpha))],
                             ["multi", "alpha-codex", "beta-claude", "gamma-codex"])
            self.assertEqual([r["id"] for r in recent_sessions(rows, str(gamma), by_project=True)],
                             ["gamma-codex", "beta-claude", "multi", "alpha-codex"])
