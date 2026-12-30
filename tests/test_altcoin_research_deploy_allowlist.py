"""Guard the exact source closure shipped to the isolated research service.

This is a source-level deployment boundary test: if the monitor begins importing
another in-repository module, the release allowlist must be reviewed and updated.
"""
import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ENTRYPOINT = "backend/strategy/altcoin_monitor.py"
ALLOWED_SOURCE_FILES = frozenset(
    {
        "backend/strategy/altcoin_monitor.py",
        "backend/strategy/altcoin_public_snapshot.py",
        "backend/strategy/altcoin_scanner.py",
        "backend/strategy/altcoin_liquidity_impact.py",
        "backend/strategy/altcoin_anomaly.py",
        "backend/strategy/altcoin_anomaly_score_v2.py",
        "backend/market_data/order_book_history.py",
        "backend/security/redaction.py",
        "backend/security/__init__.py",
        "backend/market_data/binance_futures.py",
        "backend/market_data/kline_provider.py",
        "backend/market_data/kline_integrity_checker.py",
        "backend/market_data/market_data_cache.py",
        "backend/market_data/data_validator.py",
        "backend/market_data/http_client.py",
        "backend/market_data/__init__.py",
    }
)


def _module_file(module_parts):
    if not module_parts:
        return None
    stem = Path(*module_parts)
    module_path = stem.with_suffix(".py").as_posix()
    package_path = (stem / "__init__.py").as_posix()
    if (ROOT / module_path).is_file():
        return module_path
    if (ROOT / package_path).is_file():
        return package_path
    return None


def _add_with_package_initializers(found, candidate):
    found.add(candidate)
    parent = Path(candidate).parent
    while parent != Path("."):
        initializer = (parent / "__init__.py").as_posix()
        # The V3 signed release deliberately adds explicit top-level package
        # markers to avoid collisions with third-party "backend" packages.
        # The isolated V2.2 altcoin release does not ship these two files:
        # it installs into the existing application package tree.
        if initializer in {"backend/__init__.py", "backend/strategy/__init__.py"}:
            continue
        if (ROOT / initializer).is_file():
            found.add(initializer)
        parent = parent.parent


def _local_imports(source_path):
    source = (ROOT / source_path).read_text(encoding="utf-8")
    tree = ast.parse(source, filename=source_path)
    module_parts = list(Path(source_path).with_suffix("").parts)
    if module_parts[-1] == "__init__":
        package_parts = module_parts[:-1]
    else:
        package_parts = module_parts[:-1]

    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                candidate = _module_file(alias.name.split("."))
                if candidate:
                    _add_with_package_initializers(found, candidate)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                keep = max(0, len(package_parts) - node.level + 1)
                base = package_parts[:keep]
                if node.module:
                    base.extend(node.module.split("."))
            else:
                base = node.module.split(".") if node.module else []

            candidate = _module_file(base)
            if candidate:
                _add_with_package_initializers(found, candidate)
                if candidate.endswith("/__init__.py"):
                    for alias in node.names:
                        child = _module_file(base + alias.name.split("."))
                        if child:
                            _add_with_package_initializers(found, child)
            elif node.module is None:
                for alias in node.names:
                    child = _module_file(base + alias.name.split("."))
                    if child:
                        _add_with_package_initializers(found, child)
    return found


def test_altcoin_research_runtime_import_closure_is_explicitly_allowlisted():
    pending = [ENTRYPOINT]
    visited = set()
    while pending:
        current = pending.pop()
        if current in visited:
            continue
        visited.add(current)
        print(f"[import-closure] visiting={current} pending={len(pending)} visited={len(visited)}", flush=True)
        pending.extend(_local_imports(current) - visited)

    unexpected = visited - ALLOWED_SOURCE_FILES
    missing = ALLOWED_SOURCE_FILES - visited
    assert not unexpected, f"Unreviewed local imports in research runtime: {sorted(unexpected)}"
    assert not missing, f"Allowlist contains files outside the entrypoint import closure: {sorted(missing)}"


def test_altcoin_research_allowlist_contains_only_regular_python_source_files():
    for relative_path in ALLOWED_SOURCE_FILES:
        path = ROOT / relative_path
        assert path.is_file(), f"Missing allowlisted source: {relative_path}"
        assert path.suffix == ".py"
        assert not path.is_symlink(), f"Symlink is not allowed: {relative_path}"
        assert path.stat().st_size <= 512 * 1024, f"Source file exceeds size limit: {relative_path}"


def test_signed_release_and_installer_allowlists_match_runtime_import_closure():
    import ast

    expected = set(ALLOWED_SOURCE_FILES)
    packager = ast.parse((ROOT / "deploy/package_altcoin_research_release.py").read_text(encoding="utf-8"))
    installer = ast.parse((ROOT / "deploy/binance_altcoin_research_installer.py").read_text(encoding="utf-8"))

    def assigned_string_set(tree, name):
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == name for target in node.targets):
                return set(ast.literal_eval(node.value))
        raise AssertionError(f"Missing {name} deployment allowlist")

    assert assigned_string_set(packager, "FILES") == expected
    assert assigned_string_set(installer, "EXPECTED") == expected
