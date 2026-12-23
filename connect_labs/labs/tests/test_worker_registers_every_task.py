"""A worker that has just started knows every task labs defines.

Celery imports only ``<installed app>.tasks``. A task defined anywhere else is registered only if
one of those modules happens to import it, and the worker throws away a message naming a task it
does not have. Run in a fresh process: here, other tests have already imported everything.
"""

import ast
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]

SCRIPT = """
import django
django.setup()
from config.celery_app import app
app.loader.import_default_modules()
app.finalize()
print("\\n".join("TASK " + name for name in app.tasks))
"""


def _is_task(decorator) -> bool:
    node = decorator.func if isinstance(decorator, ast.Call) else decorator
    return ast.unparse(node) in ("celery_app.task", "app.task", "shared_task")


def _defined_tasks() -> set[str]:
    names = set()
    for path in (ROOT / "connect_labs").rglob("*.py"):
        relative = path.relative_to(ROOT)
        if "tests" in relative.parts:
            continue
        source = path.read_text(encoding="utf-8")
        if "task" not in source:
            continue
        module = ".".join(relative.with_suffix("").parts)
        for node in ast.parse(source).body:
            if not isinstance(node, ast.FunctionDef):
                continue
            for decorator in filter(_is_task, node.decorator_list):
                keywords = decorator.keywords if isinstance(decorator, ast.Call) else []
                given = [k.value.value for k in keywords if k.arg == "name" and isinstance(k.value, ast.Constant)]
                names.add(given[0] if given else f"{module}.{node.name}")
    return names


def test_a_fresh_worker_registers_every_task():
    result = subprocess.run([sys.executable, "-c", SCRIPT], cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr[-2000:]
    registered = {line[5:] for line in result.stdout.splitlines() if line.startswith("TASK ")}

    defined = _defined_tasks()
    assert "connect_labs.utils.tasks.send_mail_async" in defined
    assert defined - registered == set(), "import these from an installed app's tasks.py, or config/celery_app.py"
