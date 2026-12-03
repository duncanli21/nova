"""Import-direction rules: core never imports plugins, plugins see only the plugin API (their
tests too: none puts core's own test folder on `sys.path` to reach core's fakes).

Not seen, by design: calls through an alias of `import_module`, dynamic imports whose argument
is not a string literal, and imports run by decorators or default arguments. This catches
mistakes; it is not a sandbox.
"""

import ast
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

CORE_SRC = Path("nova_core/src")
CORE_PACKAGE = "speakrail"
PLUGINS_DIR = "plugins"
# The loader runs plugin code as nova_plugins.<name>, so that spelling names a plugin too.
PLUGIN_NAMESPACE = "nova_plugins"
PLUGIN_API = "speakrail.plugin_api"
REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = Path(__file__).resolve().relative_to(REPO_ROOT).as_posix()
# Calls whose first string-literal argument names a module, treated like an import statement.
DYNAMIC_IMPORTERS = frozenset({"import_module", "__import__"})
# A plugin test that puts this on `sys.path` imports core's own fakes past the rules above.
CORE_DIR = "nova_core"

# Cycles that predate the rules, keyed by sorted module names. Entries may only be removed.
KNOWN_CYCLES: dict[tuple[str, ...], str] = {}


@dataclass(frozen=True)
class SourceFile:
    rel: str
    module: str
    is_package: bool
    tree: ast.Module
    error: str = ""


@dataclass(frozen=True)
class Reference:
    """One import: `module`, plus `members` (`module.name`) for a from-import."""

    line: int
    module: str
    members: tuple[str, ...] = ()
    relative: bool = False

    @property
    def targets(self) -> tuple[str, ...]:
        """The modules this import actually reaches."""
        return self.members or (self.module,)


def _is_type_checking(test: ast.expr) -> bool:
    if isinstance(test, ast.Name):
        return test.id == "TYPE_CHECKING"
    return isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"


def _children(node: ast.AST, module_level_only: bool) -> list[ast.AST]:
    if not module_level_only:
        return list(ast.iter_child_nodes(node))
    if isinstance(node, ast.If) and _is_type_checking(node.test):
        return list(node.orelse)
    skipped = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
    return [child for child in ast.iter_child_nodes(node) if not isinstance(child, skipped)]


def _walk(node: ast.AST, module_level_only: bool) -> Iterator[ast.AST]:
    """Walk a tree; when `module_level_only`, skip code that does not run at import time."""
    for child in _children(node, module_level_only):
        yield child
        yield from _walk(child, module_level_only)


def _dynamic_target(call: ast.Call) -> str | None:
    func = call.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
    if name not in DYNAMIC_IMPORTERS:
        return None
    keyword = next((k.value for k in call.keywords if k.arg == "name"), None)
    first = call.args[0] if call.args else keyword
    if isinstance(first, ast.Constant) and isinstance(first.value, str):
        # A leading dot only resolves with the non-literal `package=` argument.
        return None if first.value.startswith(".") else first.value
    return None


def _resolve_from(node: ast.ImportFrom, source: SourceFile) -> str:
    """Absolute module name of a from-import; one that climbs above the root keeps its dots."""
    if not node.level:
        return node.module or ""
    parts = source.module.split(".")
    keep = len(parts) - node.level + (1 if source.is_package else 0)
    if keep < 0:
        return "." * node.level + (node.module or "")
    return ".".join(filter(None, [*parts[:keep], node.module]))


def _join(base: str, name: str) -> str:
    return base + name if base.endswith(".") else ".".join(filter(None, [base, name]))


def _references(source: SourceFile, module_level_only: bool) -> Iterator[Reference]:
    for node in _walk(source.tree, module_level_only):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield Reference(node.lineno, alias.name)
        elif isinstance(node, ast.ImportFrom):
            base = _resolve_from(node, source)
            members = tuple(_join(base, a.name) for a in node.names)
            yield Reference(node.lineno, base, members, relative=bool(node.level))
        elif isinstance(node, ast.Call) and (target := _dynamic_target(node)):
            yield Reference(node.lineno, target)


def _load(path: Path, root: Path, repo_root: Path) -> SourceFile:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (SyntaxError, UnicodeDecodeError, ValueError) as error:
        tree = ast.Module(body=[], type_ignores=[])
        failure = type(error).__name__
    else:
        failure = ""
    parts = list(path.relative_to(root).with_suffix("").parts)
    is_package = parts[-1] == "__init__"
    if is_package:
        parts.pop()
    rel = path.relative_to(repo_root).as_posix()
    return SourceFile(rel, ".".join(parts), is_package, tree, failure)


def _sources(directory: Path, root: Path, repo_root: Path) -> Iterator[SourceFile]:
    for path in sorted(directory.rglob("*.py")) if directory.is_dir() else []:
        yield _load(path, root, repo_root)


def _plugin_names(repo_root: Path) -> set[str]:
    plugins = repo_root / PLUGINS_DIR
    return {p.name for p in plugins.iterdir() if p.is_dir()} if plugins.is_dir() else set()


def _plugin_owner(name: str) -> str | None:
    """Which plugin a dotted name belongs to ('' for the bare package), else None.

    Only `plugins.<name>` and `nova_plugins.<name>` count: a top-level `calendar` is the standard
    library even when a plugin has that name.
    """
    parts = name.split(".")
    if parts[0] in (PLUGINS_DIR, PLUGIN_NAMESPACE):
        return parts[1] if len(parts) > 1 else ""
    return None


def _core_violations(source: SourceFile) -> Iterator[str]:
    for ref in _references(source, module_level_only=False):
        for target in ref.targets:
            if _plugin_owner(target) is not None:
                yield f"{source.rel}:{ref.line}: core-imports-plugin: imports {target}"


def _in_plugin_api(name: str) -> bool:
    return name == PLUGIN_API or name.startswith(PLUGIN_API + ".")


def _plugin_violation(target: str, ref: Reference, plugin: str) -> str:
    """The `rule: detail` for one imported target of a plugin, or '' when it is allowed."""
    owner = _plugin_owner(target)
    own = f"{PLUGINS_DIR}.{plugin}"
    if owner not in (None, "", plugin):
        return f"plugin-imports-plugin: imports {target}"
    if (target == CORE_PACKAGE or target.startswith(CORE_PACKAGE + ".")) and not _in_plugin_api(
        target
    ):
        return f"plugin-imports-core-internals: imports {target}"
    if ref.relative and target != own and not target.startswith(own + "."):
        return f"plugin-imports-core-internals: imports {target} (leaves the plugin)"
    return ""


def _plugin_violations(source: SourceFile) -> Iterator[str]:
    plugin = source.module.split(".")[1]
    for ref in _references(source, module_level_only=False):
        for target in ref.targets:
            if problem := _plugin_violation(target, ref, plugin):
                yield f"{source.rel}:{ref.line}: {problem}"


def _is_sys_path(node: ast.expr) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "path"
        and isinstance(node.value, ast.Name)
        and node.value.id == "sys"
    )


def _names_core(node: ast.AST) -> bool:
    return any(
        isinstance(n, ast.Constant) and isinstance(n.value, str) and CORE_DIR in n.value
        for n in ast.walk(node)
    )


def _sys_path_violations(source: SourceFile) -> Iterator[str]:
    """A change of `sys.path` that names core: a call of one of its methods or of pytest's
    `syspath_prepend`, a store into `sys.path` or `sys.path[...]`, or a `sys.path +=`."""
    for node in ast.walk(source.tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            prepends = node.func.attr == "syspath_prepend"
            changes = (prepends or _is_sys_path(node.func.value)) and _names_core(node)
        elif isinstance(node, ast.Assign | ast.AugAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            stores = [t.value if isinstance(t, ast.Subscript) else t for t in targets]
            changes = any(_is_sys_path(t) for t in stores) and _names_core(node.value)
        else:
            continue
        if changes:
            problem = f"plugin-reaches-core-tests: puts {CORE_DIR} on sys.path"
            yield f"{source.rel}:{node.lineno}: {problem}"


def _parents(name: str) -> Iterator[str]:
    """The name itself and every package above it (importing a.b.c also runs a.b and a)."""
    parts = name.split(".")
    for end in range(len(parts), 0, -1):
        yield ".".join(parts[:end])


def _import_graph(sources: dict[str, SourceFile]) -> dict[str, dict[str, int]]:
    """Module-level import edges between core modules: {module: {imported: first line}}."""
    graph: dict[str, dict[str, int]] = {name: {} for name in sources}
    for name, source in sources.items():
        for ref in _references(source, module_level_only=True):
            for candidate in (ref.module, *ref.members):
                for target in _parents(candidate):
                    # A module only runs after its own packages started, so importing a.b.c
                    # from inside a.b adds nothing; naming `a.b` itself still counts.
                    inside = target != candidate and name.startswith(target + ".")
                    if target in sources and target != name and not inside:
                        graph[name].setdefault(target, ref.line)
    return graph


def _reachable(graph: dict[str, dict[str, int]], start: str) -> set[str]:
    seen: set[str] = set()
    pending = [start]
    while pending:
        for child in graph[pending.pop()]:
            if child not in seen:
                seen.add(child)
                pending.append(child)
    return seen


def _cycles(graph: dict[str, dict[str, int]]) -> list[tuple[str, ...]]:
    """Groups of modules that import each other, directly or not, as sorted tuples."""
    reach = {node: _reachable(graph, node) for node in graph}
    groups = {
        tuple(sorted(m for m in reach[node] if node in reach[m]))
        for node in graph
        if node in reach[node]
    }
    return sorted(groups)


def _cycle_violations(sources: dict[str, SourceFile]) -> Iterator[str]:
    graph = _import_graph(sources)
    present = _cycles(graph)
    for cycle in present:
        if cycle not in KNOWN_CYCLES:
            first = cycle[0]
            line = min(graph[first][m] for m in cycle if m in graph[first])
            yield f"{sources[first].rel}:{line}: new-cycle: {' <-> '.join(cycle)}"
    for cycle in KNOWN_CYCLES:
        if cycle not in present:
            yield (
                f"{SCRIPT_PATH}:1: stale-known-cycle: {' <-> '.join(cycle)} is gone, "
                "remove it from KNOWN_CYCLES"
            )


def _parse_failures(source: SourceFile) -> Iterator[str]:
    if source.error:
        yield f"{source.rel}:1: unparseable: {source.error}"


def find_violations(repo_root: Path) -> list[str]:
    plugin_names = _plugin_names(repo_root)
    src = repo_root / CORE_SRC
    found: list[str] = []
    for source in _sources(src, src, repo_root):
        found.extend(_parse_failures(source))
        found.extend(_core_violations(source))
    for plugin in sorted(plugin_names):
        for source in _sources(repo_root / PLUGINS_DIR / plugin, repo_root, repo_root):
            found.extend(_parse_failures(source))
            found.extend(_plugin_violations(source))
            found.extend(_sys_path_violations(source))
    core = {s.module: s for s in _sources(src / CORE_PACKAGE, src, repo_root)}
    found.extend(_cycle_violations(core))
    return found


def main() -> int:
    violations = find_violations(REPO_ROOT)
    for violation in violations:
        print(violation)
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
