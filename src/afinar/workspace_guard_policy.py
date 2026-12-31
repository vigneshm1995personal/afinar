"""Which out-of-workspace accesses void a run, warn, or are only logged."""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path
from typing import Literal, TypedDict

from afinar.compat_paths import LEGACY_PROJECT_DIRNAME, NEW_PROJECT_DIRNAME
from afinar.redact import redact_harness_text

AccessKind = Literal["read", "write"]
AccessBucket = Literal["ignore", "logged", "warned", "void"]
BUCKET_RANK: dict[str, int] = {"ignore": 0, "logged": 1, "warned": 2, "void": 3}
ACCESS_PATHS_SHOWN = 50

PRIVATE_HOME_ROOTS: tuple[str, ...] = (
    ".ssh",
    ".gnupg",
    ".password-store",
    ".netrc",
    ".git-credentials",
    ".npmrc",
    ".pypirc",
    ".docker",
    ".kube",
    ".config/gcloud",
    ".config/gh",
    ".config/op",
    ".local/share/keyrings",
    ".terraform.d/credentials.tfrc.json",
    ".mozilla",
    ".config/google-chrome",
    ".config/chromium",
    ".config/BraveSoftware",
    "Library/Keychains",
    "Library/Cookies",
    "Library/Safari",
    "Library/Application Support/Google/Chrome",
    "Library/Application Support/Firefox",
    "Library/Application Support/BraveSoftware",
    "Library/Application Support/Microsoft Edge",
)
PRIVATE_ABS_ROOTS: tuple[str, ...] = ("/Library/Keychains",)
ENV_TEMPLATE_NAMES: frozenset[str] = frozenset(
    {".env.example", ".env.sample", ".env.template", ".env.dist"}
)
CLOUD_CONFIG_DIRS: tuple[str, ...] = (".aws", ".azure")
SYSTEM_BIN_DIRS: frozenset[str] = frozenset(
    {"/bin", "/usr/bin", "/sbin", "/usr/sbin", "/usr/local/bin", "/usr/libexec"}
)
_SYSTEM_SHELL_NAMES: frozenset[str] = frozenset({"sh", "bash", "zsh", "dash"})
_SYSTEM_LAUNCHER_NAMES: frozenset[str] = _SYSTEM_SHELL_NAMES | frozenset({"env"})


class WorkspaceAccessLog(TypedDict):
    logged: list[str]
    warned: list[str]
    logged_count: int
    warned_count: int


class EscapeDetail(TypedDict, total=False):
    path: str
    kind: AccessKind
    parse_path: str
    tool: str
    command: str


_ESCAPE_COMMAND_MAX_CHARS = 1200


def make_escape_detail(
    path: str,
    *,
    kind: AccessKind,
    parse_path: str,
    tool: str,
    command: str | None = None,
) -> EscapeDetail:
    detail: EscapeDetail = {
        "path": path,
        "kind": kind,
        "parse_path": parse_path,
        "tool": tool,
    }
    if command:
        redacted = redact_harness_text(command)
        if len(redacted) > _ESCAPE_COMMAND_MAX_CHARS:
            redacted = redacted[:_ESCAPE_COMMAND_MAX_CHARS] + "…"
        detail["command"] = redacted
    return detail


def _within(path: str, root: str) -> bool:
    try:
        path_c = os.path.normcase(os.path.realpath(path))
        root_c = os.path.normcase(os.path.realpath(root))
        if path_c == root_c:
            return True
        return os.path.commonpath([path_c, root_c]) == root_c
    except (ValueError, OSError):
        return False


def home_real() -> str:
    return os.path.realpath(os.environ.get("HOME") or str(Path.home()))


def private_user_roots(home: str) -> tuple[str, ...]:
    home_realpath = os.path.realpath(home)
    roots: list[str] = []
    for rel in PRIVATE_HOME_ROOTS:
        roots.append(os.path.join(home_realpath, *rel.replace("/", os.sep).split("/")))
    for dirname in (NEW_PROJECT_DIRNAME, LEGACY_PROJECT_DIRNAME):
        roots.append(os.path.join(home_realpath, dirname, "keys"))
    roots.extend(os.path.realpath(p) for p in PRIVATE_ABS_ROOTS)
    return tuple(roots)


def _is_env_secret_file(resolved: str) -> bool:
    base = os.path.basename(resolved)
    if base == ".env" or base.startswith(".env."):
        return base not in ENV_TEMPLATE_NAMES
    return False


def is_private_user_path(resolved: str, *, home: str) -> bool:
    path = os.path.realpath(resolved)
    if _is_env_secret_file(path):
        return True
    return any(_within(path, root) for root in private_user_roots(home))


def is_cloud_config_path(resolved: str, *, home: str) -> bool:
    path = os.path.realpath(resolved)
    home_realpath = os.path.realpath(home)
    return any(_within(path, os.path.join(home_realpath, dirname)) for dirname in CLOUD_CONFIG_DIRS)


def display_path(resolved: str, *, home: str) -> str:
    path = os.path.realpath(resolved)
    home_realpath = os.path.realpath(home)
    if not _within(path, home_realpath):
        return path
    if path == home_realpath:
        return "~"
    rel = os.path.relpath(path, home_realpath)
    return "~/" + rel.replace(os.sep, "/")


def access_log(
    logged: Sequence[str],
    warned: Sequence[str],
    *,
    home: str,
) -> WorkspaceAccessLog | None:
    if not logged and not warned:
        return None
    logged_list = [display_path(p, home=home) for p in logged[:ACCESS_PATHS_SHOWN]]
    warned_list = [display_path(p, home=home) for p in warned[:ACCESS_PATHS_SHOWN]]
    return WorkspaceAccessLog(
        logged=logged_list,
        warned=warned_list,
        logged_count=len(logged),
        warned_count=len(warned),
    )


@lru_cache(maxsize=1)
def _system_env_realpaths() -> frozenset[str]:
    out: set[str] = set()
    for candidate in ("/usr/bin/env", "/bin/env"):
        try:
            if os.path.lexists(candidate):
                out.add(os.path.realpath(candidate))
        except OSError:
            continue
    which = shutil.which("env")
    if which:
        try:
            real = os.path.realpath(which)
            parent = os.path.realpath(str(Path(real).parent))
            if parent in SYSTEM_BIN_DIRS:
                out.add(real)
        except OSError:
            pass
    return frozenset(out)


def is_system_launcher_path(resolved: str) -> bool:
    """True for system shell/env binaries invoked as launchers, not paths merely named env."""
    if not resolved.startswith("/"):
        return False
    name = Path(resolved).name.lower()
    if name not in _SYSTEM_LAUNCHER_NAMES:
        return False
    if name == "env":
        return resolved in _system_env_realpaths()
    try:
        parent = os.path.realpath(str(Path(resolved).parent))
    except OSError:
        return False
    return parent in SYSTEM_BIN_DIRS


def split_shell_segments(command: str) -> list[str]:
    """Split a shell command on unquoted separators without breaking quotes or >&/&>."""
    segments: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    escaped = False
    i, n = 0, len(command)
    while i < n:
        ch = command[i]
        if escaped:
            buf.append(ch)
            escaped = False
        elif ch == "\\" and quote != "'":
            buf.append(ch)
            escaped = True
        elif quote is not None:
            buf.append(ch)
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            buf.append(ch)
            quote = ch
        elif ch in (";", "\n", "(", ")"):
            segments.append("".join(buf))
            buf.clear()
        elif ch in ("&", "|"):
            prev = command[i - 1] if i > 0 else ""
            nxt = command[i + 1] if i + 1 < n else ""
            if ch == "&" and (prev == ">" or nxt == ">"):
                buf.append(ch)
            else:
                segments.append("".join(buf))
                buf.clear()
                if nxt == ch:
                    i += 1
        else:
            buf.append(ch)
        i += 1
    if buf:
        segments.append("".join(buf))
    return [seg.strip() for seg in segments if seg.strip()]


def extract_command_substitutions(command: str) -> list[str]:
    """Extract inner commands from unquoted or double-quoted `$(...)` and backticks."""
    subs: list[str] = []
    in_single = False
    in_double = False
    escaped = False
    i, n = 0, len(command)
    while i < n:
        ch = command[i]
        if escaped:
            escaped = False
            i += 1
            continue
        if ch == "\\" and not in_single:
            escaped = True
            i += 1
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
            i += 1
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            i += 1
            continue
        if not in_single and ch == "$" and i + 1 < n and command[i + 1] == "(":
            start = i + 2
            depth = 1
            j = start
            sub_sq = sub_dq = sub_esc = False
            while j < n and depth > 0:
                c = command[j]
                if sub_esc:
                    sub_esc = False
                elif c == "\\" and not sub_sq:
                    sub_esc = True
                elif c == "'" and not sub_dq:
                    sub_sq = not sub_sq
                elif c == '"' and not sub_sq:
                    sub_dq = not sub_dq
                elif not sub_sq and not sub_dq:
                    if c == "(":
                        depth += 1
                    elif c == ")":
                        depth -= 1
                j += 1
            if depth == 0:
                inner = command[start : j - 1].strip()
                if inner:
                    subs.append(inner)
                i = j
                continue
        if not in_single and ch == "`":
            start = i + 1
            j = start
            sub_esc = False
            while j < n:
                c = command[j]
                if sub_esc:
                    sub_esc = False
                elif c == "\\":
                    sub_esc = True
                elif c == "`":
                    break
                j += 1
            if j < n and command[j] == "`":
                inner = command[start:j].strip()
                if inner:
                    subs.append(inner)
                i = j + 1
                continue
        i += 1
    return subs


_HEREDOC_START = re.compile(r"<<-?\s*['\"]?([A-Za-z_][A-Za-z0-9_]*)['\"]?")
_HEREDOC_SHELLS = frozenset({"sh", "bash", "zsh", "dash"})
_HEREDOC_INTERPRETERS = frozenset(
    {"python", "python3", "python2", "node", "nodejs", "ruby", "perl", "php"}
)


def _heredoc_prog(header: str) -> str:
    """First executable basename on the heredoc header line (skipping env/prefixes)."""
    tokens = header.strip().split()
    for tok in tokens:
        if "=" in tok and not tok.startswith("-"):
            continue
        name = Path(tok.strip("'\"")).name.lower()
        if name in {"env", "sudo", "nohup", "time", "exec"}:
            continue
        return name
    return ""


def heredoc_kind(header: str) -> Literal["shell", "interpreter", "data"]:
    prog = _heredoc_prog(header)
    if prog in _HEREDOC_SHELLS:
        return "shell"
    if prog in _HEREDOC_INTERPRETERS:
        return "interpreter"
    return "data"


def _unquoted_heredoc_delim(line: str) -> str | None:
    """Return heredoc delimiter if `<<DELIM` (not `<<<`) appears outside quotes/comments."""
    in_sq = in_dq = esc = False
    i, n = 0, len(line)
    while i < n:
        ch = line[i]
        if esc:
            esc = False
        elif ch == "\\" and not in_sq:
            esc = True
        elif ch == "'" and not in_dq:
            in_sq = not in_sq
        elif ch == '"' and not in_sq:
            in_dq = not in_dq
        elif not in_sq and not in_dq:
            if ch == "#" and (i == 0 or line[i - 1].isspace()):
                break
            if ch == "<" and i + 1 < n and line[i + 1] == "<":
                if i + 2 < n and line[i + 2] == "<":
                    i += 3
                    continue
                match = _HEREDOC_START.match(line, i)
                if match:
                    return match.group(1)
        i += 1
    return None


_FIND_WRITE_PROGS = frozenset(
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
        "cp",
        "install",
        "rsync",
        "scp",
        "ln",
        "sed",
        "perl",
        "sh",
        "bash",
        "zsh",
        "dash",
    }
)


def find_has_write_exec(tokens: Sequence[str]) -> bool:
    """True if a `find` invocation uses `-delete` or `-exec`/`-execdir`/`-ok` with a writer."""
    for i, tok in enumerate(tokens):
        if tok == "-delete":
            return True
        if (
            tok in {"-exec", "-execdir", "-ok"}
            and i + 1 < len(tokens)
            and Path(tokens[i + 1]).name.lower() in _FIND_WRITE_PROGS
        ):
            return True
    return False


def split_heredocs(
    command: str,
) -> tuple[str, list[tuple[Literal["shell", "interpreter", "data"], str]]]:
    """Remove unquoted heredoc bodies before splitting, returning (cleaned, [(kind, body)])."""
    if "<<" not in command or "\n" not in command:
        return command, []
    kept: list[str] = []
    heredocs: list[tuple[Literal["shell", "interpreter", "data"], str]] = []
    lines = command.splitlines()
    i, n = 0, len(lines)
    while i < n:
        line = lines[i]
        kept.append(line)
        delim = _unquoted_heredoc_delim(line)
        if not delim:
            i += 1
            continue
        kind = heredoc_kind(line)
        body: list[str] = []
        i += 1
        while i < n:
            if lines[i].strip() == delim:
                break
            body.append(lines[i])
            i += 1
        if body:
            heredocs.append((kind, "\n".join(body)))
        i += 1
    return "\n".join(kept), heredocs


FALLBACK_PATH_RE = re.compile(r"(?:^|[\s=:'\"(])((?:~|/)[^\s'\";|&<>()]*)")
_CMD_POS_BEFORE_RE = re.compile(
    r"(?:^|(?:&&|\|\||[;{]|(?<!\\)\n|(?<!=)\(|(?<!>)\|))\s*"
    r"(?:(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*(?:sudo|env|nohup|time|exec)\s+)*$"
)
_FALLBACK_REDIRECT_TARGET_RE = re.compile(r"(?:>>?|>\||>&|&>)\s*['\"]?([^\s'\";|&<>()]+)")


def is_fallback_command_position(text: str, pos: int) -> bool:
    """True when ``pos`` is the leading executable token of a shell segment."""
    return bool(_CMD_POS_BEFORE_RE.search(text[:pos]))


def fallback_redirect_targets(text: str) -> list[str]:
    """Extract non-fd output redirect targets from an unparseable shell command."""
    targets: list[str] = []
    for match in _FALLBACK_REDIRECT_TARGET_RE.finditer(text or ""):
        raw = match.group(1)
        if raw.isdigit() or (raw.startswith("&") and raw[1:].isdigit()):
            continue
        targets.append(raw)
    return targets


def scan_fallback_command_paths(
    text: str, *, default_kind: AccessKind
) -> list[tuple[str, AccessKind]]:
    """Extract paths in fallback mode, keeping leading command executables as read."""
    source = text or ""
    out: list[tuple[str, AccessKind]] = []
    seen_writes: set[str] = set()
    if default_kind == "write":
        for raw in fallback_redirect_targets(source):
            seen_writes.add(raw)
            out.append((raw, "write"))
    for match in FALLBACK_PATH_RE.finditer(source):
        raw = match.group(1)
        if not raw or raw in seen_writes:
            continue
        is_non_write_cmd = (
            default_kind == "write"
            and is_fallback_command_position(source, match.start(1))
            and Path(raw).name.lower() not in _FIND_WRITE_PROGS
        )
        item_kind: AccessKind = "read" if is_non_write_cmd else default_kind
        out.append((raw, item_kind))
    return out
