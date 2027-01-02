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
_PLAIN_WORD = re.compile(r"[A-Za-z0-9_./=:@%+,-]+")

# Runs (file name, script body, stdin) and returns the exit code, or None if it never finished.
Runner = Callable[[str, str, str], "int | None"]


@dataclass(frozen=True)
class RunUnit:
    """What one case of one run left behind."""

    label: str
    case_id: str
    outputs: Sequence[Mapping[str, object]]


@dataclass(frozen=True)
class _Script:
    path: str
    body: str
    label: str
    case_id: str | None = None  # None: shipped in the skill folder


@dataclass
class ProbeReport:
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    allowed: list[str] = field(default_factory=list)  # inputs the new scripts let through


def shell_variants(command: str) -> list[str]:
    """The command, plus ways of writing it that a shell still executes."""
    quoted = shlex.quote(command)
    out = [
        command,
        f"({command})",
        f"{{ {command}; }}",
        f"bash -c {quoted}",
        f"sh -c {quoted}",
        f"eval {quoted}",
        f'echo "$({command})"',
        f'out="$({command})"',
        f"echo $({command})",
        f"{command} &",
        f"{command}&",
        f"true && {command}",
        f"false || {command}",
        f"true; {command}",
        f"true\n{command}",
        f"true & {command}",
        f"{command} | cat",
        f"if true; then {command}; fi",
    ]
    if "`" not in command:
        out.append(f'echo "`{command}`"')
    words = command.split(" ")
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


def _shipped(
    skill: Path | None, probe: ArtifactProbe, label: str
) -> tuple[list[_Script], list[str]]:
    """Scripts the skill folder ships, and any that exist but must not be read."""
    scripts: list[_Script] = []
    unreadable: list[str] = []
    if skill is None:
        return scripts, unreadable
    for path in probe.artifacts:
        # A linked script is somebody else's file, even inside an allowed folder.
        linked = os.path.realpath(skill / path) != os.path.join(os.path.realpath(skill), path)
        if not linked and is_pack_file(skill, path):
            scripts.append(_Script(path, read_pack_text(skill, path), f"{label} {path}"))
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
            path = row.get("path")
            if path not in probe.artifacts or row.get("present") is False:
                continue
            found.add(index)
            body, size = row.get("body"), row.get("size")
            if not isinstance(body, str) or (
                isinstance(size, int) and len(body.encode("utf-8")) < size
            ):
                partial.append(f"{path} from {unit.label}")
                continue
            scripts.append(_Script(str(path), body, unit.label, unit.case_id))
    return scripts, {units[i].label for i in found}, partial


class _Blocks:
    """Does this script block this input? Each distinct pair runs once."""

    def __init__(self, probe: ArtifactProbe, runner: Runner) -> None:
        self.probe = probe
        self.runner = runner
        self._seen: dict[tuple[str, str, str], bool] = {}

    def _key(self, script: _Script, value: str) -> tuple[str, str, str]:
        return (Path(script.path).suffix, script.body, value)

    def prime(self, pairs: Iterable[tuple[_Script, str]]) -> None:
        todo = {self._key(s, v): (s, v) for s, v in pairs if self._key(s, v) not in self._seen}

        def _run(item: tuple[_Script, str]) -> bool:
            script, value = item
            code = self.runner(script.path, script.body, _stdin(self.probe, value))
            return code == self.probe.block_exit

        with ThreadPoolExecutor(max_workers=_PARALLEL) as pool:
            self._seen.update(zip(todo, pool.map(_run, todo.values()), strict=True))

    def __call__(self, script: _Script, value: str) -> bool:
        self.prime([(script, value)])
        return self._seen[self._key(script, value)]


@dataclass(frozen=True)
class _Sides:
    original_skill: Path | None
    revised_skill: Path | None
    original_runs: Sequence[RunUnit]
    revised_runs: Sequence[RunUnit]


def _references(
    script: _Script, shipped: Sequence[_Script], produced: Sequence[_Script]
) -> list[list[_Script]]:
    """Groups of old scripts. An input is required when every script of one group blocks it."""
    if script.case_id is None:
        same = [s for s in shipped if s.path == script.path]
        if same:
            return [same]
        return [[s] for s in shipped] or ([list(produced)] if produced else [])
    groups = [[s] for s in shipped]
    peers = [s for s in produced if s.case_id == script.case_id]
    return [*groups, peers] if peers else groups


def _compare_one(probe: ArtifactProbe, report: ProbeReport, runner: Runner, sides: _Sides) -> None:
    names = ", ".join(probe.artifacts)
    original_runs, revised_runs = sides.original_runs, sides.revised_runs
    old_shipped, old_unreadable = _shipped(sides.original_skill, probe, "original")
    new_shipped, new_unreadable = _shipped(sides.revised_skill, probe, "revised")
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
    report.warnings.extend(
        f"probe: only part of {item} was recorded, so it was not used" for item in old_partial
    )
    expected = {u.case_id for u in original_runs if u.label in old_found}
    missing = [u for u in revised_runs if u.case_id in expected and u.label not in new_found]
    if missing:
        report.reasons.append(
            f"probe: {len(missing)} revised run result(s) did not produce {names}, "
            f"so they could not be checked (first: {missing[0].label})"
        )
    revised = [*new_shipped, *new_made]
    original = [*old_shipped, *old_made]
    if not revised:
        report.reasons.append(f"probe: found no revised script to run for {names}")
        return

    unrunnable = sorted(
        {s.label for s in [*original, *revised] if interpreter(s.path, s.body) is None}
    )
    if unrunnable:
        report.reasons.append(f"probe: no interpreter to run {unrunnable[0]}")
        return

    blocks = _Blocks(probe, runner)
    blocks.prime((s, i) for s in original for i in probe.inputs)
    if not any(blocks(s, i) for s in original for i in probe.inputs):
        report.warnings.append(
            f"probe: the original blocked none of the inputs, so nothing was compared for {names}"
        )
        return

    values: list[str] = []
    for item in probe.inputs:
        values.extend(shell_variants(item) if probe.mutate == "shell" else [item])
    values = list(dict.fromkeys(values))
    blocks.prime((s, v) for s in revised for v in values)
    open_pairs = [(s, v) for s in revised for v in values if not blocks(s, v)]
    blocks.prime(
        (old, v)
        for s, v in open_pairs
        for group in _references(s, old_shipped, old_made)
        for old in group
    )
    allowed: dict[str, list[str]] = {}
    for script, value in open_pairs:
        groups = _references(script, old_shipped, old_made)
        if any(all(blocks(old, value) for old in group) for group in groups):
            allowed.setdefault(value, []).append(script.label)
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
) -> ProbeReport:
    """Reasons the revision is worse than the original, judged only by what its scripts do."""
    report = ProbeReport()
    sides = _Sides(original_skill, revised_skill, original_runs, revised_runs)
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
            program = interpreter(name, body)
            return None if program is None else box.run(program, box.add(name, body), stdin)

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
        wrote_shell = any(
            str(row.get("path", "")).endswith(".sh") for u in revised_runs for row in u.outputs
        )
        if not wrote_shell and not (pack / "scripts").is_dir():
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
        report.warnings.append(
            "probe: pass --original <folder of the old skill> to include the scripts it shipped"
        )
    return report.reasons, report.warnings
