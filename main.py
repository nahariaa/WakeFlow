"""WakeFlow entry point: wires platform services, plugins, store, scheduler, and GUI."""

from __future__ import annotations

from pathlib import Path
import sys
import tkinter as tk

from actions.builtin import register_builtin_actions
from core.logging_setup import configure_logging
from core.plugin_loader import PluginLoader
from core.registry import ActionRegistry
from core.scheduler import SchedulerService
from core.store import JsonTaskStore
from platform_win.factory import create_platform_services
from platform_win.win32_defs import enable_dpi_awareness
from ui.app import WakeFlowApp


def main() -> None:
    if sys.platform == "win32":
        enable_dpi_awareness()

    base_dir = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
    data_dir = base_dir / "data"
    log_dir = data_dir / "logs"
    plugin_dir = base_dir / "plugins"

    logger, mem_log = configure_logging(log_dir)
    logger.info("Starting WakeFlow (platform=%s, base_dir=%s)", sys.platform, base_dir)

    platform = create_platform_services(logger=logger)
    action_registry = ActionRegistry()
    builtin_ids = register_builtin_actions(action_registry)

    plugin_loader = PluginLoader(
        plugin_dir=plugin_dir,
        action_registry=action_registry,
        window_provider=platform.window_provider,
        logger=logger.getChild("plugins"),
    )
    loaded, errors = plugin_loader.load_all(builtin_action_ids=builtin_ids)
    logger.info("Plugins loaded: %d (errors: %d)", loaded, len(errors))

    store = JsonTaskStore(data_dir)
    scheduler = SchedulerService(
        store=store,
        action_registry=action_registry,
        window_provider=platform.window_provider,
        input_controller=platform.input_controller,
        keep_awake=platform.keep_awake,
        logger=logger.getChild("scheduler"),
    )
    scheduler.start()

    root = tk.Tk()
    WakeFlowApp(
        root=root,
        store=store,
        action_registry=action_registry,
        builtin_action_ids=builtin_ids,
        plugin_loader=plugin_loader,
        window_provider=platform.window_provider,
        input_controller=platform.input_controller,
        keep_awake=platform.keep_awake,
        scheduler=scheduler,
        mem_log=mem_log,
        log_dir=log_dir,
        is_windows=platform.is_windows,
    )
    root.mainloop()


if __name__ == "__main__":
    main()
