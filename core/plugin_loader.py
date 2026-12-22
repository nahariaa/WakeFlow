"""Dynamic plugin loader for drop-in Python files in plugins/."""

from __future__ import annotations

import importlib.util
import inspect
import logging
from pathlib import Path
from typing import Optional

from core.interfaces import TaskAction, WindowProvider
from core.registry import ActionRegistry, CompositeWindowProvider


class PluginLoader:
    """Loads *.py plugins exporting register(registry, window_provider=...) or TaskAction subclasses."""

    def __init__(
        self,
        plugin_dir: Path,
        action_registry: ActionRegistry,
        window_provider: Optional[CompositeWindowProvider] = None,
        logger: Optional[logging.Logger] = None,
    ) -> None:
        self.plugin_dir = plugin_dir
        self.action_registry = action_registry
        self.window_provider = window_provider
        self.logger = logger or logging.getLogger("wakeflow.plugins")
        self._loaded_files: list[str] = []
        self._errors: dict[str, str] = {}

    @property
    def loaded_files(self) -> list[str]:
        return list(self._loaded_files)

    @property
    def errors(self) -> dict[str, str]:
        return dict(self._errors)

    def load_all(self, builtin_action_ids: Optional[set[str]] = None) -> tuple[int, dict[str, str]]:
        """Discover and import every non-underscore .py file inside plugin_dir."""
        self.plugin_dir.mkdir(parents=True, exist_ok=True)
        if builtin_action_ids is not None:
            self.action_registry.clear_plugins(builtin_action_ids)

        self._loaded_files = []
        self._errors = {}
        loaded_count = 0

        for path in sorted(self.plugin_dir.glob("*.py")):
            if path.name.startswith("_"):
                continue
            try:
                self._load_single_file(path)
                self._loaded_files.append(path.name)
                loaded_count += 1
            except Exception as exc:
                self._errors[path.name] = str(exc)
                self.logger.exception("Failed to load plugin %s: %s", path.name, exc)

        return loaded_count, dict(self._errors)

    def _load_single_file(self, path: Path) -> None:
        module_name = f"wakeflow_user_plugin_{path.stem}"
        spec = importlib.util.spec_from_file_location(module_name, path)
        if spec is None or spec.loader is None:
            raise ImportError(f"Could not create module spec for {path}")

        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        # Preferred hook: def register(action_registry, window_provider=None)
        register_fn = getattr(module, "register", None)
        if callable(register_fn):
            sig = inspect.signature(register_fn)
            if len(sig.parameters) >= 2 and self.window_provider is not None:
                register_fn(self.action_registry, self.window_provider)
            else:
                register_fn(self.action_registry)
            self.logger.info("Loaded plugin via register(): %s", path.name)
            return

        # Convenience fallback: auto-register concrete TaskAction / WindowProvider subclasses.
        found = 0
        for _, obj in inspect.getmembers(module, inspect.isclass):
            if obj.__module__ != module.__name__:
                continue
            if issubclass(obj, TaskAction) and obj is not TaskAction and not inspect.isabstract(obj):
                self.action_registry.register(obj())
                found += 1
            elif (
                self.window_provider is not None
                and issubclass(obj, WindowProvider)
                and obj is not WindowProvider
                and not inspect.isabstract(obj)
            ):
                self.window_provider.register_provider(obj())
                found += 1

        if found == 0:
            raise ValueError(
                f"Plugin '{path.name}' exposes neither register() nor any TaskAction/WindowProvider subclass."
            )
        self.logger.info("Loaded plugin %s (%d extension(s))", path.name, found)
