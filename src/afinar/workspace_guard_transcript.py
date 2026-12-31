"""Parse harness stdout for filesystem path references."""

from __future__ import annotations

import json
import os
import re
import shlex
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

from afinar.workspace_guard import (
    PathAccess,
    WorkspaceScope,
    glob_literal_prefix,
    resolve_tool_path,
    shell_path_args,
)
from afinar.workspace_guard_policy import AccessKind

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
_WRITE_FILE_TOOLS = frozenset(
    {
        "write",
        "edit",
        "multiedit",
        "notebookedit",
        "delete",
        "strreplace",
        "searchreplace",
        "applypatch",
        "editnotebook",
    }
)
_READ_FILE_TOOLS = frozenset({"read", "readfile", "readlints", "view", "skill"})
_HEREDOC_REDIRECT_OPS = frozenset({"<<", "<<-", "<<<"})
_INPUT_REDIRECT_OPS = frozenset({"<", "<&"})


def _first_non_empty(args: dict[str, object], keys: Sequence[str]) -> str | None:
    for key in keys:
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _record_path(
    accesses: list[PathAccess],
    tool: str,
    raw: str,
    *,
    base: str,
    scope: WorkspaceScope,
    kind: AccessKind = "read",
    parse_path: str = "tool_arg",
) -> None:
    resolved = resolve_tool_path(raw, base=base, scope=scope)
    if resolved is None:
        return
    accesses.append(
        PathAccess(tool=tool, raw=raw, resolved=resolved, kind=kind, parse_path=parse_path)
    )


def _glob_paths(
    tool: str,
    args: dict[str, object],
    *,
    workspace: str,
    scope: WorkspaceScope,
    accesses: list[PathAccess],
) -> str:
    base_raw = _first_non_empty(args, _GLOB_BASE_KEYS) or workspace
    base_resolved = resolve_tool_path(base_raw, base=workspace, scope=scope) or workspace
    _record_path(accesses, tool, base_raw, base=workspace, scope=scope)
    pattern = _first_non_empty(args, _GLOB_PATTERN_KEYS) or ""
    if pattern:
        prefix = glob_literal_prefix(pattern)
        if prefix:
            if os.path.isabs(prefix):
                _record_path(accesses, tool, prefix, base=workspace, scope=scope)
            else:
                _record_path(accesses, tool, prefix, base=base_resolved, scope=scope)
    for key in _GLOB_LIST_KEYS:
        val = args.get(key)
        if isinstance(val, list):
            for item in val:
                if isinstance(item, str) and item.strip():
                    _record_path(accesses, tool, item.strip(), base=base_resolved, scope=scope)
    return base_resolved


def _file_arg_paths(
    tool: str,
    args: dict[str, object],
    *,
    base: str,
    scope: WorkspaceScope,
    accesses: list[PathAccess],
    kind: AccessKind = "read",
) -> None:
    for key in _FILE_KEYS:
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            _record_path(accesses, tool, val.strip(), base=base, scope=scope, kind=kind)


def _walk_tool_results(
    tool: str,
    node: Any,
    *,
    base: str,
    scope: WorkspaceScope,
    accesses: list[PathAccess],
    parent_key: str | None = None,
) -> None:
    if isinstance(node, dict):
        for key, val in node.items():
            if key in _SKIP_RESULT_KEYS:
                continue
            _walk_tool_results(tool, val, base=base, scope=scope, accesses=accesses, parent_key=key)
        return
    if isinstance(node, list):
        for item in node:
            _walk_tool_results(
                tool, item, base=base, scope=scope, accesses=accesses, parent_key=parent_key
            )
        return
    if not isinstance(node, str):
        return
    text = node
    if "\n" in text or len(text) > 4096:
        return
    looks_path = (
        text.startswith("/")
        or text.startswith("~")
        or bool(re.match(r"^[A-Za-z]:[\\/]", text))
        or parent_key in _PATH_ARG_KEYS
    )
    if not looks_path:
        return
    _record_path(accesses, tool, text, base=base, scope=scope, parse_path="tool_result")


def _cursor_tool_payload(obj: dict[str, object]) -> tuple[str, dict[str, object]] | None:
    block = obj.get("tool_call")
    if not isinstance(block, dict):
        return None
    for key, payload in block.items():
        if key.endswith("ToolCall") and isinstance(payload, dict):
            return key[: -len("ToolCall")].lower(), payload
    return None


def _parse_executable_commands(
    parsing: dict[str, object], *, cwd: str, scope: WorkspaceScope
) -> list[tuple[str, str, AccessKind, str]]:
    out: list[tuple[str, str, AccessKind, str]] = []
    commands = parsing.get("executableCommands")
    if not isinstance(commands, list):
        return out
    cwd_track = cwd
    for entry in commands:
        if not isinstance(entry, dict):
            continue
        raw_name = str(entry.get("name") or "")
        name = Path(raw_name).name.lower()
        args_list = entry.get("args")
        if name == "cd" and isinstance(args_list, list) and args_list:
            val = str(args_list[0].get("value") if isinstance(args_list[0], dict) else args_list[0])
            resolved = resolve_tool_path(val, base=cwd_track, scope=scope)
            if resolved:
                out.append((val, resolved, "read", "shell_parsing_result"))
                cwd_track = resolved
            continue
        argv: list[str] = [raw_name or name]
        if isinstance(args_list, list):
            for arg in args_list:
                if isinstance(arg, dict):
                    argv.append(str(arg.get("value") or ""))
        seg = " ".join(shlex.quote(p) for p in argv if p)
        sources: list[str] = []
        items = shell_path_args(seg, cwd=cwd_track, scope=scope, parse_paths=sources)
        for idx, (raw, resolved, kind) in enumerate(items):
            src = sources[idx] if idx < len(sources) else "shell_parsing_result"
            out.append((raw, resolved, kind, f"shell_parsing_result:{src}"))
    redirects = parsing.get("redirects")
    if isinstance(redirects, list):
        for item in redirects:
            if not isinstance(item, dict):
                continue
            op = str(item.get("operator") or "").strip()
            if op in _HEREDOC_REDIRECT_OPS:
                continue
            target = item.get("targetText")
            if isinstance(target, str) and target.strip() and not target.strip().isdigit():
                resolved = resolve_tool_path(target.strip(), base=cwd_track, scope=scope)
                if resolved:
                    redir_kind: AccessKind = "read" if op in _INPUT_REDIRECT_OPS else "write"
                    out.append(
                        (target.strip(), resolved, redir_kind, "shell_parsing_result_redirect")
                    )
    return out


def _claude_tool_use_block(
    block: dict[str, object],
    *,
    workspace: str,
    scope: WorkspaceScope,
    accesses: list[PathAccess],
    claude_pending: dict[str, str],
) -> None:
    name = str(block.get("name") or "").lower()
    tool_id = str(block.get("id") or "")
    raw_inp = block.get("input")
    inp: dict[str, object] = cast(dict[str, object], raw_inp) if isinstance(raw_inp, dict) else {}
    if tool_id:
        claude_pending[tool_id] = name
    if name == "read":
        _file_arg_paths(name, inp, base=workspace, scope=scope, accesses=accesses, kind="read")
    elif name in {"write", "edit", "multiedit", "notebookedit"}:
        _file_arg_paths(name, inp, base=workspace, scope=scope, accesses=accesses, kind="write")
    elif name == "glob":
        _glob_paths(name, inp, workspace=workspace, scope=scope, accesses=accesses)
    elif name == "grep" or name == "ls":
        path = _first_non_empty(inp, ("path",)) or workspace
        _record_path(accesses, name, path, base=workspace, scope=scope)
    elif name == "bash":
        cmd = str(inp.get("command") or "")
        sources: list[str] = []
        items = shell_path_args(cmd, cwd=workspace, scope=scope, parse_paths=sources)
        for idx, (raw, resolved, kind) in enumerate(items):
            src = sources[idx] if idx < len(sources) else "shell_parsed"
            accesses.append(
                PathAccess(
                    tool=name, raw=raw, resolved=resolved, kind=kind, parse_path=src, command=cmd
                )
            )


def tool_path_accesses(stdout: str, scope: WorkspaceScope) -> list[PathAccess]:
    accesses: list[PathAccess] = []
    workspace = scope.workspace
    claude_pending: dict[str, str] = {}
    for line in stdout.splitlines():
        text = line.strip()
        if not text.startswith("{"):
            continue
        try:
            obj = json.loads(text)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        kind = str(obj.get("type") or "")
        if kind == "tool_call":
            parsed = _cursor_tool_payload(obj)
            if parsed is None:
                continue
            tool, payload = parsed
            raw_args = payload.get("args")
            args: dict[str, object] = (
                cast(dict[str, object], raw_args) if isinstance(raw_args, dict) else {}
            )
            subtype = str(obj.get("subtype") or "")
            if subtype in {"started", "completed"}:
                base = workspace
                if tool in _SHELL_TOOLS:
                    wd = _first_non_empty(args, ("workingDirectory", "cwd", "working_directory"))
                    shell_base = (
                        resolve_tool_path(wd, base=workspace, scope=scope) if wd else workspace
                    ) or workspace
                    cmd = str(args.get("command") or "")
                    parsing = args.get("parsingResult")
                    if isinstance(parsing, dict) and parsing.get("executableCommands"):
                        for raw, resolved, kind, src in _parse_executable_commands(
                            parsing, cwd=shell_base, scope=scope
                        ):
                            accesses.append(
                                PathAccess(
                                    tool=tool,
                                    raw=raw,
                                    resolved=resolved,
                                    kind=kind,
                                    parse_path=src,
                                    command=cmd,
                                )
                            )
                    else:
                        sources: list[str] = []
                        items = shell_path_args(
                            cmd, cwd=shell_base, scope=scope, parse_paths=sources
                        )
                        for idx, (raw, resolved, kind) in enumerate(items):
                            src = sources[idx] if idx < len(sources) else "shell_parsed"
                            accesses.append(
                                PathAccess(
                                    tool=tool,
                                    raw=raw,
                                    resolved=resolved,
                                    kind=kind,
                                    parse_path=src,
                                    command=cmd,
                                )
                            )
                elif tool == "glob":
                    _glob_paths(tool, args, workspace=workspace, scope=scope, accesses=accesses)
                elif tool in {"grep", "rg", "search", "codebasesearch", "semanticsearch"}:
                    base_raw = _first_non_empty(args, _GLOB_BASE_KEYS) or workspace
                    base = resolve_tool_path(base_raw, base=workspace, scope=scope) or workspace
                    _record_path(accesses, tool, base_raw, base=workspace, scope=scope)
                    path = args.get("path")
                    if isinstance(path, str) and path.strip():
                        _record_path(accesses, tool, path.strip(), base=workspace, scope=scope)
                    for key in _GLOB_LIST_KEYS:
                        val = args.get(key)
                        if isinstance(val, list):
                            for item in val:
                                if isinstance(item, str) and item.strip():
                                    _record_path(
                                        accesses, tool, item.strip(), base=base, scope=scope
                                    )
                elif tool in {"ls", "list", "listdir", "listdirectory"}:
                    base_raw = _first_non_empty(args, _GLOB_BASE_KEYS) or workspace
                    base = resolve_tool_path(base_raw, base=workspace, scope=scope) or workspace
                    _record_path(accesses, tool, base_raw, base=workspace, scope=scope)
                else:
                    base = workspace
                    if tool in _READ_FILE_TOOLS:
                        file_kind: AccessKind = "read"
                    elif tool in _WRITE_FILE_TOOLS:
                        file_kind = "write"
                    else:
                        file_kind = "write"
                    _file_arg_paths(
                        tool, args, base=base, scope=scope, accesses=accesses, kind=file_kind
                    )
            if subtype == "completed" and tool not in _SHELL_TOOLS:
                result = payload.get("result")
                if result is not None:
                    res_base = workspace
                    if tool == "glob":
                        res_base = _glob_paths(
                            tool, args, workspace=workspace, scope=scope, accesses=accesses
                        )
                    elif tool in {
                        "grep",
                        "rg",
                        "search",
                        "codebasesearch",
                        "semanticsearch",
                        "ls",
                        "list",
                        "listdir",
                        "listdirectory",
                    }:
                        base_raw = _first_non_empty(args, _GLOB_BASE_KEYS) or workspace
                        res_base = (
                            resolve_tool_path(base_raw, base=workspace, scope=scope) or workspace
                        )
                    _walk_tool_results(tool, result, base=res_base, scope=scope, accesses=accesses)
        elif kind == "assistant":
            message = obj.get("message")
            if not isinstance(message, dict):
                continue
            content = message.get("content")
            if not isinstance(content, list):
                continue
            for block in content:
                if not isinstance(block, dict) or block.get("type") != "tool_use":
                    continue
                _claude_tool_use_block(
                    block,
                    workspace=workspace,
                    scope=scope,
                    accesses=accesses,
                    claude_pending=claude_pending,
                )
        elif kind == "tool_use":
            _claude_tool_use_block(
                obj,
                workspace=workspace,
                scope=scope,
                accesses=accesses,
                claude_pending=claude_pending,
            )
        elif kind == "user":
            message = obj.get("message")
            if not isinstance(message, dict):
                continue
            content = message.get("content")
            blocks = content if isinstance(content, list) else []
            for block in blocks:
                if not isinstance(block, dict) or block.get("type") != "tool_result":
                    continue
                tool_id = str(block.get("tool_use_id") or "")
                tool = claude_pending.get(tool_id, "")
                if tool not in {"glob", "grep", "ls"}:
                    continue
                body = block.get("content")
                lines: list[str] = []
                if isinstance(body, str):
                    lines = body.splitlines()
                elif isinstance(body, list):
                    for part in body:
                        if isinstance(part, dict) and part.get("type") == "text":
                            lines.extend(str(part.get("text") or "").splitlines())
                for ln in lines:
                    if not (ln.startswith("/") or ln.startswith("~")):
                        continue
                    if tool == "grep" and re.match(r"^[^:]+:\d+:", ln):
                        raw = ln.split(":", 1)[0]
                    else:
                        raw = ln
                    _record_path(
                        accesses, tool, raw, base=workspace, scope=scope, parse_path="tool_result"
                    )
        elif kind in {"item.started", "item.completed"}:
            item = obj.get("item")
            if not isinstance(item, dict):
                continue
            item_type = str(item.get("type") or "")
            if item_type == "command_execution":
                cmd = str(item.get("command") or "")
                codex_sources: list[str] = []
                codex_items = shell_path_args(
                    cmd, cwd=workspace, scope=scope, parse_paths=codex_sources
                )
                for idx, (raw, resolved, kind) in enumerate(codex_items):
                    src = codex_sources[idx] if idx < len(codex_sources) else "shell_parsed"
                    accesses.append(
                        PathAccess(
                            tool="shell",
                            raw=raw,
                            resolved=resolved,
                            kind=kind,
                            parse_path=src,
                            command=cmd,
                        )
                    )
            elif item_type == "file_change":
                changes = item.get("changes")
                if isinstance(changes, list):
                    for ch in changes:
                        if isinstance(ch, dict):
                            path = ch.get("path")
                            if isinstance(path, str) and path.strip():
                                _record_path(
                                    accesses,
                                    "file_change",
                                    path.strip(),
                                    base=workspace,
                                    scope=scope,
                                    kind="write",
                                )
    return accesses
