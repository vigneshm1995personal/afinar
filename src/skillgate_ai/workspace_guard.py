"""Post-run workspace escape detection from harness stdout (JSONL).

Known limitations:
- Code inside ``python -c "…"`` strings is not inspected.
- Unexpanded env vars other than ``HOME`` are skipped.
- Claude ``Bash`` cwd is not carried over between calls.
"""

from __future__ import annotations

import os
import posixpath
import re
import shlex
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from skillgate_ai.agent_roots import (
    claude_skills_root,
    codex_skills_root,
    cursor_skills_root,
)
from skillgate_ai.allow_root import get_cli_allow_root
from skillgate_ai.errors import WorkspaceEscapeError
from skillgate_ai.sandbox import WORKSPACE_PREFIX

if TYPE_CHECKING:
    from skillgate_ai.ingest import Skill

_HOST_TMP = os.sep + "tmp"
_HOST_VAR_TMP = os.sep + "var" + os.sep + "tmp"

GUARDED_HARNESSES: frozenset[str] = frozenset({"cursor-agent", "codex", "claude"})
DEVICE_ALLOW: frozenset[str] = frozenset(
    {"/dev/null", "/dev/stdin", "/dev/stdout", "/dev/stderr", "/dev/tty"}
)

_PATH_ARG_KEYS = frozenset(
    {
        "path",
        "file",
        "files",
        "filePath",
        "file_path",
        "absolutePath",
        "relativePath",
        "paths",
        "directory",
    }
)
_SKIP_RESULT_KEYS = frozenset(
    {
        "content",
        "contents",
        "text",
        "output",
        "stdout",
        "stderr",
        "interleavedOutput",
        "snippet",
        "line",
        "lineContent",
        "preview",
    }
)
_FILE_KEYS = (
    "path",
    "file_path",
    "filePath",
    "target_file",
    "targetFile",
    "notebook_path",
)
_GLOB_BASE_KEYS = ("targetDirectory", "target_directory", "path", "cwd", "directory")
_GLOB_PATTERN_KEYS = ("globPattern", "pattern", "glob_pattern")
_GLOB_LIST_KEYS = ("paths", "target_directories")
_SHELL_TOOLS = frozenset({"shell", "bash", "run", "terminal"})
_REDIRECTS = frozenset({"<", ">", ">>", ">&", "&>"})
_SHELL_WRAPPERS = frozenset({"sh", "bash", "zsh", "dash"})
_CMD_SPLITTERS = re.compile(r"&&|\|\||;|\||&|\(|\)")
_FALLBACK_PATH = re.compile(r"(?:^|[\s=:'\"(])((?:~|/)[^\s'\";|&<>()]+)")
_REGEX_METACHARS = frozenset("^$*+?[]()|{")
_PATTERN_PROGS = frozenset({"grep", "rg", "egrep", "fgrep", "sed", "awk"})
_PATTERN_FLAGS = frozenset({"-e", "--regexp", "--expression"})
_PATH_FLAGS = frozenset({"-f", "--file"})


def _has_unescaped_metachar(text: str) -> bool:
    i = 0
    while i < len(text):
        if text[i] == "\\" and i + 1 < len(text):
            i += 2
            continue
        if text[i] in _REGEX_METACHARS:
            return True
        i += 1
    return False


def is_plausible_path(raw: str) -> bool:
    """False for regex/sed patterns and other non-paths.

    Bare "/" is False here. Filesystem root is still an escape when it is an
    explicit path operand (resolve_tool_path(..., explicit=True)): a Grep/Read/
    Glob/ls path argument, cd's argument, a redirect target, or a non-pattern
    shell token that is exactly "/".
    """
    text = raw.strip().strip("'\"")
    if not text or text == "/":
        return False
    if len(text) == 1 and text != "~":
        return False
    if text.startswith("/^") or text.startswith("~/^") or text.endswith("$/"):
        return False
    if re.fullmatch(r"s/.+/.*/?[gimsux]*", text):
        return False
    if _has_unescaped_metachar(text) and (text.startswith("/") or text.startswith("~/")):
        body = text[2:] if text.startswith("~/") else text[1:]
        if "/" not in body:
            return False
    return True


@dataclass(frozen=True)
class PathAccess:
    tool: str
    raw: str
    resolved: str


@dataclass(frozen=True)
class WorkspaceScope:
    workspace: str
    aliases: tuple[str, ...]
    protected: tuple[str, ...]
    scratch: tuple[str, ...]
    harness_cache: tuple[str, ...] = ()


def protected_roots_for(
    project_root: Path, suite_dir: Path, skills: Sequence[Skill]
) -> tuple[Path, ...]:
    roots: list[Path] = [project_root, suite_dir]
    for skill in skills:
        roots.append(skill.path)
        parent = skill.path.parent
        if parent.name == "skills":
            roots.append(parent)
    roots.extend(
        [
            cursor_skills_root(),
            codex_skills_root(),
            claude_skills_root(),
        ]
    )
    allow = get_cli_allow_root()
    if allow:
        roots.append(Path(allow))
    out: list[Path] = []
    seen: set[str] = set()
    for item in roots:
        try:
            real = os.path.realpath(item)
        except OSError:
            real = str(item)
        if real not in seen:
            seen.add(real)
            out.append(Path(real))
    return tuple(out)


def _default_scratch_roots() -> tuple[str, ...]:
    scratch: list[str] = []
    seen: set[str] = set()

    for candidate in (tempfile.gettempdir(), _HOST_TMP, _HOST_VAR_TMP):
        try:
            real = os.path.realpath(candidate)
        except OSError:
            continue
        if not os.path.isdir(real):
            continue
        if real not in seen:
            seen.add(real)
            scratch.append(real)
    return tuple(scratch)


def scope_for(
    workspace: Path,
    *,
    protected_roots: Sequence[Path],
    aliases: Sequence[str] = (),
    scratch_roots: Sequence[str] | None = None,
) -> WorkspaceScope:
    protected = tuple(os.path.realpath(str(p)) for p in protected_roots)
    scratch = tuple(scratch_roots) if scratch_roots is not None else _default_scratch_roots()
    return WorkspaceScope(
        workspace=os.path.realpath(str(workspace)),
        aliases=tuple(aliases),
        protected=protected,
        scratch=scratch,
        harness_cache=harness_cache_roots(),
    )


def _within(path: str, root: str) -> bool:
    try:
        path_c = os.path.normcase(os.path.realpath(path))
        root_c = os.path.normcase(os.path.realpath(root))
        if path_c == root_c:
            return True
        return os.path.commonpath([path_c, root_c]) == root_c
    except (ValueError, OSError):
        return False


def harness_cache_roots() -> tuple[str, ...]:
    if os.environ.get("SKILLGATE_GUARD_NO_HARNESS_CACHE") == "1":
        return ()
    home = os.path.expanduser("~")
    if not home or home == "~":
        return ()
    home_real = os.path.realpath(home)
    root_real = os.path.realpath("/")
    candidates = [
        os.path.join(home, ".claude", "plugins", "cache"),
        os.path.join(home, ".claude", "plugins", "marketplaces"),
        os.path.join(home, ".cursor", "plugins"),
        os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.join(home, ".cache"), "cursor"),
    ]
    library = os.path.join(home, "Library", "Caches")
    if os.path.isdir(library):
        for name in os.listdir(library):
            if name.startswith("cursor"):
                candidates.append(os.path.join(library, name))
    out: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        parent = os.path.dirname(candidate)
        try:
            real = os.path.realpath(candidate)
            parent_real = os.path.realpath(parent)
        except OSError:
            continue
        if not _within(real, parent_real):
            continue
        if real in {home_real, root_real}:
            continue
        if real not in seen:
            seen.add(real)
            out.append(real)
    return tuple(out)


def resolve_tool_path(
    raw: str, *, base: str, scope: WorkspaceScope, explicit: bool = False
) -> str | None:
    text = raw.strip().strip("'\"")
    if not text or "://" in text:
        return None
    if not explicit and not is_plausible_path(text):
        return None
    path = os.path.expanduser(text)
    home = os.environ.get("HOME", "")
    if home:
        path = path.replace("${HOME}", home).replace("$HOME", home)
    if "$" in path or "`" in path:
        return None
    for alias in scope.aliases:
        if path == alias or path.startswith(alias + "/"):
            normalized = posixpath.normpath(path)
            if normalized == alias or normalized.startswith(alias + "/"):
                tail = normalized[len(alias) :]
                if tail.startswith("/"):
                    tail = tail[1:]
                path = scope.workspace if not tail else os.path.join(scope.workspace, tail)
            else:
                path = normalized
            break
    if not os.path.isabs(path):
        path = os.path.join(base, path)
    try:
        return os.path.realpath(path, strict=False)
    except OSError:
        return None


def glob_literal_prefix(pattern: str) -> str:
    parts = pattern.replace("\\", "/").split("/")
    literal: list[str] = []
    for part in parts:
        if any(ch in part for ch in "*?[{"):
            break
        literal.append(part)
    if not literal:
        return ""
    joined = "/".join(literal)
    if pattern.startswith("/") and not joined.startswith("/"):
        joined = "/" + joined
    return joined


def is_escape(resolved: str, scope: WorkspaceScope) -> bool:
    if _within(resolved, scope.workspace):
        return False
    if resolved in DEVICE_ALLOW or resolved.startswith("/dev/fd/"):
        return False
    for prot in scope.protected:
        if _within(resolved, prot):
            return True
    for scratch in scope.scratch:
        if _within(resolved, scratch):
            try:
                rel = os.path.relpath(resolved, scratch)
            except ValueError:
                break
            if rel in {"", "."}:
                return False
            first = rel.split(os.sep)[0]
            if first.startswith(WORKSPACE_PREFIX):
                break
            return False
    # Path-only allowlist. PathAccess has no read/write mode, so a write
    # under these cache roots is ignored too. Roots are harness plugin and
    # tool caches, not credentials or chat history. Opt out with
    # SKILLGATE_GUARD_NO_HARNESS_CACHE=1.
    for root in scope.harness_cache:  # noqa: SIM110
        if root and _within(resolved, root):
            return False
    return True


def _shell_positional_explicit(*, pattern_prog: bool, tok: str) -> bool:
    return not pattern_prog and tok == "/"


def shell_path_args(command: str, *, cwd: str, scope: WorkspaceScope) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    cwd_local = cwd
    try:
        for segment in _CMD_SPLITTERS.split(command or ""):
            segment = segment.strip()
            if not segment:
                continue
            seg_out, cwd_local = _shell_segment(segment, cwd=cwd_local, scope=scope, track_cd=True)
            out.extend(seg_out)
    except ValueError:
        out.clear()
        for match in _FALLBACK_PATH.finditer(command or ""):
            raw = match.group(1)
            resolved = resolve_tool_path(raw, base=cwd_local, scope=scope)
            if resolved:
                out.append((raw, resolved))
    return out


def _shell_segment(
    segment: str,
    *,
    cwd: str,
    scope: WorkspaceScope,
    track_cd: bool,
) -> tuple[list[tuple[str, str]], str]:
    out: list[tuple[str, str]] = []
    lexer = shlex.shlex(segment, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    tokens = list(lexer)
    if not tokens:
        return out, cwd
    prog = Path(tokens[0]).name.lower()
    idx = 1
    if prog in _SHELL_WRAPPERS and idx < len(tokens):
        for j in range(idx, len(tokens)):
            if tokens[j] in {"-c", "-lc", "-ic"} and j + 1 < len(tokens):
                script = tokens[j + 1]
                nested, _ = _shell_segment(script, cwd=cwd, scope=scope, track_cd=False)
                out.extend(nested)
                return out, cwd
    if prog == "cd" and track_cd:
        arg = tokens[1] if len(tokens) > 1 else os.environ.get("HOME", cwd)
        resolved = resolve_tool_path(arg, base=cwd, scope=scope, explicit=True)
        if resolved:
            out.append((arg, resolved))
            cwd = resolved
        return out, cwd
    pattern_prog = prog in _PATTERN_PROGS
    pattern_seen = False
    redirect = False
    end_options = False
    while idx < len(tokens):
        tok = tokens[idx]
        if tok == "--":
            idx += 1
            if pattern_prog and not pattern_seen and idx < len(tokens):
                pattern_seen = True
                idx += 1
            end_options = True
            continue
        if end_options:
            if tok in _REDIRECTS:
                redirect = True
                idx += 1
                continue
            if redirect:
                redirect = False
                if tok.isdigit() or (tok.startswith("&") and tok[1:].isdigit()):
                    idx += 1
                    continue
                resolved = resolve_tool_path(tok, base=cwd, scope=scope, explicit=True)
                if resolved:
                    out.append((tok, resolved))
                idx += 1
                continue
            explicit = _shell_positional_explicit(pattern_prog=pattern_prog, tok=tok)
            resolved = resolve_tool_path(tok, base=cwd, scope=scope, explicit=explicit)
            if resolved:
                out.append((tok, resolved))
            idx += 1
            continue
        if tok in _REDIRECTS:
            redirect = True
            idx += 1
            continue
        if redirect:
            redirect = False
            if tok.isdigit() or (tok.startswith("&") and tok[1:].isdigit()):
                idx += 1
                continue
            resolved = resolve_tool_path(tok, base=cwd, scope=scope, explicit=True)
            if resolved:
                out.append((tok, resolved))
            idx += 1
            continue
        if tok.startswith("-") and "=" not in tok:
            if tok in _PATH_FLAGS and idx + 1 < len(tokens):
                idx += 1
                val = tokens[idx]
                resolved = resolve_tool_path(val, base=cwd, scope=scope, explicit=True)
                if resolved:
                    out.append((val, resolved))
                idx += 1
                pattern_seen = True
                continue
            if tok in _PATTERN_FLAGS and idx + 1 < len(tokens):
                idx += 2
                pattern_seen = True
                continue
            idx += 1
            continue
        if tok.startswith("-") and "=" in tok:
            opt, val = tok.split("=", 1)
            if opt in _PATTERN_FLAGS:
                pattern_seen = True
                idx += 1
                continue
            if opt in _PATH_FLAGS:
                resolved = resolve_tool_path(val, base=cwd, scope=scope, explicit=True)
                if resolved:
                    out.append((val, resolved))
                pattern_seen = True
                idx += 1
                continue
            resolved = resolve_tool_path(val, base=cwd, scope=scope, explicit=False)
            if resolved:
                out.append((val, resolved))
            idx += 1
            continue
        if pattern_prog and not pattern_seen:
            pattern_seen = True
            idx += 1
            continue
        explicit = _shell_positional_explicit(pattern_prog=pattern_prog, tok=tok)
        resolved = resolve_tool_path(tok, base=cwd, scope=scope, explicit=explicit)
        if resolved:
            out.append((tok, resolved))
        idx += 1
    return out, cwd


def find_workspace_escapes(
    stdout: str,
    workspace: Path,
    *,
    protected_roots: Sequence[Path],
    aliases: Sequence[str] = (),
    scratch_roots: Sequence[str] | None = None,
) -> list[str]:
    from skillgate_ai.workspace_guard_transcript import tool_path_accesses

    scope = scope_for(
        workspace,
        protected_roots=protected_roots,
        aliases=aliases,
        scratch_roots=scratch_roots,
    )
    seen: set[str] = set()
    escapes: list[str] = []
    for access in tool_path_accesses(stdout, scope):
        if is_escape(access.resolved, scope) and access.resolved not in seen:
            seen.add(access.resolved)
            escapes.append(access.resolved)
    return escapes


def guard_harness_run(
    harness: object,
    result: object,
    sandbox: object,
    *,
    protected_roots: Sequence[Path],
) -> None:
    """After a harness run, raise when stdout shows out-of-workspace file access."""
    stdout = getattr(result, "stdout", None) or ""
    workspace = cast(Path, cast(Any, sandbox).workspace)
    aliases = getattr(sandbox, "workspace_aliases", ())
    raise_if_workspace_escaped(
        getattr(harness, "name", ""),
        stdout,
        workspace,
        protected_roots=protected_roots,
        aliases=aliases,
    )


def raise_if_workspace_escaped(
    harness_name: str,
    stdout: str,
    workspace: Path,
    *,
    protected_roots: Sequence[Path],
    aliases: Sequence[str] = (),
    scratch_roots: Sequence[str] | None = None,
) -> None:
    if harness_name.strip().lower() not in GUARDED_HARNESSES:
        return
    paths = find_workspace_escapes(
        stdout,
        workspace,
        protected_roots=protected_roots,
        aliases=aliases,
        scratch_roots=scratch_roots,
    )
    if paths:
        raise WorkspaceEscapeError(paths)
