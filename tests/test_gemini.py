import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from agent_relay.catalog import SOURCES, gemini_rows
from agent_relay.picker import SessionList


class GeminiPickerTest(unittest.TestCase):
    def test_failures_and_missing_directory_are_distinct(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, HOME=home):
            sessions = SessionList("unused", home)
            sessions.refresh_after = float("inf")
            sessions.errors = dict.fromkeys(SOURCES, "不可用")
            self.assertIn("会话来源均读取失败".encode(), sessions.open_picker().render((24, 80)))
            self.assertNotIn("gemini", sessions.errors)
            Path(home, "codexLib/gemini-sessions").mkdir(parents=True)
            with patch("agent_relay.catalog.os.scandir", side_effect=PermissionError):
                sessions.open_picker()
                self.assertIn("不可读", sessions.errors["gemini"])
            sessions.open_picker()
            self.assertNotIn("gemini", sessions.errors)

    def test_conversation_has_no_codex_and_inserts_its_own_id(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, HOME=home):
            directory = Path(home, "codexLib/gemini-sessions")
            directory.mkdir(parents=True)
            gid = str(uuid.uuid4())
            path = directory / (gid + ".jsonl")
            meta = dict(id=gid, version=2, kind="conversation", round=2, title="今晚纪要",
                        project="", updated="2026-12-28T21:11:00+08:00")
            path.write_text(json.dumps(meta) + "\nPRIVATE_BODY\n")
            sessions = SessionList("unused", home)
            sessions.refresh_after = float("inf")
            picker = sessions.open_picker()
            picker.input("纪要".encode())
            self.assertEqual(len(picker.matches), 1)
            self.assertIn("对话 · 第 2 轮", picker.matches[0]["title"])
            self.assertNotIn("PRIVATE_BODY", str(picker.matches))
            self.assertEqual(picker.input(b"\r"), (gid.encode(), b""))
            for bad in (dict(meta, version=1), dict(meta, codex_id=gid), dict(meta, kind="review"),
                        dict(meta, id=str(uuid.uuid4()))):
                path.write_text(json.dumps(bad) + "\n")
                self.assertEqual(gemini_rows(), [])

    def test_new_review_visible_during_cache_and_only_uuid_inserted(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, HOME=home):
            sessions = SessionList("unused", home)
            sessions.refresh_after = float("inf")
            self.assertFalse(sessions.open_picker().matches)
            directory = Path(home, "codexLib/gemini-sessions")
            directory.mkdir(parents=True)
            cid = str(uuid.uuid4())
            gid = str(uuid.uuid5(uuid.NAMESPACE_URL, "gemini-review:" + cid))
            meta = dict(id=gid, version=1, codex_id=cid, round=1, title="测试\x1b\n安全",
                        project=home, updated="2026-12-26T13:00:00+08:00")
            path = directory / (gid + ".jsonl")
            path.write_text(json.dumps(meta)+"\nSECRET_BODY\n")
            (directory / (str(uuid.uuid4())+".jsonl")).symlink_to(path)
            (directory / (str(uuid.uuid4())+".jsonl")).write_text("bad")
            picker = sessions.open_picker()
            self.assertIn(b"Gemini", picker.render((24, 48)))
            picker.input(b"gemini")
            self.assertEqual(len(picker.matches), 1)
            self.assertNotIn("SECRET_BODY", str(picker.matches))
            self.assertNotIn("\x1b", picker.matches[0]["title"])
            self.assertEqual(picker.input(b"\r"), (gid.encode(), b""))
            path.write_text(json.dumps(dict(meta, round=2))+"\n")
            self.assertIn("复审", sessions.open_picker().matches[0]["title"])
            self.assertNotIn("gemini", SOURCES)
            path.write_text(json.dumps(dict(meta, id=cid))+"\n")
            self.assertEqual(gemini_rows(), [])
            self.assertFalse(sessions.open_picker().matches)
