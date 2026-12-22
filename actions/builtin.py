"""Registration helper for all built-in WakeFlow actions."""

from __future__ import annotations

from actions.focus_window import FocusWindowAction
from actions.run_command import RunCommandAction
from actions.send_hotkey import SendHotkeyAction
from actions.send_text import SendTextAction
from core.registry import ActionRegistry


def register_builtin_actions(registry: ActionRegistry) -> set[str]:
    builtins = [
        SendTextAction(),
        SendHotkeyAction(),
        FocusWindowAction(),
        RunCommandAction(),
    ]
    ids: set[str] = set()
    for action in builtins:
        registry.register(action, replace=True)
        ids.add(action.action_id)
    return ids
