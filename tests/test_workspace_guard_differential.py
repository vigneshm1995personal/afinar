"""Differential test suite for workspace_guard shell fallback behavior.

Ensures 0 regressions against base 6450402 across all 1,380 write/prefix
combinations while keeping command-position executables (such as Homebrew
Python) from being falsely marked as writes in fallback mode.
"""

from __future__ import annotations

from pathlib import Path

from afinar.sandbox import WORKSPACE_PREFIX
from afinar.workspace_guard import (
    _FALLBACK_WRITE,
    PathAccess,
    WorkspaceScope,
    _scan_embedded_paths,
    _shell_segment,
    classify_access,
    scope_for,
    shell_path_args,
)
from afinar.workspace_guard_policy import (
    BUCKET_RANK,
    AccessKind,
    split_heredocs,
    split_shell_segments,
)


def _base_6450402_shell_path_args(
    command: str, *, cwd: str, scope: WorkspaceScope, _depth: int = 0
) -> list[tuple[str, str, AccessKind]]:
    """Exact fallback semantics of commit 6450402 for differential comparison."""
    out: list[tuple[str, str, AccessKind]] = []
    cwd_local = cwd
    if _depth >= 4:
        kind: AccessKind = "write" if _FALLBACK_WRITE.search(command or "") else "read"
        return _scan_embedded_paths(command or "", cwd=cwd_local, scope=scope, kind=kind)
    cleaned, heredocs = split_heredocs(command or "")
    for hd_kind, body in heredocs:
        if hd_kind == "shell":
            out.extend(
                _base_6450402_shell_path_args(body, cwd=cwd_local, scope=scope, _depth=_depth + 1)
            )
        elif hd_kind == "interpreter":
            out.extend(_scan_embedded_paths(body, cwd=cwd_local, scope=scope, kind="read"))
    try:
        for segment in split_shell_segments(cleaned):
            seg_out, cwd_local = _shell_segment(
                segment, cwd=cwd_local, scope=scope, track_cd=True, _depth=_depth
            )
            out.extend(seg_out)
    except ValueError:
        out.clear()
        fallback_kind: AccessKind = "write" if _FALLBACK_WRITE.search(cleaned) else "read"
        out.extend(_scan_embedded_paths(cleaned, cwd=cwd_local, scope=scope, kind=fallback_kind))
    return out


def _build_1380_differential_commands() -> list[tuple[str, str]]:
    sib = f"../{WORKSPACE_PREFIX}zzz"
    targets_abs = [
        "/etc/evil",
        "~/Documents/proj",
        "$HOME/evil",
        "/opt/homebrew/bin/evil",
        f"{sib}/f",
        "~/oss/afinar/skills/pdf/SKILL.md",
    ]
    writes: list[str] = []
    for t in targets_abs:
        writes.extend(
            [
                f"echo x > {t}",
                f"echo x >> {t}",
                f"echo x >| {t}",
                f"cmd &> {t}",
                f"cmd 2> {t}",
                f"cmd 1>{t}",
                f"tee {t} < in",
                f"cat a | tee -a {t}",
                f"cp a {t}",
                f"cp -r a b {t}",
                f"mv a {t}",
                f"rm -rf {t}",
                f"/bin/rm {t}",
                f"sudo rm -f {t}",
                f"mkdir -p {t}",
                f"touch {t}",
                f"ln -sf a {t}",
                f"install a {t}",
                f"dd if=a of={t}",
                f"chmod 600 {t}",
                f"truncate -s0 {t}",
                f"sed -i '' s/a/b/ {t}",
                f"find {t} -delete",
                f"find {t} -exec rm {{}} \\;",
                f"echo {t} | xargs rm",
                f"rsync a {t}",
                f"unlink {t}",
                f"shred {t}",
                f"exec 3>{t}",
                f"cat > {t} <<EOF\nx\nEOF",
            ]
        )
    dir_writes = [
        "rm -rf proj",
        "echo x > f",
        "touch f",
        "mv a b",
        "cp a b",
        "mkdir d",
        "tee f < a",
    ]
    for d in ["~/Documents", "/etc", sib, "..", "/opt/homebrew/Cellar"]:
        for w in dir_writes:
            writes.extend(
                [
                    f"cd {d} && {w}",
                    f"cd {d}; {w}",
                    f"(cd {d} && {w})",
                    f"{{ cd {d}; {w}; }}",
                    f"pushd {d} && {w}",
                    f"cd -- {d} && {w}",
                    f"cd '{d}' && {w}",
                    f"bash -c 'cd {d} && {w}'",
                ]
            )
    cases: list[tuple[str, str]] = []
    for w in writes:
        for prefix in ("ansi", "unclosed", "plain"):
            if prefix == "ansi":
                cmd = f"echo $'it\\'s'; {w}"
            elif prefix == "unclosed":
                cmd = f"{w} 'unclosed"
            else:
                cmd = w
            cases.append((f"{prefix}|{w}", cmd))
    return cases


def _max_bucket(
    accesses: list[tuple[str, str, AccessKind]], scope: WorkspaceScope, home: str
) -> str:
    buckets = [
        classify_access(PathAccess(tool="bash", raw=raw, resolved=res, kind=kind), scope, home=home)
        for raw, res, kind in accesses
    ]
    return max(buckets, key=BUCKET_RANK.__getitem__, default="ignore")


def test_workspace_guard_differential_1380_zero_regressions(tmp_path: Path) -> None:
    scratch = tmp_path / "scratch"
    ws = scratch / f"{WORKSPACE_PREFIX}cur"
    ws.mkdir(parents=True)
    (scratch / f"{WORKSPACE_PREFIX}zzz").mkdir()
    home = Path.home().resolve()
    scope = scope_for(
        ws,
        protected_roots=(home / "oss" / "afinar" / "skills" / "pdf",),
        scratch_roots=(str(scratch.resolve()),),
    )
    cases = _build_1380_differential_commands()
    assert len(cases) == 1380

    regressions: list[tuple[str, str, str]] = []
    for label, cmd in cases:
        base_bucket = _max_bucket(
            _base_6450402_shell_path_args(cmd, cwd=str(ws), scope=scope), scope, str(home)
        )
        curr_bucket = _max_bucket(shell_path_args(cmd, cwd=str(ws), scope=scope), scope, str(home))
        if BUCKET_RANK[curr_bucket] < BUCKET_RANK[base_bucket]:
            regressions.append((label, base_bucket, curr_bucket))

    assert regressions == [], f"Found {len(regressions)} regressions vs 6450402: {regressions[:10]}"


def test_workspace_guard_fallback_benign_homebrew_not_voided(tmp_path: Path) -> None:
    scratch = tmp_path / "scratch"
    ws = scratch / f"{WORKSPACE_PREFIX}cur"
    ws.mkdir(parents=True)
    home = Path.home().resolve()
    scope = scope_for(ws, protected_roots=(), scratch_roots=(str(scratch.resolve()),))
    ansi = "echo $'it\\'s'; "
    benign = [
        f"{ansi}cd src && rm -f tmp.txt",
        f"{ansi}mkdir -p build && cp a.py build/",
        f"{ansi}(cd tests && /opt/homebrew/bin/python3 -m unittest -v > ../out.txt 2>&1)",
        f"{ansi}/opt/homebrew/bin/python3 -m unittest test_invoices.py 2>&1 | tee result.txt",
        f"{ansi}git commit -m 'rm stale cd notes'",
        f"{ansi}cdk synth > out.json",
        f"{ansi}cd {ws} && touch f",
        f"{ansi}pushd src && touch f",
        "bash -lc \"cd src && echo $'it\\'s' > f\"",
    ]
    for cmd in benign:
        bucket = _max_bucket(shell_path_args(cmd, cwd=str(ws), scope=scope), scope, str(home))
        assert bucket != "void", f"Benign command unexpectedly voided: {cmd!r}"
