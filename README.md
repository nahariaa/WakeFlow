# WakeFlow — Windows Keep-Awake & Extendable Window Task Scheduler

A zero-dependency (Python 3 standard library + Win32 `ctypes`) Windows desktop app that:

1. **Keeps your Windows system awake** using `SetThreadExecutionState` on a dedicated persistent thread (with an optional **Keep Display On** toggle).
2. **Lists all open top-level windows** via Win32 `EnumWindows` (filtered with `DwmGetWindowAttribute` + `GetWindowRect` to hide cloaked/zero-sized background windows, showing process name, title, PID, and state with right-click quick actions).
3. **Handles High-DPI Windows displays cleanly** (Per-Monitor v2 awareness, font-metric-calculated `Treeview` `rowheight`, DPI-scaled column widths, horizontal scrollbars, dynamic text wrapping, and a draggable split pane).
4. **Intuitive 3-step scheduling with an interactive clock & calendar** — click the date/time text to type naturally (`4:20 am`, `tomorrow 4:15am`, `+90m`, or `2026-12-23 04:20`), click **Clock & Date** to drag an analog clock dial and calendar grid, or tap quick chips (`+1m`, `+5m`, `+15m`, `+1h`, `+2h`, `04:20 AM`).
5. **Context-aware forms & extendable plugins** — conditional fields (`visible_when`), human-friendly labels (`choice_labels`), collapsible auto-retry presets, task details viewer, duplicate-to-editor, live filterable logs, and non-intrusive toast notifications.
6. **Supports both headless CLI and real interactive terminals** — avoiding `Error: stdout is not a terminal` for TUIs like `codex resume`.

---

## Quick Start on Windows

Requires **Python 3.10+** (no `pip install` needed):

```powershell
# Double-click run.bat, or run from PowerShell:
cd WakeFlow
py -3 main.py
```

If you don't have Python installed yet:
```powershell
winget install Python.Python.3.12
```

To build a standalone `.exe` (optional): run `build_exe.bat`. It outputs `dist\WakeFlow\WakeFlow.exe` with an editable `plugins\` folder beside it.

---

## Using It for Codex CLI Overnight

WakeFlow includes a dedicated drop-in plugin (`[Codex CLI] Resume Codex Session`) with **3 modes**:

1. **`exec_resume_headless` (Recommended overnight — works even if locked):**
   * Runs `codex exec resume <SESSION_ID|--last> "<prompt>"` headlessly with output captured to logs.
   * Set **Project folder** to your repo, **When to run** to `04:20:00` (5-min buffer after a 4:15 AM reset), **Max attempts** to `4`, **Retry delay** to `600`, and keep the retry regex (`usage limit|rate limit|429|try again later|timed out`).
   * Close the stalled Codex TUI first so only one process writes to the session transcript.
   * *(On Codex CLI < 0.172, set **Sandbox override** to `workspace-write` if file edits are needed.)*

2. **`interactive_new_terminal` (for interactive `codex resume` TUI):**
   * Spawns a **brand-new visible PowerShell window** with a real TTY (`CREATE_NEW_CONSOLE`, `-NoExit`, UTF-16LE `-EncodedCommand`) so you never hit `Error: stdout is not a terminal`.

3. **`type_into_selected_window` (types into an already-open PowerShell/Codex window):**
   * Keep the screen **unlocked**, pick the target PowerShell window on the left, check **only type prompt** if Codex is already open at its composer prompt (otherwise it types `codex resume ...`), and press **Test in 5s** against Notepad once to verify.

For general shell commands via **`[CLI & Scripts] Run Command / CLI`**:
* Use **`headless_captured`** for scripts/non-interactive commands (captures logs, retries, works while locked).
* Use **`new_terminal_window`** for any interactive CLI/TUI (like `codex resume`, `claude`, or REPLs) that needs a real terminal!

---

## Honest Reliability Notes (Read Before Sleeping!)

* **Chrome tabs vs. Windows:** Win32 `EnumWindows` lists every **open top-level window**. Each Chrome window appears with its *currently active* tab title. Inactive background tabs inside the same window are not separate OS windows—to list/target individual Chrome tabs, register a custom `WindowProvider` plugin (see `plugins/README.md`, e.g., using Chrome DevTools Protocol with `--remote-debugging-port=9222`).
* **Multi-window fallback safety:** When a window handle changes, fallback matching requires **both** Process and Title to match so WakeFlow never accidentally types into a different Windows Terminal or Chrome window.
* **Sleep / Lid / Power:** Keep your laptop **plugged into AC power** with the **lid open** (on Modern Standby laptops, closing the lid can override `SetThreadExecutionState`).
* **Lock screen (`Win+L`):** Windows intentionally blocks `SetForegroundWindow` and `SendInput` on the lock screen. WakeFlow detects this via `OpenInputDesktop` and refuses to type blindly (marking the task retryable instead). Disable auto-lock for window-typing actions, or use `exec_resume_headless` / `headless_captured`.
* **Windows Update:** Pause updates for the night so Windows doesn't force-restart.
* **Logs & Persistence:** Tasks are saved atomically to `data/tasks.json`; logs rotate at `data/logs/wakeflow.log`.

---

## Architecture (Built to Extend)

```text
WakeFlow/
├── main.py                       # Composition root
├── core/
│   ├── models.py                 # WindowInfo, ActionParam, ScheduledTask, RetryPolicy
│   ├── interfaces.py             # ABCs: KeepAwakeService, WindowProvider, InputController, TaskAction, TaskStore
│   ├── process_utils.py          # UTF-16LE PowerShell encoder, new-terminal launcher, headless runner, TTY error detection
│   ├── registry.py               # Thread-safe ActionRegistry & CompositeWindowProvider
│   ├── plugin_loader.py          # Drop-in plugins/*.py loader with hot reload
│   ├── store.py                  # Atomic JSON persistence
│   └── scheduler.py              # Drift-safe scheduler with retry regex & misfire grace window
├── platform_win/
│   ├── win32_defs.py             # Exact 32/64-bit ctypes structs (INPUT=40B x64 / 28B x86), DPI helpers, hotkey parser
│   ├── keep_awake.py             # Dedicated persistent-thread SetThreadExecutionState service
│   ├── window_provider.py        # EnumWindows + DWM cloaked + zero-size filtering (+ mock fallback off Windows)
│   ├── input_controller.py       # Verified focus, Unicode SendInput, Clipboard paste (+ restore)
│   └── factory.py                # Selects Win32 on Windows, safe mocks elsewhere
├── actions/                      # Built-in actions (SendText, SendHotkey, FocusWindow, RunCommand)
├── plugins/                      # Drop-in plugins (codex_resume_plugin.py, beep_notify_plugin.py, README.md)
├── ui/                           # DPI-aware Tkinter UI + dynamic ActionParamForm
└── tests/test_core.py            # Automated unit test suite
```

See `plugins/README.md` to add custom actions or custom window/tab providers.

## Running Tests

```powershell
py -3 -m unittest discover -s tests -v
```
