"""Services may share `contracts` and nothing else."""

import ast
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
