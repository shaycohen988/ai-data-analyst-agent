"""Services may share `contracts` and nothing else, and nothing may leave the computer."""

import ast
import subprocess
import sys
from pathlib import Path

import pytest

SERVICES = Path(__file__).parent.parent / "services"
NAMES = [path.name for path in SERVICES.iterdir() if (path / "__init__.py").exists()]


@pytest.mark.parametrize("service", NAMES)
def test_service_imports_only_itself_and_contracts(service):
    ours = {"services", "jobs", "evals", "sample", "tests"}
    for path in (SERVICES / service).rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            modules = []
            if isinstance(node, ast.ImportFrom):
                assert node.level == 0, f"{path}: use absolute imports"
                modules = [node.module]
            elif isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            for module in modules:
                if module.split(".")[0] in ours:
                    assert module.startswith(f"services.{service}"), f"{path} imports {module}"


def test_the_embedding_runtime_reports_nothing():
    """It reads the setting when it is imported, so a new process is needed to see the order."""
    code = """
import os, sys
class Watch:
    def find_spec(self, name, *_):
        if name == "onnxruntime":
            print("off" if os.environ.get("ORT_DISABLE_TELEMETRY") == "1" else "ON")
sys.meta_path.insert(0, Watch())
import services.retrieval.embed
"""
    run = [sys.executable, "-c", code]
    root = SERVICES.parent
    assert subprocess.run(run, cwd=root, capture_output=True, text=True).stdout.strip() == "off"
