from pathlib import Path
import ast


ROOT = Path(__file__).resolve().parents[1]


def _assigned_collection(path, name):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == name
            for target in node.targets
        ):
            value = node.value
            if (
                isinstance(value, ast.Call)
                and isinstance(value.func, ast.Name)
                and value.func.id == "set"
            ):
                value = value.args[0]
            return set(ast.literal_eval(value))
    raise AssertionError(f"{name} assignment not found in {path}")


def test_signed_release_contains_explicit_python_package_markers():
    required = {
        "backend/__init__.py",
        "backend/strategy/__init__.py",
        "backend/market_data/__init__.py",
    }
    package_files = _assigned_collection(
        "deploy/package_binance_v3_research_release.py", "FILES"
    )
    installer_files = _assigned_collection(
        "deploy/binance_v3_research_installer.py", "EXPECTED"
    )

    assert required <= package_files
    assert required <= installer_files
    for relative in required:
        assert (ROOT / relative).is_file()
