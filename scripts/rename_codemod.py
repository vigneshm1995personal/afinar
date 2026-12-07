#!/usr/bin/env python3
from __future__ import annotations  # noqa: I001
import argparse
import ast
import collections
import dataclasses
import fnmatch
import io
import json
import os
import re
import subprocess
import tokenize
from pathlib import Path
ALL_RULES = frozenset({"R0", "R1", "R3", "R4"})
APPLY_RULE_ORDER = ("R1", "R4", "R3")
ENV_SUFFIX_OVERRIDES: dict[str, str] = {}
ENV_EXCLUDED = frozenset({"SKILLGATE_FORCE_WEB_BUILD"})
R1_RE = re.compile(r"\bskillgate_ai\b(?!-|\.egg-info|\.dist-info)")
SETENV_KEY_RE = re.compile(r"^SKILLGATE_([A-Z0-9][A-Z0-9_]*)$")
SUFFIX_OK_RE = re.compile(r"^[A-Z0-9_]+$")
BRAND_RE = re.compile(r"(?i)skillgate")
PRAGMA = "afinar: keep-legacy"
SHIM_INIT = Path("src/skillgate_ai/__init__.py")
CODEMOD_SELF = Path("scripts/rename_codemod.py")
EXTRACT_SH = Path("scripts/extract-from-skillgate-ai.sh")
R1_SKIP = ("tests/fixtures/**", "tests/test_rename_codemod.py", "tests/test_rename_shim.py",
           "tests/test_rename_allowlist.py", "tests/test_legacy_cli.py", "tests/assert_wheel_ui.py")
R1_FIXED = (".github/workflows/gate.yml", ".github/codeql/codeql-config.yml",
            ".pre-commit-config.yaml", "MANIFEST.in", ".gitignore", "AGENTS.md")
R3_SKIP = frozenset({
    "tests/conftest.py", "tests/test_compat_env.py", "tests/test_compat_paths.py",
    "tests/test_compat_sites.py", "tests/test_compat_ratchets.py", "tests/test_rename_codemod.py",
    "tests/test_rename_shim.py", "tests/test_rename_allowlist.py", "tests/test_legacy_cli.py",
    "tests/test_mcp_cli.py", "tests/test_mcp_tools.py", "tests/test_mcp_server.py",
    "tests/test_action.py",
})
INVENTORY_SKIP_GLOBS = (
    "src/skillgate_ai/**", "scripts/rename_codemod.py", "scripts/extract-from-skillgate-ai.sh",
    "tests/test_rename_*.py", "tests/test_legacy_cli.py", "pyproject.toml", "CHANGELOG.md",
    "docs/proof/**", "docs/plans/**", "docs/specs/**", "src/afinar/compat_env.py",
    "src/afinar/compat_paths.py", "src/afinar/_legacy_cli.py", "tests/test_compat_*.py",
    "tests/fixtures/**",
)
_PENDING_REASON = dict(
    R0="move-straggler", R1="pkg-ident", R3="env-test-setenv", R4="env-direct-read"
)
@dataclasses.dataclass
class Finding:
    path: str
    line: int
    col: int
    rule: str
    reason: str = ""
    snippet: str = ""
@dataclasses.dataclass
class Report:
    changes: dict[str, int] = dataclasses.field(
        default_factory=lambda: collections.defaultdict(int)
    )
    files: dict[str, set[str]] = dataclasses.field(
        default_factory=lambda: collections.defaultdict(set)
    )
    manual: list[Finding] = dataclasses.field(default_factory=list)
    pending: list[Finding] = dataclasses.field(default_factory=list)
    kept: collections.Counter[str] = dataclasses.field(default_factory=collections.Counter)
def _glob_match(path: str, patterns: tuple[str, ...]) -> bool:
    return any(fnmatch.fnmatch(path, pat) for pat in patterns)
def _has_pragma(text: str, line_no: int) -> bool:
    lines = text.splitlines()
    return 0 < line_no <= len(lines) and PRAGMA in lines[line_no - 1]
def list_files(root: Path) -> list[Path]:
    if (root / ".git").is_dir():
        out = subprocess.run(  # noqa: S603 - fixed git argv
            ["git", "-C", str(root), "ls-files", "-z"],  # noqa: S607 - fixed git executable name
            check=True,
            capture_output=True,
        )
        return [root / p for p in out.stdout.decode("utf-8", "surrogateescape").split("\0") if p]
    skip = {".git", ".venv", "node_modules", "__pycache__", "dist", "build"}
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in skip]
        found.extend(Path(dirpath) / n for n in filenames)
    return found
def _read_utf8(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return None
def _rel(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()
def in_scope_r1(rel: str) -> bool:
    if rel in (SHIM_INIT.as_posix(), CODEMOD_SELF.as_posix(), EXTRACT_SH.as_posix()):
        return False
    if _glob_match(rel, R1_SKIP):
        return False
    if rel.startswith("src/afinar/") and rel.endswith(".py"):
        return True
    if rel.startswith("src/skillgate_ai/") and rel.endswith(".py"):
        return True
    if rel == "src/skillgate_build.py":
        return True
    if rel.startswith(("tests/", "scripts/")) and rel.endswith(".py"):
        return True
    return rel in R1_FIXED
def in_scope_r3(rel: str) -> bool:
    if rel in R3_SKIP or rel.startswith(("tests/integration/", "tests/fixtures/")):
        return False
    return rel.startswith("tests/") and rel.endswith(".py")
def in_scope_r4(rel: str) -> bool:
    if rel.endswith("/compat_env.py") or "/examples/" in rel or not rel.endswith(".py"):
        return False
    return rel.startswith("src/afinar/") or (
        rel.startswith("src/skillgate_ai/") and rel != SHIM_INIT.as_posix()
    )
def _line_starts(text: str) -> list[int]:
    starts = [0]
    for i, ch in enumerate(text):
        if ch == "\n":
            starts.append(i + 1)
    return starts
def _offset(line: int, col: int, starts: list[int]) -> int:
    i = line - 1
    return starts[i] + col if 0 <= i < len(starts) else 0
def rewrite_r1_py(text: str) -> tuple[str, int]:
    edits: list[tuple[int, int, str]] = []
    starts = _line_starts(text)
    fmid = getattr(tokenize, "FSTRING_MIDDLE", -1)
    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        if _has_pragma(text, tok.start[0]):
            continue
        o = _offset(tok.start[0], tok.start[1], starts)
        e = _offset(tok.end[0], tok.end[1], starts)
        if tok.type == tokenize.NAME and tok.string == "skillgate_ai":
            edits.append((o, e, "afinar"))
        elif tok.type in (tokenize.STRING, tokenize.COMMENT) or tok.type == fmid:
            new = R1_RE.sub("afinar", tok.string)
            if new != tok.string:
                edits.append((o, e, new))
    if not edits:
        return text, 0
    for o, e, new in sorted(edits, key=lambda x: x[0], reverse=True):
        text = text[:o] + new + text[e:]
    return text, len(edits)
def rewrite_r1_other(text: str) -> tuple[str, int]:
    if PRAGMA not in text:
        return R1_RE.subn("afinar", text)
    out: list[str] = []
    ch = 0
    for line in text.splitlines(keepends=True):
        if PRAGMA in line:
            out.append(line)
            continue
        repl, n = R1_RE.subn("afinar", line)
        ch += n
        out.append(repl)
    return "".join(out), ch
def _str_key(node: ast.expr) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None
def _value_ok(node: ast.expr) -> bool:
    if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value:
        return True
    if isinstance(node, ast.JoinedStr) or (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "str"
    ):
        return True
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        f = node.func
        return (f.attr, getattr(f.value, "id", None)) in {("fspath", "os"), ("dumps", "json")}
    return False
def rewrite_r3_py(text: str, rel: str, report: Report) -> tuple[str, int]:
    if not in_scope_r3(rel):
        return text, 0
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return text, 0
    by_key: dict[str, list[ast.Call]] = collections.defaultdict(list)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        if not (isinstance(node.func, ast.Attribute) and node.func.attr == "setenv"):
            continue
        key = _str_key(node.args[0])
        if key and SETENV_KEY_RE.match(key):
            by_key[key].append(node)
    plain = text.splitlines()
    mixed: set[str] = set()
    for key, calls in by_key.items():
        rows = {c.lineno for c in calls}
        for ln, line in enumerate(plain, 1):
            if key in line and PRAGMA not in line and ln not in rows:
                mixed.add(key)
                break
    lines = text.splitlines(keepends=True)
    changes = 0
    for key, calls in by_key.items():
        if key in ENV_EXCLUDED:
            report.kept["env-excluded"] += len(calls)
            continue
        m = SETENV_KEY_RE.match(key)
        if not m:
            continue
        part = ENV_SUFFIX_OVERRIDES.get(m.group(1), m.group(1))
        if not SUFFIX_OK_RE.match(part) or part.startswith(("AFINAR_", "SKILLGATE_")):
            report.kept["bad-suffix"] += len(calls)
            continue
        new_key = f"AFINAR_{part}"
        if key in mixed:
            report.kept["mixed-use"] += len(calls)
            continue
        for call in calls:
            if _has_pragma(text, call.lineno):
                report.kept["pragma"] += 1
                continue
            if len(call.args) < 2 or not _value_ok(call.args[1]):
                report.kept["dynamic-or-blank-value"] += 1
                continue
            row = lines[call.lineno - 1]
            for old in (f'"{key}"', f"'{key}'"):
                if old in row:
                    lines[call.lineno - 1] = row.replace(old, f'"{new_key}"', 1)
                    changes += 1
                    break
    return ("".join(lines), changes) if changes else (text, 0)
def _env_x(
    key: str | None, node: ast.AST, rel: str, report: Report, lines: list[str]
) -> str | None:
    if not key:
        return None
    m = SETENV_KEY_RE.match(key)
    if not m or key in ENV_EXCLUDED:
        return None
    part = ENV_SUFFIX_OVERRIDES.get(m.group(1), m.group(1))
    if SUFFIX_OK_RE.match(part) and not part.startswith(("AFINAR_", "SKILLGATE_")):
        return part
    ln, col, _, _ = _span(node)
    snip = lines[ln - 1].strip() if 0 < ln <= len(lines) else ""
    if rel.startswith("tests/"):
        report.kept["bad-suffix"] += 1
    else:
        report.manual.append(Finding(rel, ln, col, "R4", "bad-suffix", snip))
    return None
def _span(node: ast.AST) -> tuple[int, int, int, int]:
    eln = getattr(node, "end_lineno", None) or node.lineno
    ecol = getattr(node, "end_col_offset", None)
    return node.lineno, node.col_offset, eln, ecol if ecol is not None else node.col_offset
def _splice(lines: list[str], ln: int, col: int, eln: int, ecol: int, repl: str) -> None:
    def u8(line: str, bc: int) -> int:
        if bc <= 0:
            return 0
        data = line.encode("utf-8")
        return len(data[:bc].decode("utf-8")) if bc < len(data) else len(line)
    col_c, ecol_c = u8(lines[ln - 1], col), u8(lines[eln - 1], ecol)
    if ln == eln:
        lines[ln - 1] = lines[ln - 1][:col_c] + repl + lines[eln - 1][ecol_c:]
        return
    lines[ln - 1] = lines[ln - 1][:col_c] + repl
    for mid in range(ln, eln - 1):
        lines[mid] = ""
    if eln <= len(lines):
        lines[eln - 1] = lines[eln - 1][ecol_c:]
def _parents(tree: ast.AST) -> None:
    for node in ast.walk(tree):
        for ch in ast.iter_child_nodes(node):
            ch._parent = node
def _sub_key(node: ast.Subscript) -> str | None:
    sl = node.slice
    if isinstance(sl, ast.Index):  # type: ignore[attr-defined]
        return _str_key(sl.value)  # type: ignore[union-attr]
    return _str_key(sl)
def _os_sd(c: ast.Call) -> bool:
    f = c.func
    if not isinstance(f, ast.Attribute) or f.attr != "setdefault":
        return False
    v = f.value
    return (
        isinstance(v, ast.Attribute) and v.attr == "environ"
        and isinstance(v.value, ast.Name) and v.value.id == "os"
    )
class _EnvVisitor(ast.NodeVisitor):
    def __init__(self, rel: str, report: Report, lines: list[str], constants: dict[str, str], bare_environ: bool, bare_getenv: bool) -> None:  # noqa: E501
        self.rel, self.report, self.lines = rel, report, lines
        self.constants, self.bare_environ, self.bare_getenv = constants, bare_environ, bare_getenv
        self.repl: list[tuple[int, int, int, int, str]] = []
        self.imports: set[str] = set()
    def _manual(self, node: ast.AST, why: str) -> None:
        ln, col, _, _ = _span(node)
        snip = self.lines[ln - 1].strip() if 0 < ln <= len(self.lines) else ""
        self.report.manual.append(Finding(self.rel, ln, col, "R4", why, snip))
    def _ex(self, node: ast.AST, key: str | None) -> str | None:
        return _env_x(key, node, self.rel, self.report, self.lines)
    def _const_arg(self, c: ast.Call) -> bool:
        return bool(c.args and isinstance(c.args[0], ast.Name) and c.args[0].id in self.constants)
    def _rep(self, node: ast.AST, code: str) -> None:
        self.repl.append((*_span(node), code))
    def visit_Dict(self, node: ast.Dict) -> None:
        for key in node.keys:
            if key and self._ex(key, _str_key(key)):
                self._manual(key, "dict-literal-key")
        self.generic_visit(node)
    def visit_Expr(self, node: ast.Expr) -> None:
        v = node.value
        if isinstance(v, ast.Call) and _os_sd(v) and v.args:
            if self._const_arg(v):
                self._manual(v, "constant-indirection")
                return
            elif s := self._ex(v, _str_key(v.args[0])):
                self._rep(v, f'env_setdefault("{s}", {ast.unparse(v.args[1])})')
                self.imports.add("env_setdefault")
                return
        self.generic_visit(node)
    def visit_Compare(self, node: ast.Compare) -> None:
        if (
            len(node.ops) == 1
            and isinstance(node.ops[0], (ast.In, ast.NotIn))
            and (s := self._ex(node, _str_key(node.left)))
            and len(node.comparators) == 1
        ):
            c = node.comparators[0]
            if isinstance(c, ast.Attribute) and c.attr == "environ":
                pref = "" if isinstance(node.ops[0], ast.In) else "not "
                self._rep(node, f'{pref}env_is_set("{s}")')
                self.imports.add("env_is_set")
                return
        self.generic_visit(node)
    def visit_Subscript(self, node: ast.Subscript) -> None:
        sk = _sub_key(node)
        suf = self._ex(node, sk) if sk else None
        if suf and isinstance(node.value, ast.Attribute) and node.value.attr == "environ":
            tag = "subscript-load" if isinstance(node.ctx, ast.Load) else (
                "subscript-store" if isinstance(node.ctx, ast.Store) else "subscript-del"
            )
            self._manual(node, tag)
        elif suf and isinstance(node.ctx, ast.Store):
            self._manual(node, "dict-literal-key")
        self.generic_visit(node)
    def visit_Call(self, node: ast.Call) -> None:
        if _os_sd(node) and node.args:
            if self._const_arg(node):
                self._manual(node, "constant-indirection")
            elif self._ex(node, _str_key(node.args[0])):
                par = getattr(node, "_parent", None)
                if not (isinstance(par, ast.Expr) and par.value is node):
                    tgt = par if isinstance(par, ast.Assign) else node
                    self._manual(tgt, "setdefault-value-used")
        self._visit_get_call(node)
        self.generic_visit(node)
    def _visit_get_call(self, node: ast.Call) -> None:
        func = node.func
        attr: str | None = None
        if isinstance(func, ast.Attribute):
            attr = func.attr
            if attr in {"putenv", "unsetenv"} and node.args:
                if self._const_arg(node):
                    self._manual(node, "constant-indirection")
                    return
                if self._ex(node, _str_key(node.args[0])):
                    self._manual(node, "putenv-unsetenv")
                    return
            if attr in {"get", "pop"}:
                base = func.value
                if (
                    self.bare_environ
                    and isinstance(base, ast.Name)
                    and base.id == "environ"
                    and node.args
                    and self._ex(node, _str_key(node.args[0]))
                ):
                    self._manual(node, "bare-environ")
                    return
                if not (isinstance(base, ast.Attribute) and base.attr == "environ"):
                    return
            elif attr == "getenv" and not (
                isinstance(func.value, ast.Name) and func.value.id == "os"
            ):
                return
        elif isinstance(func, ast.Name):
            bare = (func.id == "environ" and self.bare_environ) or (
                func.id == "getenv" and self.bare_getenv
            )
            if bare and node.args and self._ex(node, _str_key(node.args[0])):
                self._manual(node, "bare-environ")
            return
        else:
            return
        if not node.args or attr not in {"get", "getenv", "pop"}:
            return
        key_node = node.args[0]
        if isinstance(key_node, ast.Name) and key_node.id in self.constants:
            self._manual(node, "constant-indirection")
            return
        suf = self._ex(node, _str_key(key_node))
        if not suf:
            return
        if attr == "pop":
            self._manual(node, "pop")
        elif attr in {"get", "getenv"}:
            self._rewrite_get(node, suf)
    def _rewrite_get(self, node: ast.Call, suf: str) -> None:
        a1 = node.args[1] if len(node.args) > 1 else None
        par, strip_call = getattr(node, "_parent", None), None
        if isinstance(par, ast.Attribute) and par.attr == "strip" and par.value is node:
            outer = getattr(par, "_parent", None)
            if isinstance(outer, ast.Call) and outer.func is par and not outer.args:
                strip_call = outer
        narg, kw = len(node.args), node.keywords
        if narg == 1 and not kw:
            self._rep(node, f'env_raw("{suf}")')
            self.imports.add("env_raw")
            return
        if narg == 2 and not kw and isinstance(a1, ast.Constant) and a1.value is None:
            self._rep(node, f'env_raw("{suf}")')
            self.imports.add("env_raw")
            return
        if narg == 2 and not kw and isinstance(a1, ast.Constant) and a1.value == "" and strip_call:
            self._rep(strip_call, f'env_str("{suf}")')
            self.imports.add("env_str")
            return
        if narg == 2 and not kw:
            d = node.args[1]
            ok = isinstance(d, (ast.Name, ast.Attribute)) or (
                isinstance(d, ast.Constant) and isinstance(d.value, str)
            )
            if ok:
                self._rep(node, f'env_get("{suf}", {ast.unparse(d)})')
                self.imports.add("env_get")
            else:
                self._manual(node, "unsupported-default")
            return
        self._manual(node, "unsupported-default")
    def finish(self) -> tuple[str, int]:
        for ln, col, eln, ecol, code in sorted(self.repl, key=lambda r: (r[0], r[1]), reverse=True):
            _splice(self.lines, ln, col, eln, ecol, code)
        text = "".join(self.lines)
        if self.imports:
            text = _merge_compat_import(text, self.imports)
        return text, len(self.repl)
def _merge_compat_import(text: str, names: set[str]) -> str:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return text
    existing: set[str] = set()
    at = 0
    for n, node in enumerate(tree.body):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            at = n + 1
            if isinstance(node, ast.ImportFrom) and node.module == "afinar.compat_env":
                existing.update(a.name for a in node.names)
    line = f"from afinar.compat_env import {', '.join(sorted(existing | names))}\n"
    lines = text.splitlines(keepends=True)
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module == "afinar.compat_env":
            lines[node.lineno - 1] = line
            return "".join(lines)
    lines.insert(at, line)
    return "".join(lines)
def rewrite_r4_py(text: str, rel: str, report: Report) -> tuple[str, int]:
    if not in_scope_r4(rel):
        return text, 0
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return text, 0
    consts: dict[str, str] = {}
    bare_env, bare_get = False, False
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module == "os":
            bare_env |= any(a.name == "environ" for a in node.names)
            bare_get |= any(a.name == "getenv" for a in node.names)
        elif (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and (k := _str_key(node.value))
            and SETENV_KEY_RE.match(k)
        ):
            consts[node.targets[0].id] = k
    _parents(tree)
    lines = text.splitlines(keepends=True)
    v = _EnvVisitor(rel, report, lines, consts, bare_env, bare_get)
    v.visit(tree)
    return v.finish()
def r0_stragglers(root: Path, rel_paths: list[str], apply: bool, report: Report) -> None:
    pre = "src/skillgate_ai/"
    git = (root / ".git").is_dir()
    for rel in sorted(rel_paths):
        if not rel.startswith(pre) or rel == SHIM_INIT.as_posix():
            continue
        dest = "src/afinar/" + rel[len(pre) :]
        if (root / dest).exists():
            report.manual.append(Finding(rel, 0, 0, "R0", "straggler-target-exists", dest))
            continue
        report.changes["R0"] += 1
        report.files["R0"].add(rel)
        if not apply:
            report.pending.append(Finding(rel, 0, 0, "R0", "move-straggler"))
            continue
        (root / dest).parent.mkdir(parents=True, exist_ok=True)
        if git:
            subprocess.run(  # noqa: S603 - fixed git argv
                ["git", "-C", str(root), "mv", rel, dest],  # noqa: S607 - fixed git executable name
                check=True,
            )
        else:
            os.replace(root / rel, root / dest)
def _process_file(root: Path, path: Path, rules: frozenset[str], apply: bool, report: Report) -> None:  # noqa: E501
    rel = _rel(root, path)
    text = _read_utf8(path)
    if text is None:
        return
    cur = text
    for rule in APPLY_RULE_ORDER:
        if rule not in rules:
            continue
        if rule == "R1" and in_scope_r1(rel):
            cur, n = (rewrite_r1_py(cur) if rel.endswith(".py") else rewrite_r1_other(cur))
        elif rule == "R4" and in_scope_r4(rel) and rel.endswith(".py"):
            cur, n = rewrite_r4_py(cur, rel, report)
        elif rule == "R3" and in_scope_r3(rel) and rel.endswith(".py"):
            cur, n = rewrite_r3_py(cur, rel, report)
        else:
            n = 0
        if n:
            report.changes[rule] += n
            report.files[rule].add(rel)
            if not apply:
                report.pending.append(Finding(rel, 1, 0, rule, _PENDING_REASON[rule]))
    if apply and cur != text:
        path.write_text(cur, encoding="utf-8")
def run(root: Path, mode: str, rules: frozenset[str] = ALL_RULES) -> Report:
    report, paths = Report(), list_files(root)
    if "R0" in rules:
        r0_stragglers(root, [_rel(root, p) for p in paths], apply=mode == "apply", report=report)
        paths = list_files(root)
    file_rules = frozenset(r for r in APPLY_RULE_ORDER if r in rules)
    for path in paths:
        _process_file(root, path, file_rules, mode == "apply", report)
    return report
def _inventory(root: Path) -> list[str]:
    return sorted(
        _rel(root, p)
        for p in list_files(root)
        if (t := _read_utf8(p))
        and not _glob_match(_rel(root, p), INVENTORY_SKIP_GLOBS)
        and BRAND_RE.search(t)
    )
def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    for flag in ("check", "apply", "lint", "inventory"):
        p.add_argument(f"--{flag}", action="store_true")
    p.add_argument("--root", type=Path, default=None)
    p.add_argument("--report", type=Path, default=None)
    p.add_argument("--rules", default=",".join(sorted(ALL_RULES)))
    a = p.parse_args(argv)
    if sum([a.check, a.apply, a.lint, a.inventory]) != 1:
        return 2
    root = a.root or Path(__file__).resolve().parents[1]
    if not root.is_dir():
        return 2
    rules = frozenset(x.strip() for x in a.rules.split(",") if x.strip())
    if a.inventory:
        print("\n".join(_inventory(root)))
        return 0
    mode = "apply" if a.apply else "lint" if a.lint else "check"
    report = run(root, mode, rules)
    print("rule    changes  files")
    for rule in ("R0", "R1", "R3", "R4"):
        print(f"{rule:<7} {report.changes.get(rule, 0):<8} {len(report.files.get(rule, set()))}")
    print(f"{'MANUAL':<7} {len(report.manual):<8} {len({f.path for f in report.manual})}")
    for cat, n in sorted(report.kept.items()):
        print(f"kept:{cat}  {n}")
    if mode in ("lint", "check"):
        for f in report.pending:
            msg = (
                'use AFINAR_<X> or add "# afinar: keep-legacy"'
                if mode == "lint" and f.rule == "R3"
                else f.reason
            )
            print(f"{f.path}:{f.line}:{f.col}: {f.rule} {msg}")
        for f in report.manual:
            print(f"{f.path}:{f.line}:{f.col}: R4 MANUAL {f.reason}: {f.snippet}")
    if a.report:
        rp = {
            r: {"changes": report.changes.get(r, 0), "files": len(report.files.get(r, set()))}
            for r in ("R0", "R1", "R3", "R4")
        }
        md, kt = [dataclasses.asdict(f) for f in report.manual], dict(report.kept)
        pl = {"version": 1, "root": str(root), "mode": mode, "rules": rp, "manual": md, "kept": kt}
        a.report.write_text(json.dumps(pl, indent=2) + "\n", encoding="utf-8")
    dirty = report.pending or report.manual
    if (mode == "check" and (dirty or any(report.changes.get(r) for r in rules))) or (mode == "lint" and dirty):  # noqa: E501
        return 1
    return 1 if mode == "apply" and report.manual else 0
if __name__ == "__main__":
    raise SystemExit(main())
