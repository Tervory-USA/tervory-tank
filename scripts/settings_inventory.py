"""Inventory setting NAMES from repository source, without loading application settings.

Run with Python, PyYAML and the Workspace's installed TypeScript dependency.
Output is JSON, one row per source location. A star denotes a runtime-selected
suffix. Dynamic connector bindings can select a name supplied by the operator.
"""

from __future__ import annotations

import ast
from functools import lru_cache
import itertools
import fnmatch
import json
import re
import subprocess
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
IDENT = r"[A-Za-z_][A-Za-z0-9_]*"
DEFAULT = "Uses the fallback at this read."
ABSENT = "Returns no configured value."
MISSING_KEY = "Lookup raises KeyError if reached."
DYNAMIC = "<runtime-selected name>"


@dataclass(frozen=True, order=True)
class Read:
    name: str
    path: str
    line: int
    service: str
    unset: str


def service(path: Path) -> str:
    parts = path.parts
    if len(parts) == 1:
        return path.stem.title()
    if parts[0] in {"agents", "integrations", "ops"} and len(parts) > 2:
        return parts[1].replace("_", " ").strip().title()
    if parts[0] == "tank" and parts[1] == "skills":
        return "Skala / " + parts[2]
    return {".github": "GitHub Actions", "tests": "Tests", "scripts": "Build and operations"}.get(
        parts[0], parts[0].title()
    )


def example_names(root: Path) -> set[str]:
    return set(re.findall(rf"^({IDENT})=", (root / ".env.example").read_text(), re.M))


@dataclass(frozen=True)
class Entry:
    product: str
    when: str
    secret: bool
    if_unset: str


def checklist(root: Path) -> dict[str, Entry]:
    entries = {}
    phase = product = None
    for line in (root / "docs/ops/FOUNDER-SETTINGS.md").read_text().splitlines():
        if line.startswith("## "):
            phase = line[3:]
            product = None
        elif line.startswith("### "):
            product = line[4:]
        else:
            match = re.fullmatch(r"\| `([A-Za-z_][A-Za-z0-9_*]*)` \| (Yes|No) \| (.+) \|", line)
            if match:
                name, secret, unset = match.groups()
                if not product or not phase or name in entries:
                    raise ValueError(f"Ambiguous checklist entry for {name}")
                entries[name] = Entry(product, phase, secret == "Yes", unset)
    return entries


def dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return dotted(node.value) + "." + node.attr
    return ""


class PythonProject:
    """Resolve local imports statically. Never import a product or execute its code."""

    def __init__(self, root, paths):
        self.sources = {p: (root / p).read_text() for p in paths}
        self.importers = defaultdict(set)
        for p, source in self.sources.items():
            for module in re.findall(r"\b(?:import|from)\s+([\w.]+)", source):
                self.importers[module.split(".")[-1]].add(p)
        self.catalog_keys = set()
        for path, source in self.sources.items():
            if path.name != "catalogue.py":
                continue
            self.catalog_keys.update(re.findall(r"""\bkey_name\s*=\s*['"]([A-Z][A-Z0-9_]+)['"]""", source))
        # A catalogue that moved to a product repo (Zenas's law-pool catalogue) still names settings
        # Tank reads at run time (tank/main.py annotate_key_set): its key names are recorded here.
        moved = root / "scripts/settings-catalogue-keys.json"
        if moved.is_file():
            for names in json.loads(moved.read_text())["catalogues"].values():
                self.catalog_keys.update(names)

    @lru_cache(maxsize=48)
    def module(self, path):
        return PythonReads(self.sources[path], path, self)

    @lru_cache(maxsize=None)
    def imported_path(self, path, module):
        relative = Path(*module.lstrip(".").split("."))
        for directory in path.parents:
            for candidate in (directory / relative.with_suffix(".py"), directory / relative / "__init__.py"):
                if candidate in self.sources:
                    return candidate
        return None

    def external_args(self, path, function, param, seen):
        # Product containers also import siblings as top-level modules.
        stem = path.stem
        for caller in self.importers[stem]:
            if caller == path or function.name not in self.sources[caller]:
                continue
            model = self.module(caller)
            for alias, (module, member) in model.imports.items():
                if module.split(".")[-1] != stem or self.imported_path(caller, module) != path:
                    continue
                if member and member != function.name:
                    continue
                target = alias if member else alias + "." + function.name
                for call in model.calls.get(target.split(".")[-1], ()):
                    if dotted(call.func) == target:
                        for arg in arguments(function, param, call):
                            yield from model.names(arg, seen)


def arguments(fn, key, call):
    params = [p.arg for p in fn.args.args]
    if key in params and len(call.args) > params.index(key):
        yield call.args[params.index(key)]
    if fn.args.vararg and key == fn.args.vararg.arg:
        yield from call.args[len(params) :]
    yield from (kw.value for kw in call.keywords if kw.arg == key)


class PythonReads:
    """Trace key expressions, never the values returned by environment lookups."""

    def __init__(self, source: str, path: Path, project=None):
        self.project = project
        self.imports = {}
        self.tree = ast.parse(source, str(path))
        self.path = path
        self.nodes = list(ast.walk(self.tree))
        self.parent = {c: n for n in self.nodes for c in ast.iter_child_nodes(n)}
        self.scopes = {}
        self.defs = defaultdict(list)
        self.calls = defaultdict(list)
        self.os = {"os"}
        self.domains = {}
        self.environ = set()
        self.getenv = set()
        self.functions = {}
        for n in self.nodes:
            if isinstance(n, ast.Import):
                self.imports.update({a.asname or a.name: (a.name, "") for a in n.names})
                self.os.update(a.asname or a.name for a in n.names if a.name == "os")
            if isinstance(n, ast.ImportFrom) and n.module:
                self.imports.update({a.asname or a.name: (n.module, a.name) for a in n.names})
            if isinstance(n, ast.ImportFrom) and n.module == "os":
                for a in n.names:
                    if a.name == "environ":
                        self.environ.add(a.asname or a.name)
                    if a.name == "getenv":
                        self.getenv.add(a.asname or a.name)
            if isinstance(n, ast.Call):
                self.calls[dotted(n.func).split(".")[-1]].append(n)
            if isinstance(n, (ast.Assign, ast.AnnAssign)) and n.value:
                for target in n.targets if isinstance(n, ast.Assign) else [n.target]:
                    self.bind(n, target, n.value)
            if (
                isinstance(n, ast.Call)
                and isinstance(n.func, ast.Attribute)
                and n.func.attr in {"append", "extend"}
                and n.args
            ):
                self.bind(n, n.func.value, n.args[0])
            if isinstance(n, (ast.For, ast.comprehension)):
                if isinstance(n.target, (ast.Tuple, ast.List)) and isinstance(n.iter, (ast.Tuple, ast.List)):
                    for row in n.iter.elts:
                        self.bind(n, n.target, row)
                else:
                    self.bind(n, n.target, n.iter)
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.functions[n.name] = n
                args = n.args
                for param, default in zip(reversed(args.args), reversed(args.defaults)):
                    self.defs[n, param.arg].append(default)
                for param, default in zip(args.kwonlyargs, args.kw_defaults):
                    if default:
                        self.defs[n, param.arg].append(default)

        for n in self.nodes:
            if (
                isinstance(n, ast.If)
                and isinstance(n.test, ast.Compare)
                and len(n.test.ops) == 1
                and isinstance(n.test.ops[0], ast.NotIn)
                and isinstance(n.body[0], (ast.Raise, ast.Return))
                and isinstance(n.test.left, ast.Name)
            ):
                self.domains[self.scope(n), n.test.left.id] = n.test.comparators[0]

    def scope(self, n: ast.AST):
        if n not in self.scopes:
            p = self.parent.get(n)
            self.scopes[n] = (
                p
                if isinstance(
                    p,
                    (
                        ast.FunctionDef,
                        ast.AsyncFunctionDef,
                        ast.ClassDef,
                        ast.ListComp,
                        ast.DictComp,
                        ast.SetComp,
                        ast.GeneratorExp,
                    ),
                )
                else (self.scope(p) if p else None)
            )
        return self.scopes[n]

    def bind(self, node, target, value):
        if isinstance(target, (ast.Tuple, ast.List)) and isinstance(value, (ast.Tuple, ast.List)):
            for t, v in zip(target.elts, value.elts):
                self.bind(node, t, v)
        elif isinstance(target, (ast.Tuple, ast.List)) and isinstance(value, ast.IfExp):
            for v in (value.body, value.orelse):
                self.bind(node, target, v)
        elif (
            isinstance(target, (ast.Tuple, ast.List))
            and len(target.elts) == 2
            and isinstance(value, ast.Call)
            and isinstance(value.func, ast.Attribute)
            and value.func.attr == "items"
        ):
            table = value.func.value
            tables = [table] if isinstance(table, ast.Dict) else list(self.bindings(node, dotted(table)))
            for item in tables:
                if isinstance(item, ast.DictComp):
                    self.bind(node, target.elts[0], item.key)
                if isinstance(item, ast.Dict):
                    for t, options in zip(target.elts, (item.keys, item.values)):
                        for option in options:
                            self.bind(node, t, option)
        elif dotted(target).startswith("self."):
            self.defs[None, dotted(target)].append(value)
        elif dotted(target):
            self.defs[self.scope(node), dotted(target)].append(value)

    def bindings(self, node, key):
        scope = self.scope(node)
        while scope:
            if (scope, key) in self.defs:
                yield from self.defs[scope, key]
                if isinstance(scope, (ast.ListComp, ast.DictComp, ast.SetComp, ast.GeneratorExp)):
                    return
            if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for call in self.calls.get(scope.name, ()):
                    yield from arguments(scope, key, call)
            scope = self.scope(scope)
        yield from self.defs.get((None, key), ())

    def structures(self, n, seen=frozenset()):
        """Follow container aliases without flattening adjacent columns of a table."""
        if n in seen:
            return
        seen = seen | {n}
        if isinstance(n, (ast.Tuple, ast.List, ast.Dict)):
            yield n
        elif dotted(n):
            options = self.bindings(n, dotted(n))
            if dotted(n).startswith("cls."):
                options = (
                    v
                    for (scope, key), vs in self.defs.items()
                    if isinstance(scope, ast.ClassDef) and key == n.attr
                    for v in vs
                )
            for v in options:
                yield from self.structures(v, seen)
        elif isinstance(n, ast.Subscript):
            for table in self.structures(n.value, seen):
                if isinstance(table, ast.Dict):
                    for value in table.values:
                        yield from self.structures(value, seen)

    def names(self, n, seen=frozenset()):
        if n is None or n in seen or len(seen) > 14:
            return set()
        seen = seen | {n}

        def values(expr):
            return self.names(expr, seen)

        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            return {n.value} if re.fullmatch(IDENT, n.value) else set()
        if isinstance(n, (ast.Name, ast.Attribute)):
            key = dotted(n)
            result = set().union(*(values(c) for c in self.bindings(n, key)))
            domain = self.domains.get((self.scope(n), key))
            if domain:
                allowed = values(domain)
                if allowed:
                    return allowed
            if key.startswith("cls."):
                result.update(
                    set().union(
                        *(
                            values(v)
                            for (scope, k), vs in self.defs.items()
                            if k == n.attr and isinstance(scope, ast.ClassDef)
                            for v in vs
                        )
                    )
                )
            if not self.project:
                return result
            alias, _, member = key.partition(".")
            if alias in self.imports:
                module, imported = self.imports[alias]
                other = self.project.imported_path(self.path, module)
                if other:
                    model = self.project.module(other)
                    for v in model.defs.get((None, member or imported), ()):
                        result.update(model.names(v, seen))
            scope = self.scope(n)
            while scope and not isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
                scope = self.scope(scope)
            if scope and not scope.name.startswith("__"):
                params = [p.arg for p in (*scope.args.args, *scope.args.kwonlyargs)]
                if key in params:
                    result.update(self.project.external_args(self.path, scope, key, seen))
            return result
        elif isinstance(n, (ast.Tuple, ast.Set, ast.List)):
            children = n.elts
        elif isinstance(n, ast.DictComp):
            children = [n.key]
        elif isinstance(n, ast.Dict):
            children = n.values
        elif isinstance(n, (ast.GeneratorExp, ast.ListComp, ast.SetComp, ast.Starred)):
            children = [n.value if isinstance(n, ast.Starred) else n.elt]
        elif isinstance(n, ast.Subscript):
            # A map indexed by a runtime feature can select any declared entry.
            children = [n.value]
            if isinstance(n.slice, ast.Constant):
                tables = list(self.structures(n.value))
                if isinstance(n.slice.value, int):
                    indexed = [
                        t.elts[n.slice.value]
                        for t in tables
                        if isinstance(t, (ast.List, ast.Tuple))
                        and -len(t.elts) <= n.slice.value < len(t.elts)
                    ]
                else:
                    indexed = [
                        v
                        for t in tables
                        if isinstance(t, ast.Dict)
                        for k, v in zip(t.keys, t.values)
                        if isinstance(k, ast.Constant) and k.value == n.slice.value
                    ]
                if indexed:
                    children = indexed
        elif isinstance(n, ast.IfExp):
            children = [n.body, n.orelse]
        elif isinstance(n, ast.BinOp) and isinstance(n.op, ast.BitOr):
            return values(n.left) | values(n.right)
        elif isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add):
            if any(isinstance(v, (ast.List, ast.Tuple)) for v in (n.left, n.right)):
                return values(n.left) | values(n.right)
            return {a + b for a, b in itertools.product(values(n.left) or {"*"}, values(n.right) or {"*"})}
        elif isinstance(n, ast.JoinedStr):
            parts = [values(v.value if isinstance(v, ast.FormattedValue) else v) or {"*"} for v in n.values]
            return {"".join(parts) for parts in itertools.product(*parts)}
        elif isinstance(n, ast.Call):
            if isinstance(n.func, ast.Attribute) and n.func.attr in {"upper", "lower"}:
                return {getattr(v, n.func.attr)() for v in values(n.func.value)}
            if dotted(n.func) == "dict.fromkeys":
                return values(n.args[0])
            if dotted(n.func) in {"list", "set", "tuple", "frozenset", "sorted"}:
                children = n.args
            else:
                fn = self.functions.get(dotted(n.func))
                children = [v.value for v in ast.walk(fn) if isinstance(v, ast.Return)] if fn else []
        else:
            return set()
        return set().union(*(values(child) for child in children))

    def is_env(self, n, seen=frozenset()):
        if n in seen:
            return False
        key = dotted(n)
        if key in self.environ or any(key == mod + ".environ" for mod in self.os):
            return True
        if isinstance(n, ast.BoolOp):
            return any(self.is_env(v, seen | {n}) for v in n.values)
        if isinstance(n, ast.IfExp):
            return any(self.is_env(v, seen | {n}) for v in (n.body, n.orelse))
        if (
            isinstance(n, ast.Attribute)
            and n.attr == "environ"
            and isinstance(n.value, ast.Call)
            and dotted(n.value.func) == "__import__"
            and n.value.args
            and isinstance(n.value.args[0], ast.Constant)
            and n.value.args[0].value == "os"
        ):
            return True
        if isinstance(n, ast.Call) and dotted(n.func) == "dict" and n.args:
            return self.is_env(n.args[0], seen | {n})
        return bool(key and any(self.is_env(v, seen | {n}) for v in self.bindings(n, key)))

    def reader(self, node, seen=frozenset()):
        if node in seen:
            return None
        key = dotted(node)
        if key in self.getenv or any(key == mod + ".getenv" for mod in self.os):
            return "get"
        if isinstance(node, ast.Attribute):
            if node.attr in {"get", "setdefault", "pop"} and self.is_env(node.value):
                return node.attr
        if isinstance(node, ast.Name):
            for value in self.bindings(node, key):
                if isinstance(value, (ast.Name, ast.Attribute)):
                    method = self.reader(value, seen | {node})
                    if method:
                        return method
        return None

    def lookups(self):
        for n in self.nodes:
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "startswith":
                # Prefix scans in environment iteration import all matching room keys.
                for parent in self.ancestors(n):
                    if (
                        isinstance(parent, ast.For)
                        and isinstance(parent.iter, ast.Call)
                        and isinstance(parent.iter.func, ast.Attribute)
                        and self.is_env(parent.iter.func.value)
                        and isinstance(parent.target, ast.Tuple)
                        and dotted(parent.target.elts[0]) == dotted(n.func.value)
                    ):
                        for prefix in self.names(n.args[0]):
                            if prefix.endswith("_"):
                                yield (
                                    n,
                                    ast.Constant(value=prefix + "*"),
                                    "Unconfigured members are absent from registration.",
                                )
                        break
            if isinstance(n, ast.Subscript) and isinstance(n.ctx, ast.Load) and self.is_env(n.value):
                yield n, n.slice, MISSING_KEY
            elif isinstance(n, ast.Compare):
                for op, other in zip(n.ops, n.comparators):
                    if isinstance(op, (ast.In, ast.NotIn)) and self.is_env(other):
                        yield n, n.left, "The setting is absent from the membership check."
            elif isinstance(n, ast.Call):
                key = n.args[0] if n.args else next((k.value for k in n.keywords if k.arg == "key"), None)
                if key is None:
                    continue
                method = self.reader(n.func)
                if not method:
                    continue
                default = len(n.args) > 1 or any(k.arg == "default" for k in n.keywords)
                unset = DEFAULT if default else ABSENT
                if method == "setdefault":
                    unset = "Initializes the process-local default."
                if method == "pop" and not default:
                    unset = MISSING_KEY
                if (
                    isinstance(self.parent.get(n), ast.BoolOp)
                    and isinstance(self.parent[n].op, ast.Or)
                    and n is not self.parent[n].values[-1]
                ):
                    unset = "Tries the next alternative."
                yield n, key, unset

    def ancestors(self, n):
        while n in self.parent:
            n = self.parent[n]
            yield n

    def reads(self):
        for n, expr, unset in self.lookups():
            names = (
                {expr.value}
                if isinstance(expr, ast.Constant) and isinstance(expr.value, str)
                else self.names(expr)
            )
            if not isinstance(expr, ast.Constant):
                names = {name for name in names if re.fullmatch(r"[A-Za-z_*][A-Za-z0-9_*]*", name)}
            if not names and self.project:
                # Catalogue records supply a setting name, never its value. Connector
                # token slots likewise accept an operator-chosen suffix validated in code.
                key_fields = {
                    v.value
                    for v in ast.walk(expr)
                    if isinstance(v, ast.Constant) and isinstance(v.value, str)
                }
                if isinstance(expr, ast.Attribute):
                    key_fields.add(expr.attr)
                if isinstance(expr, ast.Name):
                    for v in self.bindings(expr, expr.id):
                        if isinstance(v, ast.Subscript) and isinstance(v.slice, ast.Constant):
                            key_fields.add(v.slice.value)
                if "token_env" in key_fields:
                    names.update(
                        re.findall(r"""fullmatch\(r['"]([A-Z_]+_)\[""", self.project.sources[self.path])
                    )
                    names = {name + "*" for name in names}
                elif (
                    isinstance(expr, ast.Name)
                    and self.scope(n)
                    and getattr(self.scope(n), "name", None) in {"annotate_key_set", "key_is_set"}
                ):
                    names.update(self.project.catalog_keys)
            for name in names or {DYNAMIC}:
                yield Read(name, str(self.path), n.lineno, service(self.path), unset)


INTERPOLATION = re.compile(rf"\$\$|\$\{{({IDENT})(:?[-+?])?")


def compose_reads(source: str, path: Path):
    # YAML nodes retain locations and resolve aliases to their original nodes.
    # Walk once per consuming service so shared extension blocks retain ownership.
    lines = source.splitlines()

    def walk(node, owner):
        if isinstance(node, yaml.MappingNode):
            for _, v in node.value:
                yield from walk(v, owner)
        elif isinstance(node, yaml.SequenceNode):
            for v in node.value:
                yield from walk(v, owner)
        else:
            for i in range(node.start_mark.line, min(len(lines), node.end_mark.line + 1)):
                start = node.start_mark.column if i == node.start_mark.line else 0
                end = node.end_mark.column if i == node.end_mark.line else None
                for m in INTERPOLATION.finditer(lines[i][start:end]):
                    if not m[1]:
                        continue
                    op = (m[2] or "").lstrip(":")
                    unset = {
                        "?": "Compose rejects this deployment.",
                        "-": "Compose uses its declared fallback.",
                        "+": "Compose omits the alternative.",
                        "": "Compose substitutes an empty string.",
                    }[op]
                    yield Read(m[1], str(path), i + 1, owner, unset)

    for key, value in yaml.compose(source).value:
        if key.value == "services":
            for svc, body in value.value:
                yield from walk(body, svc.value)
        else:
            yield from walk(value, service(path) if path.parent != Path(".") else "Compose")


# Use the same parser as Workspace. Comments, literals, template expressions,
# destructuring and writes are distinguished by syntax rather than line regexes.
NODE_SCAN = r"""
const fs = require('node:fs');
const ts = require(process.argv[1]);
const path = require('node:path');
const paths = JSON.parse(fs.readFileSync(0, 'utf8'));
const tracked = new Set(paths.map(f => path.resolve(f)));
const result = [];
for (const file of paths) {
  const source = fs.readFileSync(file, 'utf8');
  const wrangler = file === 'workspace/wrangler.jsonc';
  if (!wrangler && !/\b(?:env|process)\b/.test(source)) continue;
  const tree = wrangler ? ts.parseJsonText(file, source)
    : ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true);
  const emit = (name, node, unset) => {
    const line = tree.getLineAndCharacterOfPosition(node.getStart(tree)).line + 1;
    if (!/^[A-Za-z_][A-Za-z0-9_*]*$/.test(name)) name = '<runtime-selected name>';
    result.push([name, file, line, unset]);
  };
  const visit = (node, fn) => { fn(node); ts.forEachChild(node, child => visit(child, fn)); };
  if (wrangler) {
    if (tree.parseDiagnostics.length) throw Error('Invalid JSONC in ' + file);
    const resources = new Set(['kv_namespaces', 'r2_buckets', 'd1_databases', 'services', 'analytics_engine_datasets',
      'dispatch_namespaces', 'vectorize', 'hyperdrive', 'mtls_certificates', 'pipelines', 'send_email', 'workflows',
      'secrets_store_secrets', 'ratelimits', 'ai', 'images', 'browser', 'assets', 'version_metadata', 'logfwdr',
      'vpc_services', 'vpc_networks', 'media', 'cloudchamber']);
    const props = n => n && ts.isObjectLiteralExpression(n) ? n.properties.filter(ts.isPropertyAssignment) : [];
    const binding = (value, key) => {
      for (const item of ts.isArrayLiteralExpression(value) ? value.elements : [value]) {
        for (const field of props(item)) if (field.name.text === key && ts.isStringLiteralLike(field.initializer))
          emit(field.initializer.text, field.initializer, 'Worker has no configured resource binding.');
      }
    };
    const config = node => {
      for (const p of props(node)) {
        const key = p.name.text, v = p.initializer;
        if (key === 'env') props(v).forEach(environment => config(environment.initializer));
        if (['vars', 'wasm_modules', 'text_blobs', 'data_blobs'].includes(key)) {
          for (const entry of props(v)) emit(entry.name.text, entry.name, 'Worker has no configured variable.');
        }
        if (resources.has(key)) binding(v, key === 'send_email' ? 'name' : 'binding');
        if (['durable_objects', 'unsafe', 'queues'].includes(key)) {
          for (const group of props(v)) {
            if (group.name.text === 'bindings') binding(group.initializer, 'name');
            if (group.name.text === 'producers') binding(group.initializer, 'binding');
          }
        }
      }
    };
    config(tree.statements[0]?.expression);
    continue;
  }
  const aliases = new Set();
  const constants = new Map();
  const loadConstants = (tree, target) => visit(tree, n => {
    if (ts.isVariableDeclaration(n) && ts.isIdentifier(n.name) && n.initializer) target.set(n.name.text, n.initializer);
  });
  loadConstants(tree, constants);
  for (const n of tree.statements) {
    if (!ts.isImportDeclaration(n) || !n.moduleSpecifier.text.startsWith('.')) continue;
    const bindings = n.importClause?.namedBindings;
    if (!bindings || !ts.isNamedImports(bindings)) continue;
    const module = path.resolve(path.dirname(file), n.moduleSpecifier.text);
    const imported = [module + '.ts', module + '.js'].find(f => tracked.has(f));
    if (!imported || !bindings.elements.some(e => /^[A-Z_]+$/.test((e.propertyName || e.name).text))) continue;
    const external = new Map();
    loadConstants(ts.createSourceFile(imported, fs.readFileSync(imported, 'utf8'), ts.ScriptTarget.Latest, true), external);
    for (const e of bindings.elements) constants.set(e.name.text, external.get((e.propertyName || e.name).text));
  }
  const strings = (n, seen = new Set()) => {
    if (!n || seen.has(n)) return [];
    const nested = new Set([...seen, n]);
    if (ts.isStringLiteralLike(n)) return [n.text];
    if (ts.isIdentifier(n)) return strings(constants.get(n.text), nested);
    if (ts.isAsExpression(n) || ts.isParenthesizedExpression(n)) return strings(n.expression, nested);
    if (ts.isArrayLiteralExpression(n)) return n.elements.flatMap(v => strings(v, nested));
    if (ts.isConditionalExpression(n)) return [...strings(n.whenTrue, nested), ...strings(n.whenFalse, nested)];
    if (ts.isBinaryExpression(n) && n.operatorToken.kind === ts.SyntaxKind.PlusToken) {
      const left = strings(n.left, nested), right = strings(n.right, nested);
      return left.flatMap(l => (right.length ? right : ['*']).map(r => l + r));
    }
    return [];
  };
  const processEnv = n => n && (ts.isPropertyAccessExpression(n) && n.expression.getText(tree) === 'process' && n.name.text === 'env'
    || ts.isElementAccessExpression(n) && n.expression.getText(tree) === 'process' && n.argumentExpression.text === 'env');
  visit(tree, n => {
    if ((ts.isVariableDeclaration(n) || ts.isParameter(n) || ts.isBindingElement(n)) && ts.isIdentifier(n.name)
        && (processEnv(n.initializer) || n.type?.getText(tree) === 'NodeJS.ProcessEnv')) aliases.add(n.name.text);
  });
  const delegates = new Set();
  visit(tree, n => {
    if (ts.isReturnStatement(n) && n.expression && (processEnv(n.expression) ||
          ts.isBinaryExpression(n.expression) && processEnv(n.expression.right))) {
      let fn = n.parent;
      while (fn && !ts.isFunctionLike(fn)) fn = fn.parent;
      if (fn?.name) delegates.add(fn.name.text);
    }
  });
  const env = n => processEnv(n) || (ts.isIdentifier(n) && aliases.has(n.text)) ||
    (ts.isCallExpression(n) && delegates.has(n.expression.text));
  visit(tree, n => {
    if (ts.isVariableDeclaration(n) && ts.isIdentifier(n.name) && n.initializer && env(n.initializer))
      aliases.add(n.name.text);
  });
  visit(tree, n => {
    // Some acceptance harnesses write or launch short Node programs. Count literal
    // member reads inside that executable source, without parsing prose as code.
    if ((ts.isStringLiteral(n) || ts.isTemplateExpression(n) || ts.isNoSubstitutionTemplateLiteral(n))
        && (ts.isCallExpression(n.parent) && ['writeFile','replace'].includes(n.parent.expression.getText(tree))
          || ts.isPropertyAssignment(n.parent) && n.parent.name.getText(tree) === 'command')) {
      const raw = n.getText(tree);
      for (const m of raw.matchAll(/\bprocess\.env\.([A-Za-z_]\w*)/g)) {
        const offset = n.getStart(tree) + m.index;
        result.push([m[1], file, tree.getLineAndCharacterOfPosition(offset).line + 1, 'Returns undefined in the generated Node program.']);
      }
    }
    if (ts.isObjectBindingPattern(n) && n.parent.initializer && env(n.parent.initializer)) {
      for (const e of n.elements) if (!e.dotDotDotToken) emit((e.propertyName || e.name).text, e, 'Binding receives undefined unless a default is declared.');
    }
    if (!(ts.isPropertyAccessExpression(n) || ts.isElementAccessExpression(n)) || !env(n.expression)) return;
    const p = n.parent;
    if (ts.isDeleteExpression(p) || ts.isBinaryExpression(p) && p.left === n && p.operatorToken.kind === ts.SyntaxKind.EqualsToken) return;
    const key = n.name || n.argumentExpression;
    let names = [];
    if (n.name || ts.isStringLiteralLike(key)) names = [key.text];
    else names = strings(key);
    if (!names.length && ts.isIdentifier(key)) {
      // Common allowlist.filter(k => process.env[k]) pattern in CLI subprocesses.
      for (let a = n.parent; a && !ts.isSourceFile(a); a = a.parent) {
        if (ts.isForOfStatement(a)) names.push(...strings(a.expression));
        if (ts.isCallExpression(a) && ts.isPropertyAccessExpression(a.expression)) {
          let recv = a.expression.expression;
          while (ts.isCallExpression(recv) && ts.isPropertyAccessExpression(recv.expression)) recv = recv.expression.expression;
          names.push(...strings(recv));
        }
      }
    }
    const fallback = ts.isBinaryExpression(p) && p.left === n && ['??','||'].includes(p.operatorToken.getText(tree));
    for (const name of names.length ? names : ['<runtime-selected name>']) emit(name, n,
      fallback ? 'Uses the fallback at this read.' : 'Returns undefined.');
  });
}
process.stdout.write(JSON.stringify(result));
"""


def inventory(root: Path = ROOT) -> list[Read]:
    paths = subprocess.check_output(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"], cwd=root
    )
    reads = set()
    node_paths = []
    python_paths = []
    for entry in paths.decode().split("\0"):
        p = Path(entry)
        file = root / p
        if not entry or file.is_symlink() or not file.is_file():
            continue
        if (
            p.suffix in {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"}
            or entry == "workspace/wrangler.jsonc"
        ):
            node_paths.append(entry)
        elif p.suffix == ".py":
            python_paths.append(p)
        elif re.fullmatch(r"(?:docker-)?compose(?:[.-].*)?\.ya?ml", p.name):
            reads.update(compose_reads(file.read_text(), p))
    project = PythonProject(root, python_paths)
    for path, source in project.sources.items():
        if "environ" in source or "getenv" in source:
            reads.update(project.module(path).reads())
    if node_paths:
        raw = subprocess.check_output(
            ["node", "-e", NODE_SCAN, str(ROOT / "workspace/node_modules/typescript")],
            input=json.dumps(node_paths),
            cwd=root,
            text=True,
        )
        reads.update(
            Read(name, path, line, service(Path(path)), unset) for name, path, line, unset in json.loads(raw)
        )
    moved = root / "scripts/settings-catalogue-keys.json"
    if moved.is_file():
        for source, names in json.loads(moved.read_text()).get("edge_manifests", {}).items():
            for name in names:
                reads.add(Read(name, source, 1, "Zin.Zan edge", "See founder settings for the owning runtime."))
    # Attribute registrations and configurable connector families to each concrete
    # name already declared by source; retain the family as evidence for new rooms.
    names = {r.name for r in reads if re.fullmatch(IDENT, r.name)}
    for r in list(reads):
        if "*" in r.name:
            reads.update(
                Read(name, r.path, r.line, r.service, r.unset) for name in fnmatch.filter(names, r.name)
            )
    return sorted(reads)


if __name__ == "__main__":
    entries = checklist(ROOT)
    rows = []
    for read in inventory():
        metadata = entries.get(read.name)
        rows.append({**asdict(read), **(asdict(metadata) if metadata else {"needs_review": True})})
    print(json.dumps(rows, indent=2))
