# Extending WakeFlow with Plugins

Drop any `.py` file (not starting with `_`) into this `plugins/` directory, then click **Reload Plugins** in the app—no core code changes required.

## 1. Add a Custom Action (`TaskAction`)

```python
from core.interfaces import ExecutionContext, TaskAction
from core.models import ActionParam, ParamType, ScheduledTask, TaskExecutionResult

class MyAction(TaskAction):
    action_id = "my_custom_action"
    display_name = "My Custom Action"
    description = "What this action does."
    requires_window = False  # True if the user must pick a window
    category = "Plugins"

    def parameters(self) -> list[ActionParam]:
        return [
            ActionParam(key="msg", label="Message", param_type=ParamType.STRING, required=True),
        ]

    def execute(self, task: ScheduledTask, context: ExecutionContext) -> TaskExecutionResult:
        context.logger.info("Running: %s", task.params.get("msg"))
        return TaskExecutionResult(success=True, message="Done!")

def register(action_registry) -> None:
    action_registry.register(MyAction())
```

WakeFlow automatically validates required parameters and renders the GUI form fields from `parameters()`.

## 2. Add a Custom Window / Tab Source (`WindowProvider`)

To list individual **Chrome/Edge tabs** (e.g. via Chrome DevTools Protocol on `--remote-debugging-port=9222` or Windows UI Automation) or remote SSH sessions, subclass `WindowProvider` and register it:

```python
def register(action_registry, window_provider) -> None:
    window_provider.register_provider(MyChromeTabProvider())
```
