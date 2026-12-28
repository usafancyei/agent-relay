"""Collect and normalize local session metadata for each provider."""

import asyncio
import contextlib
import json
import os
import re
import sqlite3
import stat
import uuid
from collections import defaultdict
from datetime import datetime
from functools import lru_cache
from heapq import nsmallest
from pathlib import Path
from urllib.parse import unquote, urlsplit


SOURCES = ("codex", "claude", "agy")
DISPLAY_LIMIT_PER_SOURCE = 5
SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,255}")


@lru_cache(maxsize=2048)
def project_root(directory):
    if not os.path.isabs(directory):
        return directory
    path = Path(os.path.realpath(directory))
    for parent in (path, *path.parents):
        try:
            if (parent / ".git").exists():
                return str(parent)
        except OSError:
            break
    return str(path)


def display_title(row):
    title = row["title"]
    return title if title and title != row["id"] else "（无标题）"


def updated_order(row):
    return row["updated"] == 0, -row["updated"], row["id"]


def session_projects(row):
    projects = row.get("projects")
    if isinstance(projects, list) and projects:
        return [path for path in projects if isinstance(path, str) and path]
    return [row["project"]] if row.get("project") else []


def session_project(row, directory=None):
    paths = session_projects(row)
    if not paths:
        return ""
    if directory:
        current = project_root(directory)
        for path in paths:
            if project_root(path) == current:
                return path
    return paths[0]


def recent_sessions(rows, directory=None, *, by_project=False, matches=None):
    current = project_root(directory or os.getcwd())
    by_source = defaultdict(list)
    for row in rows:
        by_source[row["source"]].append(row)

    def priority(row):
        return (project_root(session_project(row, current)) != current, row["updated"] == 0,
                -row["updated"], row["source"], row["id"])

    recent = []
    for group in by_source.values():
        recent.extend(nsmallest(DISPLAY_LIMIT_PER_SOURCE, group, key=updated_order))
    ordered = sorted(filter(matches, recent) if matches else recent, key=priority)
    if not by_project:
        return ordered
    # First occurrence is the project's newest visible session.
    projects = defaultdict(list)
    for row in ordered:
        projects[project_root(session_project(row, current))].append(row)
    return [row for group in projects.values() for row in group]


def clean(value):
    if not isinstance(value, str):
        return ""
    return " ".join("".join(c if c.isprintable() else " " for c in value).split())


def valid_id(value):
    return isinstance(value, str) and SAFE_ID.fullmatch(value) is not None


def timestamp_seconds(timestamp, *, milliseconds=False):
    try:
        if milliseconds:
            timestamp = float(timestamp) / 1000
        elif isinstance(timestamp, str):
            timestamp = datetime.fromisoformat(timestamp.replace("Z", "+00:00")).timestamp()
        timestamp = float(timestamp)
        # Both list views format in the local timezone.
        datetime.fromtimestamp(timestamp)
    except (TypeError, ValueError, OverflowError, OSError):
        return 0
    return timestamp


def record(source, identifier, title, project, timestamp, *, milliseconds=False, projects=None):
    # Only this field can reach a terminal input stream.
    if not valid_id(identifier):
        raise ValueError("会话 ID 格式无效")
    paths = []
    for value in ([project, *projects] if projects is not None else [project]):
        path = clean(value)
        if path and path not in paths:
            paths.append(path)
    row = dict(source=source, id=identifier, title=clean(title)[:240],
               project=paths[0] if paths else "",
               updated=timestamp_seconds(timestamp, milliseconds=milliseconds))
    if len(paths) > 1:
        row["projects"] = paths
    return row


class Rpc:
    def __init__(self, process):
        self.process = process
        self.sequence = 0

    async def send(self, message):
        self.process.stdin.write(json.dumps(dict(jsonrpc="2.0", **message)).encode() + b"\n")
        await self.process.stdin.drain()

    async def call(self, method, params):
        self.sequence += 1
        await self.send(dict(id=self.sequence, method=method, params=params))
        async with asyncio.timeout(12):
            while line := await self.process.stdout.readline():
                try:
                    reply = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(reply, dict):
                    continue
                if "method" in reply:
                    if "id" in reply:
                        await self.send(dict(id=reply["id"], error=dict(
                            code=-32601, message="Unsupported client method")))
                    continue
                if reply.get("id") == self.sequence:
                    if "error" in reply:
                        code = reply["error"].get("code")
                        raise RuntimeError(f"{method} 返回错误 {code}")
                    return reply["result"]
        raise RuntimeError(f"{method} 响应前连接关闭")


@contextlib.asynccontextmanager
async def rpc_process(*args):
    proc = await asyncio.create_subprocess_exec(
        *args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, limit=16 * 1024 * 1024)
    try:
        yield Rpc(proc)
    finally:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
            try:
                await asyncio.wait_for(proc.communicate(), 1)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                await proc.communicate()


async def pages(client, method, params, key):
    seen = set()
    while True:
        page = await client.call(method, params)
        yield page[key]
        cursor = page.get("nextCursor")
        if not cursor:
            return
        if cursor in seen:
            raise ValueError("分页游标重复")
        seen.add(cursor)
        params = dict(params, cursor=cursor)


async def codex(limit=DISPLAY_LIMIT_PER_SOURCE):
    async with rpc_process("codex", "app-server") as client:
        await client.call("initialize", {"clientInfo": {
            "name": "agent_relay", "title": "Agent Relay", "version": "1"}})
        await client.send({"method": "initialized"})
        params = dict(sortKey="updated_at", limit=limit or 100, modelProviders=[],
                      sourceKinds=["cli", "vscode", "appServer"])
        candidates = {}
        for archived in (False, True):
            partition = set()
            try:
                async for rows in pages(client, "thread/list", dict(params, archived=archived), "data"):
                    batch = [record("codex", r["id"], r.get("name") or r.get("preview"),
                                    r.get("cwd"), r.get("updatedAt")) for r in rows
                             if isinstance(r, dict) and valid_id(r.get("id"))]
                    if limit is None:
                        yield batch
                        continue
                    for row in batch:
                        sid = row["id"]
                        partition.add(sid)
                        if sid not in candidates or row["updated"] > candidates[sid]["updated"]:
                            candidates[sid] = row
                    if len(partition) >= limit:
                        break
            except Exception:
                if candidates:
                    yield nsmallest(limit, candidates.values(), key=updated_order)
                raise
        if limit is not None:
            yield nsmallest(limit, candidates.values(), key=updated_order)


def agy_workspaces(uris):
    try:
        values = json.loads(uris)
    except (TypeError, ValueError):
        return []
    if not isinstance(values, list):
        return []
    paths = []
    for value in values:
        if not isinstance(value, str):
            continue
        try:
            uri = urlsplit(value)
        except ValueError:
            continue
        if uri.scheme == "file" and uri.netloc in ("", "localhost") and uri.path.startswith("/"):
            path = clean(unquote(uri.path))
            if path and path not in paths:
                paths.append(path)
    return paths


def agy_summaries(path, limit):
    saved = path.parent / "conversations"
    if not saved.is_dir():
        raise FileNotFoundError

    def read(options):
        with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro" + options,
                                                uri=True, timeout=0.5)) as db:
            db.create_function("session_time", 1, timestamp_seconds, deterministic=True)
            sql = """
                SELECT conversation_id, title, workspace_uris, last_modified_time
                FROM conversation_summaries
                WHERE step_count > 0 AND COALESCE(parent_conversation_id, '') = ''
                ORDER BY NULLIF(session_time(last_modified_time), 0) DESC, conversation_id
                LIMIT ? OFFSET ?
            """
            # Keep backfill pages in the same snapshot if a newer entry is missing on disk.
            db.execute("BEGIN")
            rows = []
            offset = 0
            while True:
                batch = db.execute(sql, (limit or -1, offset)).fetchall()
                for sid, title, uris, modified in batch:
                    if valid_id(sid) and any((saved / (sid + ext)).is_file() for ext in (".db", ".pb")):
                        workspaces = agy_workspaces(uris)
                        rows.append(record("agy", sid, title, workspaces[0] if workspaces else "",
                                           modified, projects=workspaces))
                        if len(rows) == limit:
                            return rows
                if limit is None or len(batch) < limit:
                    return rows
                offset += len(batch)

    def standalone_version():
        if any(path.with_name(path.name + suffix).exists() for suffix in ("-wal", "-journal")):
            return None
        stat = path.stat()
        return stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns

    # A checkpointed WAL database can have no sidecars. Read the stable
    # main file without asking SQLite to create them in the user's directory.
    version = standalone_version()
    if version is not None:
        try:
            rows = read("&immutable=1")
        except sqlite3.DatabaseError:
            if standalone_version() == version:
                raise
        else:
            if standalone_version() == version:
                return rows
    # An active writer requires SQLite's locked snapshot, including its WAL.
    return read("")


def agy_rows(limit=DISPLAY_LIMIT_PER_SOURCE):
    directory = Path(os.environ.get("AGENT_RELAY_AGY_DIR") or
                     Path.home() / ".gemini" / "antigravity-cli").expanduser().absolute()
    try:
        return agy_summaries(directory / "conversation_summaries.db", limit)
    except FileNotFoundError:
        raise RuntimeError("找不到本地 agy 会话索引或 conversations 目录") from None
    except (OSError, sqlite3.Error):
        raise RuntimeError("本地 agy 会话索引暂不可读或格式不兼容") from None


async def agy(limit=DISPLAY_LIMIT_PER_SOURCE):
    yield await asyncio.to_thread(agy_rows, limit)


def recent_claude_info(limit):
    # The pinned SDK's list_sessions(limit=...) reads every transcript before slicing.
    # Use its same per-file metadata reader after ranking by filesystem mtime.
    from claude_agent_sdk._internal import sessions

    files = []
    for path in sessions._get_projects_dir().glob("*/*.jsonl"):
        if sessions._validate_uuid(path.stem):
            try:
                info = path.stat()
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode):
                files.append((-info.st_mtime_ns, path))
    seen = set()
    for _, path in sorted(files):
        sid = path.stem
        if sid in seen:
            continue
        lite = sessions._read_session_lite(path)
        if lite is not None:
            info = sessions._parse_session_info_from_lite(sid, lite)
            if info is not None:
                yield info
                seen.add(sid)
                if len(seen) == limit:
                    return


def claude_rows(limit=DISPLAY_LIMIT_PER_SOURCE):
    from claude_agent_sdk import list_sessions

    infos = list_sessions() if limit is None else recent_claude_info(limit)
    return [record("claude", r.session_id, getattr(r, "custom_title", None) or getattr(r, "summary", None),
                   getattr(r, "cwd", None), getattr(r, "last_modified", None), milliseconds=True)
            for r in infos if valid_id(getattr(r, "session_id", None))]


async def claude(limit=DISPLAY_LIMIT_PER_SOURCE):
    yield await asyncio.to_thread(claude_rows, limit)


def gemini_rows(limit=DISPLAY_LIMIT_PER_SOURCE):
    """Only read header lines from local Gemini files, never browser or MCP state."""
    directory = Path.home() / "codexLib/gemini-sessions"
    try:
        if not stat.S_ISDIR(directory.lstat().st_mode):
            raise OSError("本地会话目录无效")
        # glob 在部分 Python 版本会吞掉 PermissionError，无法区分无报告和不可读。
        with os.scandir(directory) as entries:
            reports = [Path(entry.path) for entry in entries if entry.name.endswith(".jsonl")]
    except FileNotFoundError:
        return []
    files = []
    for path in reports:
        try:
            info = path.lstat()
            if stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and str(uuid.UUID(path.stem)) == path.stem:
                files.append((info.st_mtime_ns, path))
        except (OSError, ValueError):
            continue
    rows = []
    for _, path in sorted(files, reverse=True):
        try:
            with path.open("rb") as stream:
                meta = json.loads(stream.readline(8192))
            if meta["id"] != path.stem or type(meta["round"]) is not int or meta["round"] < 1:
                continue
            if meta["version"] == 1:
                cid = str(uuid.UUID(str(meta["codex_id"])))
                if str(uuid.uuid5(uuid.NAMESPACE_URL, "gemini-review:" + cid)) != path.stem:
                    continue
                label = "初审" if meta["round"] == 1 else f"复审 · 第 {meta['round']} 轮"
                short_id = cid[:8]
            elif (meta["version"] == 2 and meta["kind"] == "conversation" and "codex_id" not in meta
                  and uuid.UUID(path.stem).version == 4):
                label = f"对话 · 第 {meta['round']} 轮"
                short_id = path.stem[:8]
            else:
                continue
            rows.append(record("gemini", path.stem, f"{label} · {clean(meta.get('title')) or 'Gemini'} · {short_id}",
                               meta.get("project"), meta.get("updated")))
        except (KeyError, OSError, TypeError, ValueError):
            continue
        if limit and len(rows) >= limit:
            break
    return rows


async def gemini(limit=DISPLAY_LIMIT_PER_SOURCE):
    yield await asyncio.to_thread(gemini_rows, limit)


PROVIDERS = {"codex": codex, "agy": agy, "claude": claude, "gemini": gemini}


async def collect(sources, emit, *, limit=DISPLAY_LIMIT_PER_SOURCE):
    async def load(source):
        try:
            async for rows in PROVIDERS[source](limit):
                emit(dict(source=source, rows=rows))
        except FileNotFoundError:
            error = "找不到启动命令"
        except ImportError:
            error = "Claude SDK 加载失败，请运行 make setup"
        except TimeoutError:
            error = "会话接口超时"
        except RuntimeError as exc:
            error = str(exc)
        except Exception as exc:
            # Diagnostics must not echo session data or provider subprocess output.
            error = f"读取会话失败 ({type(exc).__name__})"
        else:
            error = ""
        emit(dict(source=source, done=True, error=error))

    await asyncio.gather(*(load(source) for source in sources))
