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

from afinar.agent_roots import (
    claude_skills_root,
    codex_skills_root,
    cursor_skills_root,
)
from afinar.allow_root import get_cli_allow_root
from afinar.errors import WorkspaceEscapeError
from afinar.guard_roots import EXTRA_PROTECTED
from afinar.sandbox import WORKSPACE_PREFIX
from afinar.workspace_guard_policy import (
    BUCKET_RANK,
    FALLBACK_PATH_RE,
    AccessBucket,
    AccessKind,
    EscapeDetail,
    WorkspaceAccessLog,
    _within,
    access_log,
    extract_command_substitutions,
    find_has_write_exec,
    home_real,
    is_cloud_config_path,
    is_private_user_path,
    is_system_launcher_path,
    make_escape_detail,
    scan_fallback_command_paths,
    split_heredocs,
    split_shell_segments,
)

if TYPE_CHECKING:
    from afinar.ingest import Skill

_HOST_TMP = os.sep + "tmp"
_HOST_VAR_TMP = os.sep + "var" + os.sep + "tmp"

GUARDED_HARNESSES: frozenset[str] = frozenset({"cursor-agent", "codex", "claude"})
DEVICE_ALLOW: frozenset[str] = frozenset(
    {"/dev/null", "/dev/stdin", "/dev/stdout", "/dev/stderr", "/dev/tty"}
)
_SHELL_WRITE_ALL = frozenset(
    {
        "mv",
        "rm",
        "rmdir",
        "mkdir",
        "touch",
        "tee",
        "chmod",
        "chown",
        "chgrp",
        "truncate",
        "unlink",
        "shred",
    }
)
_SHELL_WRITE_LAST = frozenset({"cp", "install", "rsync", "scp", "ln"})
_SHELL_INPLACE = frozenset({"sed", "perl"})
_CMD_PREFIXES = frozenset({"sudo", "nohup", "time", "exec"})
_WRITE_REDIRECTS = frozenset({">", ">>", ">&", "&>"})
_REDIRECTS = frozenset({"<", ">", ">>", ">&", "&>"})
_FALLBACK_WRITE = re.compile(
    r">|\b(?:rm|mv|cp|tee|touch|mkdir|dd|truncate|install|ln|chmod|chown)\b"
)
_SHELL_WRAPPERS = frozenset({"sh", "bash", "zsh", "dash"})


@dataclass(frozen=True)
class PathAccess:
    tool: str
    raw: str
    resolved: str
    kind: AccessKind = "read"
    parse_path: str = "tool_arg"
    command: str | None = None


@dataclass(frozen=True)
class GuardOutcome:
    void: tuple[str, ...]
    logged: tuple[str, ...]
    warned: tuple[str, ...]
    void_details: tuple[EscapeDetail, ...] = ()


@dataclass(frozen=True)
class WorkspaceScope:
    workspace: str
    aliases: tuple[str, ...]
    protected: tuple[str, ...]
    scratch: tuple[str, ...]
    data_dir: str | None = None


def protected_roots_for(
    project_root: Path, suite_dir: Path, skills: Sequence[Skill]
) -> tuple[Path, ...]:
    roots: list[Path] = [project_root, suite_dir, *EXTRA_PROTECTED.get()]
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
    data_dir: Path | None = None,
) -> WorkspaceScope:
    protected = tuple(os.path.realpath(str(p)) for p in protected_roots)
    scratch = tuple(scratch_roots) if scratch_roots is not None else _default_scratch_roots()
    return WorkspaceScope(
        workspace=os.path.realpath(str(workspace)),
        aliases=tuple(aliases),
        protected=protected,
        scratch=scratch,
        data_dir=os.path.realpath(data_dir) if data_dir is not None else None,
    )


def resolve_tool_path(raw: str, *, base: str, scope: WorkspaceScope) -> str | None:
    text = raw.strip().strip("'\"")
    if not text or "://" in text:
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
    if scope.data_dir is not None and _within(resolved, scope.data_dir):
        return False
    if resolved in DEVICE_ALLOW or resolved.startswith("/dev/fd/"):
        return False
    if is_system_launcher_path(resolved):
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
    return True


def is_integrity_path(resolved: str, scope: WorkspaceScope) -> bool:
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
            sibling = first.startswith(WORKSPACE_PREFIX) and not _within(resolved, scope.workspace)
            return bool(sibling)
    return False


def classify_access(access: PathAccess, scope: WorkspaceScope, *, home: str) -> AccessBucket:
    resolved = access.resolved
    if not is_escape(resolved, scope):
        return "ignore"
    if access.kind == "write":
        return "void"
    if is_private_user_path(resolved, home=home):
        return "void"
    if is_cloud_config_path(resolved, home=home):
        return "warned"
    parent = os.path.realpath(os.path.dirname(scope.workspace))
    if resolved == parent:
        return "logged"
    if is_integrity_path(resolved, scope):
        return "void"
    return "logged"


def _scan_embedded_paths(
    text: str, *, cwd: str, scope: WorkspaceScope, kind: AccessKind = "read"
) -> list[tuple[str, str, AccessKind]]:
    return [
        (raw, resolved, kind)
        for match in FALLBACK_PATH_RE.finditer(text or "")
        if (raw := match.group(1)) and (resolved := resolve_tool_path(raw, base=cwd, scope=scope))
    ]


def _scan_fallback_paths(
    text: str, *, cwd: str, scope: WorkspaceScope, kind: AccessKind
) -> list[tuple[str, str, AccessKind]]:
    pairs = scan_fallback_command_paths(text, default_kind=kind)
    return [(r, res, k) for r, k in pairs if (res := resolve_tool_path(r, base=cwd, scope=scope))]


def shell_path_args(
    command: str,
    *,
    cwd: str,
    scope: WorkspaceScope,
    _depth: int = 0,
    parse_paths: list[str] | None = None,
) -> list[tuple[str, str, AccessKind]]:
    out: list[tuple[str, str, AccessKind]] = []
    cwd_local = cwd
    if _depth >= 4:
        kind: AccessKind = "write" if _FALLBACK_WRITE.search(command or "") else "read"
        res = _scan_fallback_paths(command or "", cwd=cwd_local, scope=scope, kind=kind)
        if parse_paths is not None:
            parse_paths.extend(["shell_fallback_depth"] * len(res))
        return res
    cleaned, heredocs = split_heredocs(command or "")
    for hd_kind, body in heredocs:
        if hd_kind == "shell":
            out.extend(
                shell_path_args(
                    body, cwd=cwd_local, scope=scope, _depth=_depth + 1, parse_paths=parse_paths
                )
            )
        elif hd_kind == "interpreter":
            hd_res = _scan_embedded_paths(body, cwd=cwd_local, scope=scope, kind="read")
            out.extend(hd_res)
            if parse_paths is not None:
                parse_paths.extend(["shell_heredoc_interpreter"] * len(hd_res))
    base_len = len(parse_paths) if parse_paths is not None else 0
    try:
        for segment in split_shell_segments(cleaned):
            seg_out, cwd_local = _shell_segment(
                segment, cwd=cwd_local, scope=scope, track_cd=True, _depth=_depth
            )
            out.extend(seg_out)
            if parse_paths is not None:
                parse_paths.extend(["shell_parsed"] * len(seg_out))
    except ValueError:
        out.clear()
        if parse_paths is not None:
            del parse_paths[base_len:]
        fallback_kind: AccessKind = "write" if _FALLBACK_WRITE.search(cleaned) else "read"
        fb_res = _scan_fallback_paths(cleaned, cwd=cwd_local, scope=scope, kind=fallback_kind)
        out.extend(fb_res)
        if parse_paths is not None:
            parse_paths.extend(["shell_fallback_unparseable"] * len(fb_res))
    return out


def _shell_segment(
    segment: str,
    *,
    cwd: str,
    scope: WorkspaceScope,
    track_cd: bool,
    _depth: int = 0,
) -> tuple[list[tuple[str, str, AccessKind]], str]:
    out: list[tuple[str, str, AccessKind]] = []
    if _depth < 4:
        for sub in extract_command_substitutions(segment):
            out.extend(shell_path_args(sub, cwd=cwd, scope=scope, _depth=_depth + 1))
    lexer = shlex.shlex(segment, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    tokens = list(lexer)
    if not tokens:
        return out, cwd
    prog = Path(tokens[0]).name.lower()
    idx = 1
    while prog in _CMD_PREFIXES and idx < len(tokens) and not tokens[idx].startswith("-"):
        prog = Path(tokens[idx]).name.lower()
        idx += 1
    if prog in _SHELL_WRAPPERS and idx < len(tokens):
        for j in range(idx, len(tokens)):
            if tokens[j] in {"-c", "-lc", "-ic"} and j + 1 < len(tokens):
                script = tokens[j + 1]
                out.extend(shell_path_args(script, cwd=cwd, scope=scope, _depth=_depth + 1))
                return out, cwd
    if prog == "cd" and track_cd:
        arg = tokens[1] if len(tokens) > 1 else os.environ.get("HOME", cwd)
        resolved = resolve_tool_path(arg, base=cwd, scope=scope)
        if resolved:
            out.append((arg, resolved, "read"))
            cwd = resolved
        return out, cwd
    redirect_kind: AccessKind | None = None
    positionals: list[tuple[str, str]] = []
    pos = idx
    while pos < len(tokens):
        tok = tokens[pos]
        if tok in _REDIRECTS:
            if tok == "<":
                redirect_kind = "read"
            elif tok in _WRITE_REDIRECTS:
                redirect_kind = "write"
            else:
                redirect_kind = None
            pos += 1
            continue
        if redirect_kind is not None:
            rk = redirect_kind
            redirect_kind = None
            if tok.isdigit() or (tok.startswith("&") and tok[1:].isdigit()):
                pos += 1
                continue
            resolved = resolve_tool_path(tok, base=cwd, scope=scope)
            if resolved:
                out.append((tok, resolved, rk))
            pos += 1
            continue
        if tok.startswith("-") and "=" not in tok:
            pos += 1
            continue
        if tok.startswith("-") and "=" in tok:
            _opt, val = tok.split("=", 1)
            resolved = resolve_tool_path(val, base=cwd, scope=scope)
            if resolved:
                out.append((val, resolved, "read"))
            pos += 1
            continue
        if tok.startswith("of="):
            val = tok[3:]
            resolved = resolve_tool_path(val, base=cwd, scope=scope)
            if resolved:
                out.append((val, resolved, "write"))
            pos += 1
            continue
        if tok.startswith("if="):
            val = tok[3:]
            resolved = resolve_tool_path(val, base=cwd, scope=scope)
            if resolved:
                out.append((val, resolved, "read"))
            pos += 1
            continue
        if any(ch in tok for ch in " \t\n'\"()"):
            out.extend(_scan_embedded_paths(tok, cwd=cwd, scope=scope, kind="read"))
            pos += 1
            continue
        resolved = resolve_tool_path(tok, base=cwd, scope=scope)
        if resolved:
            positionals.append((tok, resolved))
        pos += 1
    if positionals:
        inplace = prog in _SHELL_INPLACE and any(
            t == "-i" or t.startswith("-i") or t == "--in-place" for t in tokens[1:]
        )
        if prog in _SHELL_WRITE_ALL:
            for raw, res in positionals:
                out.append((raw, res, "write"))
        elif prog in _SHELL_WRITE_LAST:
            for raw, res in positionals[:-1]:
                out.append((raw, res, "read"))
            last_raw, last_res = positionals[-1]
            out.append((last_raw, last_res, "write"))
        elif inplace or (prog == "find" and find_has_write_exec(tokens)):
            for raw, res in positionals:
                out.append((raw, res, "write"))
        else:
            for raw, res in positionals:
                out.append((raw, res, "read"))
    return out, cwd


def evaluate_workspace_access(
    stdout: str,
    workspace: Path,
    *,
    protected_roots: Sequence[Path],
    aliases: Sequence[str] = (),
    scratch_roots: Sequence[str] | None = None,
    data_dir: Path | None = None,
) -> GuardOutcome:
    from afinar.workspace_guard_transcript import tool_path_accesses

    scope = scope_for(
        workspace,
        protected_roots=protected_roots,
        aliases=aliases,
        scratch_roots=scratch_roots,
        data_dir=data_dir,
    )
    home = home_real()
    bucket_by_path: dict[str, AccessBucket] = {}
    void_detail_by_path: dict[str, EscapeDetail] = {}
    order: list[str] = []
    for access in tool_path_accesses(stdout, scope):
        resolved = access.resolved
        bucket = classify_access(access, scope, home=home)
        if bucket == "ignore":
            continue
        if resolved not in bucket_by_path:
            bucket_by_path[resolved] = bucket
            order.append(resolved)
        elif BUCKET_RANK[bucket] > BUCKET_RANK[bucket_by_path[resolved]]:
            bucket_by_path[resolved] = bucket
        if bucket == "void" and resolved not in void_detail_by_path:
            void_detail_by_path[resolved] = make_escape_detail(
                resolved,
                kind=access.kind,
                parse_path=access.parse_path,
                tool=access.tool,
                command=access.command,
            )
    void = [p for p in order if bucket_by_path[p] == "void"]
    logged = [p for p in order if bucket_by_path[p] == "logged"]
    warned = [p for p in order if bucket_by_path[p] == "warned"]
    details = tuple(void_detail_by_path[p] for p in void if p in void_detail_by_path)
    return GuardOutcome(
        void=tuple(void), logged=tuple(logged), warned=tuple(warned), void_details=details
    )


def find_workspace_escapes(
    stdout: str,
    workspace: Path,
    *,
    protected_roots: Sequence[Path],
    aliases: Sequence[str] = (),
    scratch_roots: Sequence[str] | None = None,
) -> list[str]:
    return list(
        evaluate_workspace_access(
            stdout,
            workspace,
            protected_roots=protected_roots,
            aliases=aliases,
            scratch_roots=scratch_roots,
        ).void
    )


def guard_harness_run(
    harness: object,
    result: object,
    sandbox: object,
    *,
    protected_roots: Sequence[Path],
) -> WorkspaceAccessLog | None:
    """After a harness run, raise when stdout shows out-of-workspace file access."""
    from afinar.harness.base import HarnessResult

    stdout = getattr(result, "stdout", None) or ""
    if isinstance(result, HarnessResult) and result.voided_stdout:
        stdout = "\n".join([*result.voided_stdout, stdout])
    workspace = cast(Path, cast(Any, sandbox).workspace)
    aliases = getattr(sandbox, "workspace_aliases", ())
    log = raise_if_workspace_escaped(
        getattr(harness, "name", ""),
        stdout,
        workspace,
        protected_roots=protected_roots,
        aliases=aliases,
        data_dir=getattr(result, "data_dir", None),
    )
    if isinstance(result, HarnessResult):
        result.workspace_access = log
    return log


def raise_if_workspace_escaped(
    harness_name: str,
    stdout: str,
    workspace: Path,
    *,
    protected_roots: Sequence[Path],
    aliases: Sequence[str] = (),
    scratch_roots: Sequence[str] | None = None,
    data_dir: Path | None = None,
) -> WorkspaceAccessLog | None:
    if harness_name.strip().lower() not in GUARDED_HARNESSES:
        return None
    outcome = evaluate_workspace_access(
        stdout,
        workspace,
        protected_roots=protected_roots,
        aliases=aliases,
        scratch_roots=scratch_roots,
        data_dir=data_dir,
    )
    if outcome.void:
        raise WorkspaceEscapeError(
            list(outcome.void), details=[dict(d) for d in outcome.void_details]
        )
    return access_log(outcome.logged, outcome.warned, home=home_real())
