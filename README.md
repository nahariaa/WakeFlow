# WakeFlow — Windows Keep-Awake & Extendable Window Task Scheduler

A zero-dependency (Python 3 standard library + Win32 `ctypes`) Windows desktop app that:

1. **Keeps your Windows system awake** using `SetThreadExecutionState` on a dedicated persistent thread (with an optional **Keep Display On** toggle).
2. **Lists all open top-level windows** via Win32 `EnumWindows` (filtered with `DwmGetWindowAttribute` to hide cloaked background UWP apps, showing process name, title, PID, and minimized state).
3. **Lets you pick a window & schedule tasks** (exact local time or delay from now, plus a **Test in 5s** button).
4. **Automates safely & reliably** with verified foreground focus, Unicode `SendInput` / Clipboard paste (`Ctrl+V` or `Shift+Insert`, restoring prior clipboard text), hotkey combos, and a headless **Run Command / CLI** runner that works even when Windows is locked.
5. **Is cleanly extendable** via drop-in plugins in `plugins/` (no core or UI edits needed).

---

## Quick Start on Windows

Requires **Python 3.10+** (no `pip install` needed):

```powershell
# Double-click run.bat, or run from PowerShell:
cd wakeflow
py -3 main.py
```

If you don't have Python installed yet:
```powershell
winget install Python.Python.3.12
```

To build a standalone `.exe` (optional): run `build_exe.bat`. It outputs `dist\WakeFlow\WakeFlow.exe` with an editable `plugins\` folder beside it.

---

## Using It for Codex CLI Overnight

You have **two ways** depending on whether your laptop stays unlocked or locks overnight:

* **Most reliable (works even if locked):** Pick action **`[CLI & Scripts] Run Command / CLI (Works While Locked)`**, enter:
  ```text
  codex exec resume <SESSION_ID> "Continue from where you stopped and finish the ongoing task."
  ```
  Set **Working directory** to your repo, **When to run** to `04:20:00` (5-min buffer after the 4:15 AM reset), **Max attempts** to `4`, **Retry delay** to `600`, and keep the prefilled retry regex (`usage limit|rate limit|429|try again later|timed out`). Close the stalled Codex TUI first so only one process writes to the session transcript.

* **Typing into an existing PowerShell window:** Keep the PowerShell window open and screen **unlocked**, pick it from **Open Windows**, choose **`[Window Automation] Type Text into Window (+ Enter)`**, enter your text/command, select `clipboard_ctrl_v` (or `unicode_sendinput`), click **Test in 5s** against a Notepad window first to verify, then schedule for `04:20:00`.

---

## Honest Reliability Notes (Read Before Sleeping!)

* **Chrome tabs vs. Windows:** Win32 `EnumWindows` lists every **open top-level window**. Each Chrome window appears with its *currently active* tab title. Inactive background tabs inside the same window are not separate OS windows—to list/target individual Chrome tabs, register a custom `WindowProvider` plugin (see `plugins/README.md`, e.g., using Chrome DevTools Protocol with `--remote-debugging-port=9222`).
* **Sleep / Lid / Power:** Keep your laptop **plugged into AC power** with the **lid open** (on Modern Standby laptops, closing the lid can override `SetThreadExecutionState`).
* **Lock screen (`Win+L`):** Windows intentionally blocks `SetForegroundWindow` and `SendInput` on the lock screen. WakeFlow detects this via `OpenInputDesktop` and refuses to type blindly (marking the task retryable instead). Disable auto-lock if using window-typing actions, or use **Run Command / CLI**.
* **Windows Update:** Pause updates for the night so Windows doesn't force-restart.
* **Logs & Persistence:** Tasks are saved atomically to `data/tasks.json`; logs rotate at `data/logs/wakeflow.log`.

---

## Architecture (Built to Extend)

```text
wakeflow/
├── main.py                       # Composition root
├── core/
│   ├── models.py                 # WindowInfo, ActionParam, ScheduledTask, RetryPolicy
│   ├── interfaces.py             # ABCs: KeepAwakeService, WindowProvider, InputController, TaskAction, TaskStore
│   ├── registry.py               # Thread-safe ActionRegistry & CompositeWindowProvider
│   ├── plugin_loader.py          # Drop-in plugins/*.py loader with hot reload
│   ├── store.py                  # Atomic JSON persistence
│   └── scheduler.py              # Drift-safe scheduler with retry regex & misfire grace window
├── platform_win/
│   ├── win32_defs.py             # Exact 32/64-bit ctypes structs (INPUT=40B x64 / 28B x86) & hotkey parser
│   ├── keep_awake.py             # Dedicated persistent-thread SetThreadExecutionState service
│   ├── window_provider.py        # EnumWindows + DWM cloaked filtering (+ mock fallback off Windows)
│   ├── input_controller.py       # Verified focus, Unicode SendInput, Clipboard paste (+ restore)
│   └── factory.py                # Selects Win32 on Windows, safe mocks elsewhere
├── actions/                      # Built-in actions (SendText, SendHotkey, FocusWindow, RunCommand)
├── plugins/                      # Drop-in user plugins (includes beep_notify_plugin.py & README)
├── ui/                           # Modular Tkinter UI + auto-generated ActionParamForm
└── tests/test_core.py            # Automated unit test suite
```

See `plugins/README.md` to add custom actions or custom window/tab providers (such as Chrome tab discovery, Slack/Telegram alerts, or recurring schedules).

## Running Tests

```powershell
py -3 -m unittest discover -s tests -v
```
