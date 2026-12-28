# agent-relay

Gemini Web conversations and reviews shared with the Mac appear in the Space + # picker from local metadata under `~/codexLib/gemini-sessions/` on the terminal host. Search for `gemini` and press Enter to insert the local session UUID. This file source refreshes on each opening and does not start a CLI or connect to MCP. Use `agent-relay list --source gemini --summary` to check its count.

[中文](README.md) | English

Reference past sessions across **Codex CLI**, **Claude Code**, and **agy CLI**, and switch seamlessly between multiple live CLIs within a single terminal window.

- **Cross-CLI session references**: Press `Space + #` in any CLI's draft input to open a searchable, unified session picker. Selecting an entry inserts the full session ID directly into your draft, making it easy to hand off context between AI tools.
- **Single-window multi-CLI switching**: Launch and switch between Codex, Claude Code, and agy on demand inside the same terminal. Background processes stay running, and switching back restores the recent viewport so you can continue editing unsent drafts.
- **Zero-intrusion integration**: Shell functions in `zsh` dynamically resolve vendor binaries from your current `PATH`, staying compatible with existing isolation launchers and official upgrade commands. Non-interactive commands and pipes pass straight through to the underlying CLI.
- **Identical locally and over SSH**: Operates directly on the active PTY with no external window manager required, providing the same experience in Terminal, iTerm2, IDE integrated terminals, and SSH sessions into a Mac.

---

## Quick Start

### Requirements

- **OS & Shell**: macOS + `zsh`
- **Python**: 3.11 or newer
- **AI CLIs**: One or more of `codex`, `claude`, and `agy` installed on your current `PATH`

### 1. Clone and install dependencies

```sh
git clone https://github.com/usafancyei/agent-relay.git
cd agent-relay
make setup
```

`make setup` creates a project-local virtual environment (`.venv/`) and installs the pinned Claude Agent SDK. The terminal UI and PTY wrapper rely exclusively on the Python standard library.

> If your default `python3` is older than 3.11, specify an interpreter explicitly, e.g. `make setup PYTHON=python3.12`.

### 2. Verify data sources

```sh
# Recommended: verify each installed source individually (codex / claude / agy)
./agent-relay list --source codex --summary

# Summarize session counts across all sources (never prints titles or private content)
./agent-relay list --summary
```

When summarizing all sources, if any source's binary, SDK, or local index is unavailable, stderr reports the reason for that source and the command exits with status `1`. All other sources remain usable.

### 3. Integrate with zsh

**Try temporarily** (current terminal window only):

```zsh
source ./shell/agent-relay.zsh
```

**Enable permanently** (recommended): add the line below to `~/.zshrc` (using your actual checkout path), then run `source ~/.zshrc` or open a new terminal:

```zsh
source "/path/to/agent-relay/shell/agent-relay.zsh"
```

Once configured, run `codex`, `claude`, or `agy` as usual in Terminal, iTerm2, or an IDE integrated terminal. A global `agent-relay` command is also provided.

- **Already-running CLIs**: Restart them after enabling integration, then use each CLI's built-in `resume` feature to return to your previous session.
- **Bypass the wrapper temporarily**: Run `command codex`, `command claude`, or `command agy` to invoke the original binary directly.
- **Remove integration**: Delete the `source` line from `~/.zshrc` and open a new zsh window.
- **Upgrading from `session-ref`**: Update `~/.zshrc` from `shell/session-ref.zsh` to `shell/agent-relay.zsh`, and rename any `SESSION_REF_TRIGGER` / `SESSION_REF_AGY_DIR` environment variables to `AGENT_RELAY_TRIGGER` / `AGENT_RELAY_AGY_DIR` (legacy variable names are no longer read).

---

## Keyboard Shortcuts

| Context | Key / Input | Action |
| --- | --- | --- |
| Open session picker | `Space` + `#` | Open the searchable cross-CLI session list |
| Filter in picker | Type directly (space-separated terms) | Match by tool name, title, project path, or partial ID |
| Edit search query | `Backspace` / `Option+Backspace`* / `Ctrl+U` | Delete char / delete word / clear search |
| Browse picker | `↑` `↓` / `Page Up` `Page Down` / `Tab` | Move / page / toggle **Time view** and **Project view** |
| Confirm / cancel picker | `Enter` / `Esc` (or `Ctrl+C`) | Insert full session ID / cancel and keep original input |
| Launch or switch CLI by name | `Space` + `\codex` / `\claude` / `\agy` + `Enter` | Launch in the current project on first use, or switch back to the running process |
| Cycle live CLIs | `Ctrl+\` / `Ctrl+/` | Switch to the previous / next running CLI |
| Replay main-screen buffer | `Page Up` inside the CLI switcher | Replay the active CLI's main-screen output; type a full CLI name first to pick a target |

> \* Word deletion with `Option+Backspace` only works in terminals that send legacy `Esc`-prefixed sequences; in CSI-u keyboard mode, use `Ctrl+U` to clear the search query.

---

## Usage Guide

### 1. Reference past sessions in a draft

Inside a `codex`, `claude`, or `agy` prompt launched through `agent-relay`:

1. Type **ASCII space + `#`** directly to open the searchable session picker in the current terminal.
2. Type keywords to filter the 5 most recently updated sessions from each source. Matching works across tool names, session titles, project paths, and partial IDs; separate multiple terms with spaces, or paste search text directly.
3. Use `↑` / `↓` or `Page Up` / `Page Down` to select a session, and press `Tab` to switch between **Time view** and **Project view** (preserving both your query and current selection).
4. Press `Enter` to insert the full session ID right after the space and return to your draft so you can keep editing before sending.

**Accidental-trigger protection and cancellation**:

- Typing `#` on its own (without a freshly typed leading space) stays in your draft and will not open the picker; plain `@` also passes through to the CLI normally.
- Pressing `Esc` (or `Ctrl+C`) cancels the picker and preserves the typed space and `#` in your draft.
- Terminals such as Terminal and iTerm2 wrap pasted text with bracketed paste markers, so pasted content containing `#` passes straight through without opening the picker. (If a custom keybinding simulates pasting as individual keystrokes, the PTY sees them as normal typing.)

### 2. Switch between multiple CLIs in one terminal window

#### Launch or switch by name

After starting any CLI in an `agent-relay`-enabled terminal, type **ASCII space + backslash `\`**, enter the target CLI name, and press `Enter`:

| Input (preceded by an ASCII space) | Switches to on `Enter` |
| --- | --- |
| `\codex` | Codex |
| `\claude` | Claude Code |
| `\agy` | agy |

- **On-demand launch, background keep-alive**: Switching to a CLI for the first time launches it in the current session's working directory; switching back reattaches to the same running process, restores its recent viewport, and preserves any unsent draft. Background CLIs keep running and wait for you to switch back if they need interactive confirmation or terminal responses.
- **Viewport restoration over slow SSH**: Switching by name or shortcut repaints only the currently visible recent viewport by default. If neither the screen contents nor window size changed, the cached frame is reused. When output relies on complex terminal-interpreted drawing, the relevant buffer is replayed to preserve layout.
- **Replay earlier output on demand**: Type `Space + \` to open the switcher, then press `Page Up` to replay the current CLI's main-screen buffer—or type a target CLI name first and press `Page Up`. The main-screen buffer holds up to 512 KiB in memory for the lifetime of the terminal process. If the target CLI is running full-screen on the alternate screen, the switcher prompts you to use that CLI's built-in history feature instead.
- **Stays out of normal typing**:
  - Typing space and `\` back-to-back opens the switcher immediately. Pausing for ~150 ms after pressing space forwards the space to the active CLI first (so spacebar paging or checkbox toggling still works); pressing `\` afterwards still opens the switcher while keeping the already-sent space.
  - Inside the switcher, press `Ctrl+U` to clear the name or `Esc` to cancel. If what you type no longer matches any CLI name (such as `Space` + `\path`), the switcher closes automatically and writes the literal text back into your draft.
  - Bracketed pastes go straight to the active CLI.

#### Cycle quickly with shortcuts

When multiple CLIs are open in the same window, cycle between them without typing a name:

- **`Ctrl+\`**: Switch to the previous CLI
- **`Ctrl+/`**: Switch to the next CLI

For example, after opening Codex, Claude, and agy in order, pressing `Ctrl+/` from agy wraps around to Codex, and pressing it again moves to Claude; pressing `Ctrl+\` then goes back to Codex. When only one CLI is running in the window, neither shortcut switches. Once you type or paste into a draft, open the session picker, or switch by name, the next cycle restarts from the most-recently-used order.

> **Terminal key compatibility notes**:
> - Some legacy terminals emit the same control byte for both `Ctrl+/` and `Ctrl+_`. When only one CLI is active in the window, that byte passes through to the CLI (e.g., for undo); when multiple CLIs are running, it cycles to the next CLI. In terminals that distinguish the two keys, `Ctrl+_` always goes to the active CLI.
> - In VS Code's integrated terminal on Windows (such as Remote-SSH to a Mac), if `Ctrl+\` triggers **Split Editor**, add `"-workbench.action.splitEditor"` to `terminal.integrated.commandsToSkipShell` so the key reaches the terminal. See the [VS Code terminal keyboard shortcuts docs](https://code.visualstudio.com/docs/terminal/advanced#_keyboard-shortcuts-and-the-shell).

#### Process and window lifecycle

- Each terminal window independently manages the CLIs it launches.
- Exiting the active CLI cleanly switches back to the most recently used CLI that is still running; exiting the last remaining CLI returns you to the shell.
- Closing the terminal window or dropping the SSH connection terminates the group of CLI processes started in that window.

### 3. Direct CLI invocation

If you prefer not to modify `~/.zshrc`, or want to inspect sessions from a script, invoke `agent-relay` directly (use `./agent-relay` if you have not sourced the shell helper):

```sh
# Launch an interactive CLI directly (original CLI flags pass through as usual)
agent-relay run codex
agent-relay run claude --resume
agent-relay run agy

# List recent sessions (current project first, newest updated first)
agent-relay list

# Group sessions by project
agent-relay list --by-project

# Filter to a single source
agent-relay list --source codex

# Print only per-source session counts (without titles)
agent-relay list --summary
```

> Non-interactive invocations (such as `--help`, `--version`, `codex exec`, `claude -p`, `agy --prompt`, or redirected stdin/stdout) automatically pass straight through to the underlying CLI without wrapping a PTY.

### 4. Using over SSH to a Mac

After installing and configuring `~/.zshrc` on the remote Mac, connect via `ssh user@mac` and run `codex`, `claude`, or `agy` as normal. The session picker reads sessions belonging to the current user on the remote Mac and renders directly inside your SSH window.

You can also launch a remote CLI or list sessions in a single command from the client (replace `~/agent-relay` with your actual checkout path):

```sh
# -t allocates a pseudo-terminal for the remote interactive CLI
ssh -t user@mac '~/agent-relay/agent-relay run codex'

# Print the remote session list only
ssh user@mac '~/agent-relay/agent-relay list'
```

---

## Configuration

- **Customize the session picker trigger**: Set the `AGENT_RELAY_TRIGGER` environment variable to a single printable ASCII character, optionally preceded by one ASCII space (default: `' #'`).

  ```zsh
  # Trigger on % alone
  export AGENT_RELAY_TRIGGER='%'

  # Trigger on ASCII space followed by %
  export AGENT_RELAY_TRIGGER=' %'
  ```

  > Explicitly setting `export AGENT_RELAY_TRIGGER=' \'` (one ASCII space plus one backslash inside single quotes) gives the session picker priority over the CLI switcher for that sequence.

- **Disable terminal colors**: Set `NO_COLOR=1` to disable picker color styling.

---

## Session Sources and Ordering

| Source | Data Interface & Fields | Reference |
| --- | --- | --- |
| **Codex** | Queries `thread/list` via `codex app-server` for recent active and archived threads, then merges the 5 most recent | [App Server Docs](https://developers.openai.com/codex/app-server/) |
| **Claude Code** | Scans session files from newest to oldest by modification time using the pinned Claude Agent SDK, stopping once 5 valid sessions are collected | [Agent SDK Docs](https://code.claude.com/docs/en/agent-sdk/python#list_sessions) |
| **Gemini Web** | Local headers in `~/codexLib/gemini-sessions/`, refreshed every time the picker opens. Available for references only | — |
| **agy** | Performs a read-only query against local `~/.gemini/antigravity-cli/conversation_summaries.db` and verifies IDs against saved files under `conversations/`. Untitled sessions remain searchable and selectable | — |

On the first `Space + #`, all three sources are queried in parallel so results from faster sources become selectable immediately. Closing the picker allows the in-flight fetch to finish. Reopening within 30 seconds of completion reuses that window's cached results; reopening after 30 seconds displays the cached results immediately while refreshing in the background. If a source fails to refresh, the picker reports the reason and retains that source's previous results. If a reader process fails to start, the next open retries automatically. The cache is released when the window exits.

Listing `agy` sessions runs entirely locally without launching `agy acp`. To point at a custom data directory, set `AGENT_RELAY_AGY_DIR` to the directory containing the index database and `conversations/`. If the index is missing or uses an incompatible schema, the picker displays an error for that source.

- **Limit and ordering**: Both the picker and `list` take the **5 most recently updated** sessions from each of Codex, Claude, agy, and Gemini Web, up to **20 sessions** total. Keyword filtering, current-project prioritization, and project grouping all operate within this set. Use `list --summary` to count all sessions per source.
- **Project grouping**: Git repositories are grouped by their nearest `.git` root (launching from different subdirectories of the same repo maps to one project); non-Git directories use their symlink-resolved absolute path; when Codex is launched with `-C` or `--cd`, that target directory is used.
- **Fault tolerance and safety**: If a source is not installed or fails to load, the reason appears near the bottom of the list without blocking other sources. Session IDs are hidden in the list UI, metadata travels only over local pipes, and on `Enter` the ID format is validated before writing exclusively back to the originating PTY.

---

## Development and Testing

```sh
make test
```

`make test` runs the standard-library `unittest` suite covering protocol parsing, split escape sequences, argument forwarding, zsh entry points, combinations of all three CLIs and sources, and concurrent terminal scenarios.

If you change input handling or full-screen restoration logic, perform additional manual checks in both a local terminal and an interactive SSH session: open the picker in the middle of a multi-byte/CJK draft and keep editing after insertion, test `Esc` cancellation, plain `@`, real bracketed paste, window resizing, and multi-CLI switching, and verify data sources with `./agent-relay list --summary`.
