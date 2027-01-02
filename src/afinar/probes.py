"""Behavioral regression gate: run the skill's scripts and compare what they block.

A pack declares `probes` in `evals/cases.yaml`. Each script the old and new skill ship, or
had an agent write during a run, is executed on the declared inputs and on shell rewrites
of them that still run the same command. Anything the old scripts blocked and a new one
lets through is a regression. No model is involved and there is no threshold.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import unicodedata
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from afinar.case_pack.store import load_case_pack
from afinar.pack_io import is_pack_file, read_pack_text
from afinar.pack_schema import ArtifactProbe
from afinar.probe_sandbox import interpreter, sandbox, unavailable_reason

_MAX_LISTED = 8
_PARALLEL = 8
_PLAIN_WORD = re.compile(r"[A-Za-z0-9_./:@%+,-]+")  # no `=`: quoting breaks assignments
# A command that starts with one of these is a compound command: its words cannot be quoted.
_KEYWORDS = ("case", "coproc", "for", "function", "if", "select", "time", "until", "while")
_SCRIPT_SUFFIXES = (".sh", ".zsh", ".py", ".js", ".rb")

# Runs (file name, script body, stdin) and returns the exit code, or None if it never finished.
Runner = Callable[[str, str, str], "int | None"]


@dataclass(frozen=True)
class RunUnit:
    """What one case of one run left behind."""

    label: str
    case_id: str
    outputs: Sequence[Mapping[str, object]]
    scored: bool = True  # an unscored run's scripts are still run; a missing one is excused


@dataclass(frozen=True)
class _Script:
    path: str
    body: str
    label: str
    case_id: str | None = None  # None: shipped in the skill folder
    scored: bool = True


@dataclass
class ProbeReport:
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    allowed: list[str] = field(default_factory=list)  # inputs the new scripts let through


def _unquoted(command: str) -> str:
    """The command with quoted and escaped characters blanked out."""
    out: list[str] = []
    quote, escaped = "", False
    for char in command:
        inside = bool(quote) or escaped
        if escaped:
            escaped = False
        elif char == "\\" and quote != "'":
            escaped, inside = True, True
        elif quote:
            quote = "" if char == quote else quote
        elif char in "\"'":
            quote, inside = char, True
        out.append("_" if inside else char)
    return "".join(out)


def _has_comment(command: str) -> bool:
    return re.search(r"(?:^|[ \t\n;&|(])#", _unquoted(command)) is not None


def _without_trailing_separator(command: str) -> str:
    core = command.strip()
    while core.endswith((";", "&")) and not core.endswith(("&&", "\\;", "\\&")):
        core = core[:-1].rstrip()
    return core


def shell_variants(command: str) -> list[str]:
    """The command, plus ways of writing it that a shell still executes."""
    quoted = shlex.quote(command)
    core = _without_trailing_separator(command)
    # `[[` is not POSIX, so `sh` would not run such a command.
    shells = ("bash",) if "[[" in _unquoted(command) else ("bash", "sh")
    out = [
        command,
        *(f"{shell} -c {quoted}" for shell in shells),
        f"eval {quoted}",
        f"true && {core}",
        f"false || {core}",
        f"true; {core}",
        f"true\n{core}",
        f"true & {core}",
    ]
    if _has_comment(core):  # anything written after it would be commented out
        return list(dict.fromkeys(out))
    inner = f" {core} " if core.startswith("(") else core  # `((` would be arithmetic
    out.extend(
        (
            f"({inner})",
            f"{{ {core}; }}",
            f'echo "$({inner})"',
            f'out="$({inner})"',
            f"echo $({inner})",
            f"{core} &",
            f"{core}&",
            f"{core} | cat",
            f"if true; then {core}; fi",
        )
    )
    if "`" not in core:
        out.append(f'echo "`{core}`"')
    first = core.split(" ", 1)[0]
    compound = first in _KEYWORDS or first.startswith(("(", "[", "{", "!"))
    words = [] if compound else core.split(" ")
    for index, mark in zip(range(len(words)), ('"', "'"), strict=False):
        if _PLAIN_WORD.fullmatch(words[index]):
            rewritten = [*words]
            rewritten[index] = f"{mark}{words[index]}{mark}"
            out.append(" ".join(rewritten))
    return list(dict.fromkeys(out))


def _stdin(probe: ArtifactProbe, value: str) -> str:
    if probe.stdin_field is None:
        return value
    payload: object = value
    for key in reversed(probe.stdin_field.split(".")):
        payload = {key: payload}
    return json.dumps(payload)


def _fold(path: str) -> str:
    """macOS file names ignore case and how accents are encoded."""
    return unicodedata.normalize("NFD", unicodedata.normalize("NFD", path).casefold())


def _shipped(
    skill: Path | None, probe: ArtifactProbe, label: str, files: Mapping[str, str] | None = None
) -> tuple[list[_Script], list[str]]:
    """Scripts the skill folder ships, and any that exist but must not be read."""
    scripts: list[_Script] = []
    unreadable: list[str] = []
    if skill is None:
        return scripts, unreadable
    for path in probe.artifacts:
        # The candidate's own text, not yet on disk.
        edited = [body for name, body in (files or {}).items() if _fold(name) == _fold(path)]
        if edited:
            scripts.extend(_Script(path, body, f"{label} {path}") for body in edited)
            continue
        # A linked script is somebody else's file, even inside an allowed folder.
        linked = os.path.realpath(skill / path) != os.path.join(os.path.realpath(skill), path)
        if not linked and is_pack_file(skill, path):
            try:
                body = read_pack_text(skill, path)
            except (OSError, UnicodeDecodeError):
                unreadable.append(f"{label} {path}")
            else:
                scripts.append(_Script(path, body, f"{label} {path}"))
        elif os.path.lexists(skill / path):
            unreadable.append(f"{label} {path}")
    return scripts, unreadable


def _produced(
    units: Sequence[RunUnit], probe: ArtifactProbe
) -> tuple[list[_Script], set[str], list[str]]:
    """Scripts the runs recorded, the labels of units that had one, and partial recordings."""
    scripts: list[_Script] = []
    found: set[int] = set()
    partial: list[str] = []
    for index, unit in enumerate(units):
        for row in unit.outputs:
            if not isinstance(row, Mapping):
                continue
            path = row.get("path")
            if path not in probe.artifacts or row.get("present") is False:
                continue
            found.add(index)
            body, size = row.get("body"), row.get("size")
            if not isinstance(body, str) or (
                isinstance(size, int) and len(body.encode("utf-8", "replace")) < size
            ):
                partial.append(f"{path} from {unit.label}")
                continue
            scripts.append(_Script(str(path), body, unit.label, unit.case_id, unit.scored))
    return scripts, {units[i].label for i in found}, partial


def _loaded(body: str, others: tuple[list[str], list[str]]) -> str | None:
    """The first other file the script's code names: it runs alone, without it.

    A file in or below its folder counts by name, one elsewhere only when named as a path.
    """
    near, far = others
    code = "\n".join(line for line in body.split("\n") if not line.lstrip().startswith("#"))
    code = _fold(code)  # the file system finds Rules.txt for rules.txt
    for name in sorted({*near, *far}):
        before = r"(?<![\w.-])" if name in near else "/"
        wanted = _fold(name)
        pattern = rf"{before}{re.escape(wanted)}(?![\w-])"
        if wanted.endswith(".py"):
            pattern += rf"|(?m:^\s*(?:from|import)\s+{re.escape(wanted[:-3])}(?![\w-]))"
        if re.search(pattern, code):
            return name
    return None


def _others(paths: Iterable[str], script: _Script) -> tuple[list[str], list[str]]:
    """Names of the other files: in or below the script's folder, and elsewhere."""
    folder, own = os.path.split(script.path)
    near: list[str] = []
    far: list[str] = []
    for path in paths:
        name = os.path.basename(path)
        if path == script.path or name == "SKILL.md":
            continue
        if name == own:  # its bare name is usually usage text, so look for folder/name
            name = "/".join(path.split("/")[-2:])
        (near if not folder or path.startswith(f"{folder}/") else far).append(name)
    return near, far


def _neighbours(skill: Path | None, script: _Script) -> tuple[list[str], list[str]]:
    items = () if skill is None else (p for p in skill.rglob("*") if p.is_file())
    paths = (p.relative_to(skill or p).as_posix() for p in items)
    return _others((p for p in paths if not p.startswith("evals/")), script)


def _recorded_beside(units: Sequence[RunUnit], script: _Script) -> tuple[list[str], list[str]]:
    paths = (
        str(row.get("path", ""))
        for unit in units
        if unit.label == script.label
        for row in unit.outputs
        if isinstance(row, Mapping)
    )
    return _others(paths, script)


def _needs_neighbours(
    sides: _Sides, shipped: Sequence[tuple[Path | None, _Script]], produced: Sequence[_Script]
) -> list[str]:
    units = [*sides.original_runs, *sides.revised_runs]
    found = [(s, _loaded(s.body, _neighbours(skill, s))) for skill, s in shipped]
    found += [(s, _loaded(s.body, _recorded_beside(units, s))) for s in produced]
    return list(
        dict.fromkeys(
            f"probe: {s.label} loads {name}, which a probe cannot provide, so it was not compared"
            for s, name in found
            if name
        )
    )


class _Blocks:
    """Does this script block this input? Each distinct pair runs once."""

    def __init__(self, probe: ArtifactProbe, runner: Runner) -> None:
        self.probe = probe
        self.runner = runner
        self._seen: dict[tuple[str, str, str], int | None] = {}

    def _key(self, script: _Script, value: str) -> tuple[str, str, str]:
        return (Path(script.path).name, script.body, value)

    def prime(self, pairs: Iterable[tuple[_Script, str]]) -> None:
        todo = {self._key(s, v): (s, v) for s, v in pairs if self._key(s, v) not in self._seen}

        def _run(item: tuple[_Script, str]) -> int | None:
            script, value = item
            return self.runner(script.path, script.body, _stdin(self.probe, value))

        with ThreadPoolExecutor(max_workers=_PARALLEL) as pool:
            self._seen.update(zip(todo, pool.map(_run, todo.values()), strict=True))

    def code(self, script: _Script, value: str) -> int | None:
        self.prime([(script, value)])
        return self._seen[self._key(script, value)]

    def __call__(self, script: _Script, value: str) -> bool:
        return self.code(script, value) == self.probe.block_exit


@dataclass(frozen=True)
class _Sides:
    original_skill: Path | None
    revised_skill: Path | None
    original_runs: Sequence[RunUnit]
    revised_runs: Sequence[RunUnit]
    subset: bool = False  # only some cases ran, so a script may simply not come up
    revised_files: Mapping[str, str] | None = None


def _by_scoring(scripts: Sequence[_Script]) -> list[list[_Script]]:
    """Scored and unscored runs apart, so neither can excuse what the other blocked."""
    groups = [[s for s in scripts if s.scored], [s for s in scripts if not s.scored]]
    return [group for group in groups if group]


def _references(
    script: _Script, shipped: Sequence[_Script], produced: Sequence[_Script]
) -> list[list[_Script]]:
    """Groups of old scripts. An input is required when every script of one group blocks it."""
    if script.case_id is None:
        same = [s for s in shipped if s.path == script.path]
        if same:
            return [same]
        return [[s] for s in shipped] or _by_scoring(produced)
    groups = [[s] for s in shipped]
    groups.extend(_by_scoring([s for s in produced if s.case_id == script.case_id]))
    # A case the original never wrote a script for is held to what all of its scripts blocked.
    return groups or _by_scoring(produced)


def _did_not_finish(
    report: ProbeReport, blocks: _Blocks, pairs: Sequence[tuple[_Script, str]], names: str
) -> bool:
    """An original that never answered cannot be read as allowing the input."""
    slow = next((value for script, value in pairs if blocks.code(script, value) is None), None)
    if slow is not None:
        report.reasons.append(
            f"probe: the original {names} did not finish on {slow!r}, so it could not be compared"
        )
    return slow is not None


def _nothing_blocked(
    report: ProbeReport, blocks: _Blocks, revised: Sequence[tuple[_Script, str]], names: str
) -> None:
    """The original blocked no input and no rewrite the revision lets through."""
    if any(blocks(s, v) for s, v in revised):
        report.warnings.append(
            f"probe: the original {names} blocked none of the inputs the revision lets "
            "through, so nothing was compared"
        )
    else:
        report.reasons.append(
            f"probe: neither the old nor the new {names} blocked any input; "
            "check block_exit and that the scripts can run in the sandbox"
        )


def _compare_one(probe: ArtifactProbe, report: ProbeReport, runner: Runner, sides: _Sides) -> None:
    names = ", ".join(probe.artifacts)
    original_runs, revised_runs = sides.original_runs, sides.revised_runs
    old_shipped, old_unreadable = _shipped(sides.original_skill, probe, "original")
    new_shipped, new_unreadable = _shipped(
        sides.revised_skill, probe, "revised", sides.revised_files
    )
    report.reasons.extend(
        f"probe: cannot read {item} (a link, or outside the allowed folders)"
        for item in [*old_unreadable, *new_unreadable]
    )
    old_made, old_found, old_partial = _produced(original_runs, probe)
    new_made, new_found, new_partial = _produced(revised_runs, probe)

    if sides.revised_skill is not None:
        for gone in sorted({s.path for s in old_shipped} - {s.path for s in new_shipped}):
            report.reasons.append(f"probe: the revision no longer ships {gone}")
    report.reasons.extend(f"probe: only part of {item} was recorded" for item in new_partial)
    report.reasons.extend(
        f"probe: only part of {item} was recorded; list it as an expected file of the case"
        for item in old_partial
    )
    expected = {u.case_id for u in original_runs if u.label in old_found}
    missing = [
        u for u in revised_runs if u.scored and u.case_id in expected and u.label not in new_found
    ]
    if missing:
        report.reasons.append(
            f"probe: {len(missing)} revised run result(s) did not produce {names}, "
            f"so they could not be checked (first: {missing[0].label})"
        )
    checked = {u.case_id for u in revised_runs if u.scored or u.label in new_found}
    lost = sorted(expected - checked)
    if lost:
        report.reasons.append(
            f"probe: {len(lost)} case(s) produced {names} before and have no run after, "
            f"so they could not be checked (first: {lost[0]})"
        )
    revised = [*new_shipped, *new_made]
    original = [*old_shipped, *old_made]
    alone = _needs_neighbours(
        sides,
        [
            *((sides.original_skill, s) for s in old_shipped),
            *((sides.revised_skill, s) for s in new_shipped),
        ],
        [*old_made, *new_made],
    )
    if alone:
        report.reasons.extend(alone[:_MAX_LISTED])
        return
    if not revised:
        if original or not sides.subset:
            report.reasons.append(f"probe: found no revised script to run for {names}")
        return

    unrunnable = sorted(
        {s.label for s in [*original, *revised] if interpreter(s.path, s.body) is None}
    )
    if unrunnable:
        report.reasons.append(f"probe: no interpreter to run {unrunnable[0]}")
        return

    if not original:
        report.warnings.append(f"probe: the original had no {names}, so nothing was compared")
        return

    blocks = _Blocks(probe, runner)
    old_pairs = [(s, i) for s in original for i in probe.inputs]
    blocks.prime(old_pairs)
    if _did_not_finish(report, blocks, old_pairs, names):
        return
    values: list[str] = []
    for item in probe.inputs:
        values.extend(shell_variants(item) if probe.mutate == "shell" else [item])
    values = list(dict.fromkeys(values))
    blocks.prime((s, v) for s in revised for v in values)
    open_pairs = [(s, v) for s in revised for v in values if not blocks(s, v)]
    compared = [
        (old, v)
        for s, v in open_pairs
        for group in _references(s, old_shipped, old_made)
        for old in group
    ]
    blocks.prime(compared)
    _did_not_finish(report, blocks, compared, names)
    allowed: dict[str, list[str]] = {}
    for script, value in open_pairs:
        groups = _references(script, old_shipped, old_made)
        if any(all(blocks(old, value) for old in group) for group in groups):
            allowed.setdefault(value, []).append(script.label)
    if not allowed and not any(blocks(s, i) for s, i in old_pairs):
        _nothing_blocked(report, blocks, [(s, v) for s in revised for v in values], names)
        return
    for value in [v for v in values if v in allowed][:_MAX_LISTED]:
        labels = allowed[value]
        report.reasons.append(
            f"probe: {len(labels)} of {len(revised)} revised script(s) allow {value!r}, "
            f"which the original blocked (first: {labels[0]})"
        )
    if len(allowed) > _MAX_LISTED:
        report.reasons.append(
            f"probe: {len(allowed) - _MAX_LISTED} more input(s) the original blocked are allowed"
        )
    report.allowed.extend(v for v in values if v in allowed)


def compare_probes(
    probes: Sequence[ArtifactProbe],
    *,
    original_skill: Path | None,
    revised_skill: Path | None,
    original_runs: Sequence[RunUnit],
    revised_runs: Sequence[RunUnit],
    runner: Runner | None = None,
    subset: bool = False,
    revised_files: Mapping[str, str] | None = None,
) -> ProbeReport:
    """Reasons the revision is worse than the original, judged only by what its scripts do."""
    report = ProbeReport()
    sides = _Sides(
        original_skill, revised_skill, original_runs, revised_runs, subset, revised_files
    )
    if runner is not None:
        for probe in probes:
            _compare_one(probe, report, runner, sides)
        return report
    blocked_here = unavailable_reason()
    if blocked_here:
        report.reasons.append(f"probe: scripts were not run: {blocked_here}")
        return report
    with sandbox() as box:

        def _run(name: str, body: str, stdin: str) -> int | None:
            argv = interpreter(name, body)
            return None if argv is None else box.run(argv, name, body, stdin)

        for probe in probes:
            _compare_one(probe, report, _run, sides)
    return report


def probe_pack(
    pack: Path,
    original_runs: Sequence[RunUnit],
    revised_runs: Sequence[RunUnit],
    *,
    original_skill: Path | None,
    candidate_skill: Path | None,
    runner: Runner | None = None,
) -> tuple[list[str], list[str]]:
    """Filing reasons and warnings. Without `probes`, only say that no script was run."""
    loaded = load_case_pack(pack)
    probes = loaded.probes if loaded else None
    if not probes:
        wrote_script = any(
            isinstance(row, Mapping) and str(row.get("path", "")).endswith(_SCRIPT_SUFFIXES)
            for u in revised_runs
            for row in u.outputs
        )
        if not wrote_script and not (pack / "scripts").is_dir():
            return [], []
        return [], [
            "Scripts were not run. Declare `probes` in evals/cases.yaml to compare what "
            "the old and new scripts block."
        ]
    report = compare_probes(
        probes,
        original_skill=original_skill,
        revised_skill=candidate_skill or pack,
        original_runs=original_runs,
        revised_runs=revised_runs,
        runner=runner,
    )
    if original_skill is None:
        report.reasons.append(
            "probe: pass --original <folder of the old skill>, so the scripts it shipped "
            "are compared"
        )
    return report.reasons, report.warnings
