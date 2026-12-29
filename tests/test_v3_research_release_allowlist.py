"""Guard the exact source closure shipped in the V3 research release."""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENTRYPOINTS = (
    "backend/market_data/binance_v3_research_runtime.py",
    "backend/market_data/v3_public_publisher.py",
)
ALLOWED_SOURCE_FILES = frozenset([
    "backend/__init__.py",
    "backend/market_data/binance_v3_research_runtime.py",
    "backend/market_data/binance_v3_research_pipeline.py",
    "backend/market_data/binance_v3_universe.py",
    "backend/market_data/coingecko_market_cap.py",
    "backend/market_data/binance_v3_collector.py",
    "backend/market_data/binance_depth_websocket.py",
    "backend/market_data/binance_futures.py",
    "backend/market_data/order_book_sync.py",
    "backend/market_data/order_book_history.py",
    "backend/market_data/v3_public_snapshot.py",
    "backend/market_data/v3_public_publisher.py",
    "backend/market_data/data_validator.py",
    "backend/market_data/http_client.py",
    "backend/market_data/kline_provider.py",
    "backend/market_data/kline_integrity_checker.py",
    "backend/market_data/market_data_cache.py",
    "backend/market_data/__init__.py",
    "backend/strategy/altcoin_anomaly_score_v3.py",
    "backend/strategy/altcoin_anomaly_v3_assembler.py",
    "backend/strategy/altcoin_anomaly_v3_btc.py",
    "backend/strategy/altcoin_anomaly_v3_data.py",
    "backend/strategy/altcoin_anomaly_v3_funding.py",
    "backend/strategy/altcoin_anomaly_v3_ma.py",
    "backend/strategy/altcoin_anomaly_v3_mtf.py",
    "backend/strategy/altcoin_anomaly_v3_oi.py",
    "backend/strategy/altcoin_anomaly_v3_orderbook.py",
    "backend/strategy/altcoin_anomaly_v3_price.py",
    "backend/strategy/altcoin_anomaly_v3_quality.py",
    "backend/strategy/altcoin_anomaly_v3_shadow.py",
    "backend/strategy/altcoin_anomaly_v3_volatility.py"
])

SYSTEMD_RELEASE_FILES = frozenset(["deploy/systemd/binance-v3-research.service"])


def _source(path):
    return (ROOT / path).read_text(encoding="utf-8")


def _module_file(parts):
    if not parts:
        return None
    stem = Path(*parts)
    module_path = stem.with_suffix(".py").as_posix()
    package_path = (stem / "__init__.py").as_posix()
    if (ROOT / module_path).is_file():
        return module_path
    if (ROOT / package_path).is_file():
        return package_path
    return None


def _add(found, candidate):
    found.add(candidate)
    parent = Path(candidate).parent
    while parent != Path("."):
        initializer = (parent / "__init__.py").as_posix()
        if (ROOT / initializer).is_file():
            found.add(initializer)
        parent = parent.parent


def _local_imports(path):
    tree = ast.parse(_source(path), filename=path)
    parts = list(Path(path).with_suffix("").parts)
    package_parts = parts[:-1]
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                candidate = _module_file(alias.name.split("."))
                if candidate:
                    _add(found, candidate)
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
                _add(found, candidate)
                if candidate.endswith("/__init__.py"):
                    for alias in node.names:
                        child = _module_file(base + alias.name.split("."))
                        if child:
                            _add(found, child)
            elif node.module is None:
                for alias in node.names:
                    child = _module_file(base + alias.name.split("."))
                    if child:
                        _add(found, child)
    return found


def test_v3_runtime_import_closure_matches_release_allowlist():
    pending = list(ENTRYPOINTS)
    visited = set()
    while pending:
        current = pending.pop()
        if current in visited:
            continue
        visited.add(current)
        pending.extend(_local_imports(current) - visited)
    assert visited == ALLOWED_SOURCE_FILES, {
        "unexpected": sorted(visited - ALLOWED_SOURCE_FILES),
        "missing": sorted(ALLOWED_SOURCE_FILES - visited),
    }


def test_v3_packager_uses_exact_runtime_allowlist():
    tree = ast.parse(_source("deploy/package_binance_v3_research_release.py"))
    packaged = None
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "FILES"
            for target in node.targets
        ):
            packaged = ast.literal_eval(node.value)
    assert packaged is not None
    assert set(packaged) == ALLOWED_SOURCE_FILES | SYSTEMD_RELEASE_FILES
    assert len(packaged) == len(ALLOWED_SOURCE_FILES) + len(SYSTEMD_RELEASE_FILES)
    for relative in packaged:
        path = ROOT / relative
        assert path.is_file()
        assert not path.is_symlink()
        assert path.stat().st_size <= 512 * 1024


def test_v3_backend_root_is_an_explicit_package():
    initializer = ROOT / "backend/__init__.py"
    assert initializer.is_file()
    assert "backend/__init__.py" in ALLOWED_SOURCE_FILES
