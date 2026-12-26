"""Exercise the real terminal selector through the normal zsh entry points."""

import concurrent.futures
import contextlib
import errno
import json
import os
import pty
import select
import shutil
import signal
import sqlite3
import subprocess
import tempfile
import termios
import time
import unittest
import uuid
from pathlib import Path

from agent_relay.cli import ROOT, SOURCES


CLI = r'''#!/usr/bin/env python3
import json, os, sys, tty
from pathlib import Path
name = Path(sys.argv[0]).name
if sys.argv[1:] == ["app-server"]:
    for line in sys.stdin:
        request = json.loads(line)
        if "id" not in request:
            continue
        if request["method"] == "initialize":
            result = {}
        elif request["method"] == "thread/list":
            identifier = "old-codex" if request["params"]["archived"] else "codex-ref"
            title = "Archived title" if request["params"]["archived"] else "Codex title"
            result = {"data": [{"id": identifier, "preview": title, "cwd": "/demo"}]}
        print(json.dumps({"id": request["id"], "result": result}), flush=True)
elif not sys.stdin.isatty() or "--version" in sys.argv:
    print(json.dumps(sys.argv[1:]))
    sys.exit(33)
else:
    tty.setraw(0)
    if name == "codex":
        os.write(1, b"\x1b[?1049h\x1b[H")
    os.write(1, b"READY")
    data = bytearray()
    while (c := os.read(0, 1)) != b"\x04":
        data += c
    os.write(1, b"GOT:" + data.hex().encode() + b":END")
    if name == "codex":
        os.write(1, b"\x1b[?1049l")
    sys.exit(23)
'''
SDK = '''from pathlib import Path
from types import SimpleNamespace
def _get_projects_dir():
    return Path(__file__).resolve().parents[2] / "projects"
def _validate_uuid(sid):
    return sid == "claude-ref"
def _read_session_lite(path):
    return path.stem
def _parse_session_info_from_lite(sid, lite):
    return SimpleNamespace(session_id=sid, custom_title="Claude title",
                           summary="", cwd="/demo", last_modified=1000)
def list_sessions():
    return [_parse_session_info_from_lite("claude-ref", None)]
'''

SWITCH_CLI = r'''#!/usr/bin/env python3
import os, select, sys, tty
from pathlib import Path
name = Path(sys.argv[0]).name
root = Path(os.environ["SWITCH_FIXTURE"])
state = root / (name + ".launches")
with state.open("a") as log:
    print(os.getpid(), os.getcwd(), *sys.argv[1:], file=log)
tty.setraw(0)
if name == "codex":
    os.write(1, b"\x1b[?1049h\x1b[>1u")
elif name == "claude":
    os.write(1, b"older-primary-row\r\n" * 48)
os.write(1, f"<ready-{name}>".encode())
draft = bytearray()
probes = 0
while True:
    if name == "codex" and (root / "go").exists() and not (root / "done").exists():
        for _ in range(320):
            data = memoryview(b"x" * 4095 + b"\n")
            while data:
                data = data[os.write(1, data):]
        os.write(1, b"<background-done>")
        (root / "done").touch()
    if not select.select([0], [], [], 0.02)[0]:
        continue
    key = os.read(0, 1)
    if key == b"\x04":
        break
    if key == b"\x02":
        probes += 1
        os.write(1, f"<{name}-{probes}:{draft.hex()}>".encode())
    else:
        draft.extend(key)
        if key == b" ":
            os.write(1, b"<space-received>")
if name == "codex":
    os.write(1, b"\x1b[<u\x1b[?1049l")
os.write(1, f"<ended-{name}>".encode())
sys.exit(23)
'''


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="agent-relay-test-")
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        shutil.copy2(ROOT / "agent-relay", self.path)
        shutil.copytree(ROOT / "agent_relay", self.path / "agent_relay",
                        ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(ROOT / "shell", self.path / "shell")
        sdk = self.path / "claude_agent_sdk"
        (sdk / "_internal").mkdir(parents=True)
        (sdk / "_internal" / "sessions.py").write_text(SDK)
        (sdk / "__init__.py").write_text("from ._internal.sessions import list_sessions\n")
        (self.path / "projects" / "demo").mkdir(parents=True)
        (self.path / "projects" / "demo" / "claude-ref.jsonl").touch()
        for source in SOURCES:
            path = self.path / source
            path.write_text(CLI)
            path.chmod(0o755)
        self.env = dict(os.environ, HOME=str(self.path), PATH=str(self.path) + os.pathsep + os.environ["PATH"])
        self.env.pop("AGENT_RELAY_TRIGGER", None)
        directory = self.path / "agy-data"
        (directory / "conversations").mkdir(parents=True)
        (directory / "conversations" / "agy-ref.db").touch()
        with sqlite3.connect(directory / "conversation_summaries.db") as db:
            db.executescript(Path(__file__).with_name("agy_index.sql").read_text())
        self.env["AGENT_RELAY_AGY_DIR"] = str(directory)

    def command(self, source, *args):
        return ["zsh", "-fc", 'source "$1"; shift; "$@"', "fixture",
                str(self.path / "shell/agent-relay.zsh"), source, *args]

    def wait_for_exit(self, proc, master):
        # OpenSSH drains the local tty before restoring its attributes.
        deadline = time.monotonic() + 5
        while proc.poll() is None and time.monotonic() < deadline:
            if select.select([master], [], [], 0.1)[0]:
                try:
                    if not os.read(master, 65536):
                        break
                except OSError as exc:
                    if exc.errno != errno.EIO:
                        raise
                    break
        self.assertEqual(proc.wait(timeout=1), 23)

    def test_piped_calls_preserve_separator_arguments_and_status(self):
        args = ["--", "--version", "a b", ""]
        for source in SOURCES:
            proc = subprocess.run(self.command(source, *args), env=self.env, input=b"",
                                  capture_output=True, timeout=5)
            self.assertEqual(proc.returncode, 33)
            self.assertEqual(json.loads(proc.stdout), args)

    def test_list_includes_archived_threads_and_untitled_agy(self):
        proc = subprocess.run(self.command("agent-relay", "list"), env=self.env,
                              capture_output=True, text=True, check=True, timeout=5)
        rows = [line.split("\t") for line in proc.stdout.splitlines()]
        self.assertTrue(all(len(row) == 4 for row in rows))
        self.assertEqual({row[2] for row in rows}, {"Codex title", "Archived title", "Claude title", "（无标题）"})
        self.assertTrue(all(row[3] == "/demo" for row in rows))
        for sid in ("codex-ref", "old-codex", "agy-ref", "claude-ref"):
            self.assertNotIn(sid, proc.stdout)
        grouped = subprocess.run(self.command("agent-relay", "list", "--by-project"), env=self.env,
                                 capture_output=True, text=True, check=True, timeout=5)
        self.assertEqual(grouped.stdout, "[/demo]\n" + proc.stdout)

    def test_list_groups_multi_workspace_agy_under_current_project(self):
        primary = self.path / "primary"
        secondary = self.path / "secondary"
        primary.mkdir()
        secondary.mkdir()
        directory = Path(self.env["AGENT_RELAY_AGY_DIR"])
        (directory / "conversations" / "agy-multi.db").touch()
        uris = json.dumps([primary.as_uri(), secondary.as_uri()])
        with contextlib.closing(sqlite3.connect(directory / "conversation_summaries.db")) as db:
            db.execute("INSERT INTO conversation_summaries VALUES ('agy-multi', '双工作区', ?, ?, 2, '')",
                       (uris, "2026-12-03 12:00:00+08:00"))
            db.commit()
        grouped = subprocess.run(self.command("agent-relay", "list", "--source", "agy", "--by-project"),
                                 cwd=secondary, env=self.env, capture_output=True, text=True, check=True, timeout=5)
        lines = grouped.stdout.splitlines()
        self.assertEqual(lines[0], f"[{os.path.realpath(secondary)}]")
        self.assertIn("双工作区", lines[1])
        self.assertEqual(lines[1].split("\t")[3], str(secondary))

    def session(self, source, selection, cancel=False, idle_control=False, after_escape=b"", reopen=False, report=None):
        master, slave = pty.openpty()
        termios.tcsetwinsize(slave, (24, 80))
        proc = subprocess.Popen(self.command(source), stdin=slave, stdout=slave, stderr=slave,
                                env=self.env, start_new_session=True)
        os.close(slave)
        data = bytearray()
        opened = selected = continued = False
        resume_at = None
        try:
            end = time.monotonic() + 10
            while time.monotonic() < end and b":END" not in data:
                if idle_control and not continued and b"key-probe" in data:
                    # Start the idle interval only once the terminal has consumed
                    # the input. Keep draining PTY output throughout the interval.
                    if resume_at is None:
                        resume_at = time.monotonic() + 0.4
                    if time.monotonic() >= resume_at:
                        os.write(master, b"\x15" + selection.encode() + b"-ref\r@\x04")
                        continued = True
                if not select.select([master], [], [], 0.2)[0]:
                    continue
                try:
                    piece = os.read(master, 8192)
                except OSError:
                    break
                if not piece:
                    break
                data.extend(piece)
                if b"READY" in data and not opened:
                    os.write(master, "前后".encode() + b"\x1b[D# #")
                    opened = True
                if ("5 个会话" if report else "4 个会话").encode() in data and not selected:
                    if cancel:
                        os.write(master, b"no-such-session\x1b" + after_escape)
                    elif idle_control:
                        os.write(master, b"key-probe\x1b]")
                    else:
                        # Exercise both views through the actual terminal input path.
                        toggle = b"\t" if source == selection else b""
                        pick = b"gemini\r" if report else selection.encode() + b"-ref\r"
                        os.write(master, toggle + pick + (b" #" + pick if reopen else b"") + b"@\x04")
                    selected = True
                if cancel and selected and not continued and data.count(b"READY") == 2:
                    os.write(master, b"@\x1b[200~ #paste\x1b[201~\x04")
                    continued = True
            expected = "前后".encode() + b"\x1b[D# "
            selected_id = report.encode() if report else selection.encode() + b"-ref"
            expected += (b"#" + after_escape + b"@ #paste" if cancel else
                         b" ".join([selected_id] * (2 if reopen else 1)) + b"@")
            self.assertIn(b"GOT:" + expected.hex().encode() + b":END", data)
            if source == "codex":
                self.assertEqual(data.count(b"READY"), 3 if reopen else 2)
                self.assertEqual(data.count(b"\x1b[?1049h"), 1)
            self.wait_for_exit(proc, master)
        finally:
            os.close(master)
            if proc.poll() is None:
                proc.send_signal(signal.SIGTERM)
                proc.wait(timeout=3)

    def test_gemini_in_codex_and_agy_drafts(self):
        directory = self.path / "codexLib/gemini-sessions"
        directory.mkdir(parents=True)
        cid = str(uuid.uuid4())
        gid = str(uuid.uuid5(uuid.NAMESPACE_URL, "gemini-review:" + cid))
        header = dict(version=1, codex_id=cid, id=gid, updated=50, title="本机审计", project="/demo", round=1)
        (directory / (gid + ".jsonl")).write_text(json.dumps(header) + "\n")
        for source in ("codex", "agy"):
            self.session(source, "gemini", report=gid, reopen=True)

    def test_nine_pairs_in_independent_terminals(self):
        # Open all three clients together so a selection sent to the wrong
        # terminal fails the assertion there as well.
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as executor:
            for offset in range(len(SOURCES)):
                futures = [executor.submit(self.session, source, SOURCES[(i + offset) % 3])
                           for i, source in enumerate(SOURCES)]
                for future in futures:
                    future.result()

    def test_cancel_restores_alternate_screen_and_paste(self):
        self.session("codex", "", cancel=True)

    def test_reopen_and_insert_in_the_same_terminal_read(self):
        self.session("codex", "agy", reopen=True)

    def test_escape_and_chinese_in_one_terminal_read(self):
        self.session("codex", "", cancel=True, after_escape="中文".encode())

    def test_picker_recovers_on_control_string_idle_timeout(self):
        self.session("claude", "agy", idle_control=True)

    def switch_session(self, command):
        master, slave = pty.openpty()
        termios.tcsetwinsize(slave, (24, 80))
        proc = subprocess.Popen(command, stdin=slave, stdout=slave, stderr=slave,
                                env=self.env, start_new_session=True)
        os.close(slave)
        captured = bytearray()

        def expect(marker):
            deadline = time.monotonic() + 8
            while marker not in captured:
                if time.monotonic() >= deadline:
                    self.fail(f"missing {marker!r}, last output {captured[-160:]!r}")
                if select.select([master], [], [], 0.1)[0]:
                    chunk = os.read(master, 65536)
                    self.assertTrue(chunk, "unexpected end of terminal")
                    captured.extend(chunk)
            end = captured.index(marker) + len(marker)
            result = bytes(captured[:end])
            del captured[:end]
            return result

        probes = dict.fromkeys(SOURCES, 0)

        def draft(name, expected):
            probes[name] += 1
            os.write(master, b"\x02")
            return expect(f"<{name}-{probes[name]}:{expected.hex()}>".encode())

        try:
            expect(b"<ready-codex>")
            # Only the ambiguous legacy undo byte reaches a lone CLI.
            original = b"\x1f" + "中文草稿 ".encode()
            os.write(master, b"\x1c\x1b[47;5u" + original)
            expect(b"<space-received>")
            os.write(master, b"\\cl")
            expect(b"\\cl")
            os.write(master, b"aude\r")
            expect(b"<ready-claude>")
            os.write(master, b" \\\x1b[5~")
            self.assertEqual(expect(b"<ready-claude>").count(b"older-primary-row"), 48)
            (self.path / "go").touch()
            until = time.monotonic() + 5
            while not (self.path / "done").exists() and time.monotonic() < until:
                time.sleep(0.02)
            self.assertTrue((self.path / "done").exists(), "hidden writer stalled")
            os.write(master, b"A \\cod")
            expect(b"\\cod")
            os.write(master, b"\x1b[O\x1b[<64;1;2M\x1bOA\x15cod\x1b\r")
            draft("claude", b"A")
            paste = b" \\codex\r\x1c\x1b[92;5u\x1f\x1b[47;5u"
            os.write(master, b"\x1b[200~" + paste + b"\x1b[201~")
            output = draft("claude", b"A" + paste)
            self.assertNotIn(b"<background-done>", output)
            os.write(master, b" \\agy\r")
            expect(b"<ready-agy>")
            os.write(master, b"B\x1f")
            recent = expect(b"<background-done>")
            self.assertLess(len(recent), 8192, "automatic switch replayed off-screen output")
            os.write(master, b" \\\x1b[5~")
            hint = expect("全屏界面请使用 CLI 自带的历史功能".encode())
            self.assertLess(len(hint), 8192, "alternate-screen history was sent over the PTY")
            os.write(master, b"\x1b")
            # Wait for the picker to consume Escape before continuing the cycle.
            expect(b"\x1b[?25h")
            os.write(master, b"\x1b[27;5;47~")
            expect(b"<ready-claude>")
            os.write(master, b"\x1b[47;5:1u\x1b[47;5:2u\x1b[47;5:3u")
            expect(b"<ready-agy>")
            os.write(master, b"\x1c")
            expect(b"<ready-claude>")
            os.write(master, b"\x1f")
            expect(b"<ready-agy>")
            os.write(master, b"\x1c")
            expect(b"<ready-claude>")
            os.write(master, b"\x1b[35::92;5:1u\x1b[35::92;5:2u\x1b[35::92;5:3u")
            expect(b"<background-done>")
            os.write(master, b"\x1b[27;5;92~")
            expect(b"<ready-agy>")
            os.write(master, b"\x1c")
            expect(b"<ready-claude>")
            # Editing on Claude ends the cycle. The next press returns to agy.
            os.write(master, b"edited\x1c")
            draft("agy", b"B")
            os.write(master, b"\x1c")
            draft("claude", b"A" + paste + b"edited")
            # A named switch starts a new cycle from the actual activation history.
            os.write(master, b" \\codex\x1b[5~")
            expect("全屏界面请使用 CLI 自带的历史功能".encode())
            os.write(master, b"\r")
            draft("codex", original)
            os.write(master, b"\x1c")
            draft("claude", b"A" + paste + b"edited")
            os.write(master, b"\x04")
            expect(b"<background-done>")
            draft("codex", original)
            os.write(master, b"\x1f")
            draft("agy", b"B")
            os.write(master, b"\x1c")
            draft("codex", original)
            os.write(master, b"\x04")
            expect(b"<ready-agy>")
            os.write(master, b"\x1f")
            draft("agy", b"B\x1f")
            os.write(master, b"\x04")
            expect(b"<ended-agy>")
            self.wait_for_exit(proc, master)
        finally:
            os.close(master)
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=5)

    def test_switching_keeps_live_processes_drafts_and_background_progress(self):
        for source in SOURCES:
            (self.path / source).write_text(SWITCH_CLI)
        self.env["SWITCH_FIXTURE"] = str(self.path)
        self.switch_session(self.command("codex", "-C", str(self.path)))
        for source in SOURCES:
            records = (self.path / (source + ".launches")).read_text().splitlines()
            self.assertEqual(len(records), 1)
            if source != "codex":
                self.assertEqual(records[0].split(" ", 1)[1], os.path.realpath(self.path))
