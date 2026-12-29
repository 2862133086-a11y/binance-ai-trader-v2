from pathlib import Path
import pytest
from deploy.paper_api_import_closure import ImportClosureError, build_import_closure, _safe_source_path


def _write(root: Path, relative: str, content: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def test_follows_absolute_and_relative_backend_imports(tmp_path):
    _write(tmp_path, "backend/api/server.py", "from backend.api.app import create_app\n")
    _write(tmp_path, "backend/api/app.py", "from .auth import AuthManager\n")
    _write(tmp_path, "backend/api/auth.py", "class AuthManager: pass\n")
    result = build_import_closure(tmp_path)
    assert result["entrypoint"] == "backend/api/server.py"
    assert {item["path"] for item in result["files"]} == {
        "backend/api/server.py", "backend/api/app.py", "backend/api/auth.py"
    }
    assert all(len(item["sha256"]) == 64 for item in result["files"])


def test_fails_closed_on_missing_internal_import(tmp_path):
    _write(tmp_path, "backend/api/server.py", "import backend.api.missing\n")
    with pytest.raises(ImportClosureError, match="unresolved internal import"):
        build_import_closure(tmp_path)


def test_fails_closed_on_dynamic_import(tmp_path):
    _write(tmp_path, "backend/api/server.py", "import importlib\nname = get_module_name()\nimportlib.import_module(name)\n")
    with pytest.raises(ImportClosureError, match="dynamic import"):
        build_import_closure(tmp_path)


@pytest.mark.parametrize("relative", [
    "../outside.py", ".env", "backend/data/private.py", "backend/.venv/module.py",
    "backend/api/auth.sqlite3", "backend/api/private.pem",
])
def test_rejects_unsafe_or_non_source_paths(tmp_path, relative):
    with pytest.raises(ImportClosureError):
        _safe_source_path(tmp_path, relative)


def test_real_paper_api_closure_contains_auth_and_runtime():
    repository = Path(__file__).resolve().parents[1]
    result = build_import_closure(repository)
    paths = {item["path"] for item in result["files"]}
    assert "backend/api/auth.py" in paths
    assert "backend/api/app.py" in paths
    assert "backend/trading/paper_runtime.py" in paths
    assert "backend/trading/paper_trading_service.py" in paths
    assert "backend/security/redaction.py" in paths
    assert not any(
        part in {".git", ".venv", "venv", "__pycache__", "data", "logs", "runtime"}
        for item in result["files"] for part in Path(item["path"]).parts
    )


def test_includes_parent_package_initializers(tmp_path):
    _write(tmp_path, "backend/__init__.py", "ROOT_PACKAGE = True\n")
    _write(tmp_path, "backend/api/__init__.py", "API_PACKAGE = True\n")
    _write(tmp_path, "backend/api/server.py", "import backend.api.worker\n")
    _write(tmp_path, "backend/api/worker.py", "VALUE = 1\n")
    result = build_import_closure(tmp_path)
    assert {item["path"] for item in result["files"]} == {
        "backend/__init__.py",
        "backend/api/__init__.py",
        "backend/api/server.py",
        "backend/api/worker.py",
    }


@pytest.mark.parametrize("source", [
    "from importlib import import_module as load\nload(name)\n",
    "import importlib as il\nil.import_module(name)\n",
    "from builtins import __import__ as load\nload(name)\n",
])
def test_fails_closed_on_aliased_dynamic_imports(tmp_path, source):
    _write(tmp_path, "backend/api/server.py", source)
    with pytest.raises(ImportClosureError, match="dynamic import"):
        build_import_closure(tmp_path)


def test_accepts_namespace_packages_and_keeps_parent_initializers(tmp_path):
    _write(tmp_path, "backend/__init__.py", "ROOT = True\n")
    _write(tmp_path, "backend/api/server.py", "import backend.extensions\n")
    _write(tmp_path, "backend/extensions/plugin.py", "VALUE = 1\n")
    result = build_import_closure(tmp_path)
    paths = {item["path"] for item in result["files"]}
    assert "backend/__init__.py" in paths
    assert "backend/api/server.py" in paths


def test_rejects_internal_symlink_alias(tmp_path):
    target = tmp_path / "backend/api/real.py"
    target.parent.mkdir(parents=True)
    target.write_text("VALUE = 1\n", encoding="utf-8")
    alias = tmp_path / "backend/api/alias.py"
    alias.symlink_to(target)
    with pytest.raises(ImportClosureError, match="symbolic links"):
        _safe_source_path(tmp_path, "backend/api/alias.py")


@pytest.mark.parametrize("relative", [
    "backend/BACKUPS/private.py",
    "backend/LOGS/private.py",
    "backend/.GIT/config.py",
    "backend/.VENv/module.py",
    "backend/DATA/private.py",
    "backend/RUNTIME/state.py",
    "backend/NODE_MODULES/module.py",
    "backend/.EnV/secret.py",
    "backend/api/private.DB",
])
def test_rejects_case_variant_forbidden_paths(tmp_path, relative):
    with pytest.raises(ImportClosureError):
        _safe_source_path(tmp_path, relative)


def test_fails_closed_on_assigned_import_function_alias(tmp_path):
    _write(tmp_path, "backend/api/server.py", "import importlib as il\nloader = il.import_module\nload_again = loader\nload_again(module_name)\n")
    with pytest.raises(ImportClosureError, match="dynamic import"):
        build_import_closure(tmp_path)


def test_fails_closed_on_relative_dynamic_import_name(tmp_path):
    _write(tmp_path, "backend/api/server.py", "from importlib import import_module\nimport_module('.plugin', package='backend.api')\n")
    with pytest.raises(ImportClosureError, match="relative dynamic import"):
        build_import_closure(tmp_path)


def test_fails_closed_on_file_based_dynamic_import(tmp_path):
    _write(tmp_path, "backend/api/server.py", "import importlib.util\nimportlib.util.spec_from_file_location('backend.plugin', path)\n")
    with pytest.raises(ImportClosureError, match="file-based dynamic import"):
        build_import_closure(tmp_path)


def test_fails_closed_on_aliased_file_loader(tmp_path):
    _write(tmp_path, "backend/api/server.py",
           "from importlib.util import spec_from_file_location as load_file\nload_file('plugin', path)\n")
    with pytest.raises(ImportClosureError, match="file-based dynamic import"):
        build_import_closure(tmp_path)


@pytest.mark.parametrize("expression", ["exec(source)", "eval(expression)"])
def test_fails_closed_on_dynamic_code_execution(tmp_path, expression):
    _write(tmp_path, "backend/api/server.py", expression + "\n")
    with pytest.raises(ImportClosureError, match="dynamic code execution"):
        build_import_closure(tmp_path)


@pytest.mark.parametrize("source", [
    "import importlib\ngetattr(importlib, 'import_module')(module_name)\n",
    "import importlib as il\nloader = getattr(il, 'import_module')\nloader(module_name)\n",
    "import builtins\ngetattr(builtins, 'exec')(source)\n",
    "import builtins as bi\nrunner = bi.exec\nrun_again = runner\nrun_again(source)\n",
    "from builtins import exec as run\nrun(source)\n",
    "import builtins\ngetattr(builtins, '__import__')(module_name)\n",
    "import builtins\nrunner = builtins.eval\nrunner(expression)\n",
])
def test_fails_closed_on_getattr_and_builtin_dynamic_loaders(tmp_path, source):
    _write(tmp_path, "backend/api/server.py", source)
    with pytest.raises(ImportClosureError):
        build_import_closure(tmp_path)


@pytest.mark.parametrize("source", [
    "import builtins\nloader = __import__\nloader(module_name)\n",
    "import builtins\nbi = builtins\nloader = bi.__import__\nloader(module_name)\n",
    "import importlib\nil = importlib\nloader = il.import_module\nloader(module_name)\n",
])
def test_fails_closed_on_reassigned_loader_objects(tmp_path, source):
    _write(tmp_path, "backend/api/server.py", source)
    with pytest.raises(ImportClosureError, match="dynamic import"):
        build_import_closure(tmp_path)


def test_rejects_relative_import_that_escapes_backend_package(tmp_path):
    _write(tmp_path, "backend/api/server.py", "from ...outside import value\n")
    with pytest.raises(ImportClosureError, match="escapes package"):
        build_import_closure(tmp_path)
