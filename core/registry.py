"""Thread-safe registries for TaskAction plugins and WindowProvider backends."""

from __future__ import annotations

import threading
from typing import Optional

from core.interfaces import TaskAction, WindowProvider
from core.models import TargetWindowMatcher, WindowInfo


class ActionRegistry:
    """Stores built-in and dynamically loaded TaskAction implementations."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._actions: dict[str, TaskAction] = {}

    def register(self, action: TaskAction, replace: bool = True) -> None:
        if not action.action_id or not action.action_id.strip():
            raise ValueError(f"Action class {type(action).__name__} must define a non-empty action_id.")
        with self._lock:
            if not replace and action.action_id in self._actions:
                raise ValueError(f"Action '{action.action_id}' is already registered.")
            self._actions[action.action_id] = action

    def unregister(self, action_id: str) -> None:
        with self._lock:
            self._actions.pop(action_id, None)

    def clear_plugins(self, builtin_ids: set[str]) -> None:
        with self._lock:
            for key in list(self._actions.keys()):
                if key not in builtin_ids:
                    del self._actions[key]

    def get(self, action_id: str) -> Optional[TaskAction]:
        with self._lock:
            return self._actions.get(action_id)

    def list_actions(self) -> list[TaskAction]:
        category_rank = {
            "window automation": 0,
            "codex cli": 1,
            "cli & scripts": 2,
            "plugins": 3,
        }
        with self._lock:
            return sorted(
                self._actions.values(),
                key=lambda a: (
                    category_rank.get(a.category.lower(), 10),
                    a.category.lower(),
                    a.sort_order,
                    a.display_name.lower(),
                ),
            )


class CompositeWindowProvider(WindowProvider):
    """Aggregates multiple WindowProvider plugins (e.g. Win32 windows + Chrome tab provider)."""

    provider_id = "composite"
    display_name = "All Window Providers"

    def __init__(self, primary: WindowProvider) -> None:
        self._lock = threading.RLock()
        self._providers: dict[str, WindowProvider] = {primary.provider_id: primary}
        self._primary_id = primary.provider_id

    def register_provider(self, provider: WindowProvider) -> None:
        with self._lock:
            self._providers[provider.provider_id] = provider

    def unregister_provider(self, provider_id: str) -> None:
        with self._lock:
            if provider_id != self._primary_id:
                self._providers.pop(provider_id, None)

    def list_providers(self) -> list[WindowProvider]:
        with self._lock:
            return list(self._providers.values())

    def list_windows(self, include_hidden: bool = False) -> list[WindowInfo]:
        results: list[WindowInfo] = []
        with self._lock:
            providers = list(self._providers.values())
        for provider in providers:
            try:
                results.extend(provider.list_windows(include_hidden=include_hidden))
            except Exception:
                continue
        return results

    def is_valid(self, handle: int) -> bool:
        with self._lock:
            providers = list(self._providers.values())
        return any(p.is_valid(handle) for p in providers)

    def resolve(self, matcher: TargetWindowMatcher) -> Optional[WindowInfo]:
        with self._lock:
            preferred = self._providers.get(matcher.provider)
        if preferred is not None:
            hit = preferred.resolve(matcher)
            if hit is not None:
                return hit
        return super().resolve(matcher)
