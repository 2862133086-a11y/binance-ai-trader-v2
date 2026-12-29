"""Fail-closed static Python import closure audit for the Paper API.

Inventories Python source only; does not package, sign, install or deploy.
Runtime assets, external dependencies and data files require separate review.
"""
from __future__ import annotations
import argparse
import ast
import hashlib
import json
from pathlib import Path, PurePosixPath

ENTRYPOINT = "backend/api/server.py"
MAX_FILES = 500
MAX_TOTAL_BYTES = 64 * 1024 * 1024
_FORBIDDEN_PARTS = {".git", ".venv", "venv", "__pycache__", "data", "logs", "runtime", "backups", "node_modules"}
_FORBIDDEN_SUFFIXES = {".env", ".sqlite", ".sqlite3", ".db", ".pem", ".key", ".p12", ".pfx"}


class ImportClosureError(ValueError):
    """The source tree cannot be safely represented as a static closure."""


def _safe_source_path(root: Path, relative: str) -> Path:
    pure = PurePosixPath(relative)
    if pure.is_absolute() or not pure.parts or any(
        part in {"", ".", ".."} or part.casefold() in _FORBIDDEN_PARTS or part.casefold().startswith(".env")
        for part in pure.parts
    ):
        raise ImportClosureError(f"unsafe source path: {relative}")
    if pure.suffix.lower() in _FORBIDDEN_SUFFIXES or pure.suffix != ".py":
        raise ImportClosureError(f"non-Python or sensitive source path: {relative}")
    unresolved = root / Path(*pure.parts)
    current = root
    for part in pure.parts:
        current = current / part
        if current.is_symlink():
            raise ImportClosureError(f"symbolic links are not allowed: {relative}")
    candidate = unresolved.resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError:
        raise ImportClosureError(f"source path escapes repository: {relative}") from None
    if not candidate.is_file():
        raise ImportClosureError(f"imported Python module is missing: {relative}")
    return candidate


def _module_file(root: Path, module: str) -> str | None:
    if not module or not all(part.isidentifier() for part in module.split(".")):
        raise ImportClosureError(f"invalid backend module name: {module!r}")
    stem = Path(*module.split("."))
    for candidate in (stem.with_suffix(".py"), stem / "__init__.py"):
        if (root / candidate).is_file():
            relative = candidate.as_posix()
            _safe_source_path(root, relative)
            return relative
    return None


def _current_package(relative: str) -> list[str]:
    parts = PurePosixPath(relative).with_suffix("").parts
    return list(parts if parts[-1] == "__init__" else parts[:-1])


def _resolve_imports(root: Path, relative: str, tree: ast.AST) -> set[str]:
    found: set[str] = set()
    package = _current_package(relative)

    def add_module(module: str, required: bool = True) -> None:
        if not (module == "backend" or module.startswith("backend.")):
            return
        resolved = _module_file(root, module)
        if resolved is None:
            namespace_dir = root / Path(*module.split("."))
            if namespace_dir.is_dir():
                parent = namespace_dir.parent
                while parent != root and parent.is_relative_to(root):
                    initializer = (parent / "__init__.py").relative_to(root).as_posix()
                    if (root / initializer).is_file():
                        _safe_source_path(root, initializer)
                        found.add(initializer)
                    if parent == root / "backend":
                        break
                    parent = parent.parent
                return
            if required:
                raise ImportClosureError(f"unresolved internal import {module!r} in {relative}")
            return
        found.add(resolved)
        # Importing a child executes each regular parent package initializer.
        parent = Path(resolved).parent
        while parent.parts and parent.parts[0] == "backend":
            initializer = (parent / "__init__.py").as_posix()
            if (root / initializer).is_file():
                _safe_source_path(root, initializer)
                found.add(initializer)
            parent = parent.parent

    importlib_aliases = {"importlib"}
    builtins_aliases = {"builtins"}
    import_module_aliases = {"import_module"}
    file_loader_aliases = {"spec_from_file_location"}
    builtin_import_aliases = {"__import__"}
    exec_aliases = {"exec"}
    eval_aliases = {"eval"}
    for item in ast.walk(tree):
        if isinstance(item, ast.Import):
            for alias in item.names:
                if alias.name == "importlib":
                    importlib_aliases.add(alias.asname or "importlib")
                elif alias.name == "builtins":
                    builtins_aliases.add(alias.asname or "builtins")
        elif isinstance(item, ast.ImportFrom) and item.module in {"importlib", "importlib.util"}:
            for alias in item.names:
                if alias.name == "import_module":
                    import_module_aliases.add(alias.asname or alias.name)
                elif alias.name == "spec_from_file_location":
                    file_loader_aliases.add(alias.asname or alias.name)
        elif isinstance(item, ast.ImportFrom) and item.module == "builtins":
            for alias in item.names:
                target = alias.asname or alias.name
                if alias.name == "__import__":
                    builtin_import_aliases.add(target)
                elif alias.name == "exec":
                    exec_aliases.add(target)
                elif alias.name == "eval":
                    eval_aliases.add(target)

    # Track simple aliases such as loader = importlib.import_module.
    # Iterate to a fixed point so chained assignments are handled regardless
    # of source order. More complex rebinding remains outside the static model.
    changed = True
    while changed:
        changed = False
        for item in ast.walk(tree):
            targets = []
            value = None
            if isinstance(item, ast.Assign):
                targets, value = item.targets, item.value
            elif isinstance(item, ast.AnnAssign):
                targets, value = [item.target], item.value
            if value is None:
                continue
            is_loader = (
                isinstance(value, ast.Name) and value.id in import_module_aliases
            ) or (
                isinstance(value, ast.Attribute) and value.attr == "import_module"
                and isinstance(value.value, ast.Name) and value.value.id in importlib_aliases
            )
            is_importlib_object = (
                isinstance(value, ast.Name) and value.id in importlib_aliases
            )
            is_builtins_object = (
                isinstance(value, ast.Name) and value.id in builtins_aliases
            )
            is_builtin_import = (
                isinstance(value, ast.Name) and value.id in builtin_import_aliases
            ) or (
                isinstance(value, ast.Attribute) and value.attr == "__import__"
                and isinstance(value.value, ast.Name) and value.value.id in builtins_aliases
            )
            if is_loader:
                for target in targets:
                    if isinstance(target, ast.Name) and target.id not in import_module_aliases:
                        import_module_aliases.add(target.id)
                        changed = True
            is_file_loader = (
                isinstance(value, ast.Name) and value.id in file_loader_aliases
            ) or (
                isinstance(value, ast.Attribute) and value.attr == "spec_from_file_location"
            ) or (
                isinstance(value, ast.Call) and isinstance(value.func, ast.Name)
                and value.func.id == "getattr" and len(value.args) >= 2
                and isinstance(value.args[1], ast.Constant)
                and value.args[1].value == "spec_from_file_location"
            )
            is_exec_loader = (
                isinstance(value, ast.Name) and value.id in exec_aliases
            ) or (
                isinstance(value, ast.Attribute) and value.attr == "exec"
                and isinstance(value.value, ast.Name) and value.value.id in builtins_aliases
            )
            is_eval_loader = (
                isinstance(value, ast.Name) and value.id in eval_aliases
            ) or (
                isinstance(value, ast.Attribute) and value.attr == "eval"
                and isinstance(value.value, ast.Name) and value.value.id in builtins_aliases
            )
            for detected, aliases in (
                (is_file_loader, file_loader_aliases),
                (is_exec_loader, exec_aliases),
                (is_eval_loader, eval_aliases),
                (is_importlib_object, importlib_aliases),
                (is_builtins_object, builtins_aliases),
                (is_builtin_import, builtin_import_aliases),
            ):
                if detected:
                    for target in targets:
                        if isinstance(target, ast.Name) and target.id not in aliases:
                            aliases.add(target.id)
                            changed = True

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                add_module(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                trim = node.level - 1
                if trim >= len(package):
                    raise ImportClosureError(f"relative import escapes package in {relative}")
                base = package[:len(package) - trim]
                if node.module:
                    base.extend(node.module.split("."))
                module = ".".join(base)
            else:
                module = node.module or ""
            if module == "backend" or module.startswith("backend."):
                add_module(module)
                for alias in node.names:
                    if alias.name != "*":
                        add_module(f"{module}.{alias.name}" if module else alias.name, required=False)
        elif isinstance(node, ast.Call):
            fn = node.func
            getattr_loader = (
                isinstance(fn, ast.Name) and fn.id == "getattr"
                and len(node.args) >= 2 and isinstance(node.args[0], ast.Name)
                and isinstance(node.args[1], ast.Constant)
                and isinstance(node.args[1].value, str)
                and (
                    (node.args[0].id in importlib_aliases and node.args[1].value == "import_module")
                    or (node.args[0].id in builtins_aliases | {"__builtins__"} and node.args[1].value in {"exec", "eval", "__import__"})
                    or node.args[1].value == "spec_from_file_location"
                )
            )
            if getattr_loader:
                raise ImportClosureError(f"dynamic loader lookup cannot be statically closed in {relative}")
            is_dynamic_import = (
                isinstance(fn, ast.Name) and fn.id in builtin_import_aliases
            ) or (
                isinstance(fn, ast.Name) and fn.id in import_module_aliases
            ) or (
                isinstance(fn, ast.Attribute) and fn.attr == "import_module"
                and isinstance(fn.value, ast.Name) and fn.value.id in importlib_aliases
            ) or (
                isinstance(fn, ast.Attribute) and fn.attr == "__import__"
                and isinstance(fn.value, ast.Name) and fn.value.id in builtins_aliases
            )
            if (
                isinstance(fn, ast.Attribute) and fn.attr == "spec_from_file_location"
            ) or (
                isinstance(fn, ast.Name) and fn.id in file_loader_aliases
            ):
                raise ImportClosureError(f"file-based dynamic import cannot be statically closed in {relative}")
            if (
                isinstance(fn, ast.Name) and fn.id in (exec_aliases | eval_aliases)
            ) or (
                isinstance(fn, ast.Attribute) and fn.attr in {"exec", "eval"}
                and isinstance(fn.value, ast.Name) and fn.value.id in builtins_aliases
            ):
                raise ImportClosureError(f"dynamic code execution cannot be statically closed in {relative}")
            if is_dynamic_import:
                if not node.args or not isinstance(node.args[0], ast.Constant) or not isinstance(node.args[0].value, str):
                    raise ImportClosureError(f"dynamic import cannot be statically closed in {relative}")
                module_name = node.args[0].value
                if module_name.startswith("."):
                    raise ImportClosureError(f"relative dynamic import cannot be statically closed in {relative}")
                add_module(module_name)
    return found


def build_import_closure(repository_root: str | Path, entrypoint: str = ENTRYPOINT) -> dict:
    root = Path(repository_root).resolve()
    if not root.is_dir():
        raise ImportClosureError("repository root is not a directory")
    _safe_source_path(root, entrypoint)
    pending = [entrypoint]
    visited: set[str] = set()
    while pending:
        relative = pending.pop()
        if relative in visited:
            continue
        path = _safe_source_path(root, relative)
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=relative)
        except (OSError, UnicodeError, SyntaxError) as error:
            raise ImportClosureError(f"cannot parse internal source {relative}: {type(error).__name__}") from None
        visited.add(relative)
        pending.extend(sorted(_resolve_imports(root, relative, tree) - visited))
        if len(visited) + len(pending) > MAX_FILES:
            raise ImportClosureError("Python import closure exceeds file-count limit")

    inventory = []
    total_bytes = 0
    for relative in sorted(visited):
        payload = _safe_source_path(root, relative).read_bytes()
        total_bytes += len(payload)
        if total_bytes > MAX_TOTAL_BYTES:
            raise ImportClosureError("Python import closure exceeds byte limit")
        inventory.append({"path": relative, "size": len(payload), "sha256": hashlib.sha256(payload).hexdigest()})
    return {
        "schema": "paper-api-python-import-closure-v1",
        "entrypoint": entrypoint,
        "file_count": len(inventory),
        "total_bytes": total_bytes,
        "files": inventory,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=".")
    parser.add_argument("--entrypoint", default=ENTRYPOINT)
    parser.add_argument("--output")
    args = parser.parse_args()
    result = build_import_closure(args.root, args.entrypoint)
    rendered = json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    if args.output:
        Path(args.output).write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
