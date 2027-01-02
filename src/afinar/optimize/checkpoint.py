"""Save each completed optimize step under ``--out`` so a stopped run can resume.

The loop is deterministic given what ``evaluate`` and ``propose`` return (the split is
seeded), so resuming replays saved results and runs only the calls that never finished.
Gate verdicts are recomputed from the saved candidates and listed in ``rounds.json``.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
import stat
import tempfile
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, TextIO, TypedDict, TypeVar, cast

from afinar import __version__
from afinar.compat_env import LEGACY_PREFIX, NEW_PREFIX
from afinar.config import LLMConfig, get_llm_config, load_env
from afinar.errors import AfinarError
from afinar.harness import live_harness_or_error
from afinar.optimize.editable import copy_pack_tree
from afinar.optimize.models import (
    CaseOutcome,
    CaseRecord,
    OptimizeConfig,
    RoundRecord,
    SplitResult,
    SuiteEvalRun,
)
from afinar.optimize.proposer import OptimizerAgent, Proposal, propose
from afinar.optimize.scoring import Scorer
from afinar.redact import redact_harness_text

try:
    import fcntl
except ImportError:  # Windows has no flock; two resumes of one folder are not detected there.
    fcntl = None  # type: ignore[assignment]  # Windows has no fcntl

CHECKPOINT_DIRNAME = "checkpoint"
# v2: saved runs record probed scripts whole, so a v1 run cannot be replayed.
CHECKPOINT_SCHEMA = "afinar.optimize.checkpoint/v2"
_MAX_INTERRUPTION_CHARS = 800
_LOCK_NAME = "lock"
_OWNED_FILE = re.compile(r"(state|rounds)\.json(\.tmp)?")
_OWNED_STEP = re.compile(r"(evaluate|propose)-[0-9a-f]{24}-\d+\.json(\.tmp)?")
_SECRET_FIELD = re.compile(r"(^|_)(api_key|key|token|secret)(_|$)")

T = TypeVar("T")


class _State(TypedDict):
    schema: str
    fingerprint: dict[str, object]
    finished: bool
    resumes: int
    interruptions: list[str]


def _jsonable(value: object) -> object:
    return dict(value) if isinstance(value, Mapping) else str(value)


def _write_json(path: Path, data: object) -> None:
    """Write atomically: a killed process leaves the old file or the new one."""
    partial = path.with_name(path.name + ".tmp")
    partial.unlink(missing_ok=True)
    # "x" refuses to follow a link left where the partial file goes.
    with open(partial, "x", encoding="utf-8") as handle:
        handle.write(json.dumps(data, indent=2, default=_jsonable) + "\n")
    os.replace(partial, path)


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise AfinarError(
            f"Checkpoint file is unreadable: {path}.",
            hint="Start again with a new --out folder.",
            exit_code=2,
        ) from exc


def _pack_digest(pack: Path) -> str:
    """Hash the skill and eval files and their permissions (history is excluded)."""
    digest = hashlib.sha256()
    with tempfile.TemporaryDirectory(prefix="afinar-opt-digest-") as tmp:
        copy = Path(tmp).resolve() / "pack"
        copy_pack_tree(pack, copy)
        for path in sorted(p for p in copy.rglob("*") if p.is_file()):
            mode = stat.S_IMODE(path.stat().st_mode)
            digest.update(f"{path.relative_to(copy).as_posix()}\0{mode:o}\0".encode())
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _cases_digest(records: Sequence[CaseRecord]) -> str:
    """Hash each case as loaded, including fixtures the pack copy leaves out."""
    rows = [
        [
            rec.id,
            rec.role,
            rec.case.model_dump(mode="json"),
            {name: hashlib.sha256(blob).hexdigest() for name, blob in rec.files.items()},
        ]
        for rec in records
    ]
    return hashlib.sha256(json.dumps(rows, sort_keys=True).encode("utf-8")).hexdigest()


def _harness_name(pref: str | None, llm: LLMConfig) -> str:
    wanted = pref or llm.harness_pref or "auto"
    try:
        return live_harness_or_error(wanted, llm).name
    except AfinarError:
        return wanted


def _settings_digest(cfg: OptimizeConfig) -> str:
    """Hash the resolved agent and judge settings, without secret values."""
    load_env(cfg.root)
    llm = get_llm_config(cfg.root)
    settings: dict[str, object] = {}
    for f in dataclasses.fields(llm):
        value = getattr(llm, f.name)
        # Which keys exist picks the auth mode and default model; their values do not.
        settings[f.name] = bool(value) if _SECRET_FIELD.search(f.name) else value
    # Harness switches such as AFINAR_CLAUDE_NATIVE_SKILLS are read straight from the env.
    for name, value in os.environ.items():
        if name.startswith((NEW_PREFIX, LEGACY_PREFIX)) and not name.endswith("_ROOT"):
            settings[name] = bool(value) if _SECRET_FIELD.search(name.lower()) else value
    settings["agent harness"] = _harness_name(cfg.harness, llm)
    settings["proposer harness"] = _harness_name(cfg.optimizer_harness or cfg.harness, llm)
    canonical = json.dumps(settings, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def run_fingerprint(cfg: OptimizeConfig, split: SplitResult) -> dict[str, object]:
    """Everything that must be unchanged for saved results to still apply."""
    return {
        "Afinar version": __version__,
        "pack files": _pack_digest(cfg.pack),
        "cases": _cases_digest([*split.train, *split.held_out]),
        "agent or judge settings": _settings_digest(cfg),
        "train split": [r.id for r in split.train],
        "held-out split": [r.id for r in split.held_out],
        "harness": cfg.harness,
        "model": cfg.model,
        "optimizer harness": cfg.optimizer_harness,
        "optimizer model": cfg.optimizer_model,
        "max rounds": cfg.max_rounds,
        "verify runs": cfg.verify_runs,
        "holdout": cfg.holdout,
        "seed": cfg.seed,
        "timeout": cfg.timeout,
        "no judge": cfg.no_judge,
        "sandbox": cfg.sandbox,
        "trap": list(cfg.trap),
        "guard": list(cfg.guard),
    }


def _lock(path: Path) -> TextIO:
    """Hold this output folder for the whole run."""
    # Held open for the whole run; Checkpoint.close releases it.
    handle = open(path / _LOCK_NAME, "a+", encoding="utf-8")  # noqa: SIM115
    if fcntl is None:
        return handle
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        raise AfinarError(
            "Another optimize run is using this --out folder.",
            hint="Wait for it to finish, or pick another --out.",
            exit_code=2,
        ) from None
    return handle


def _clear(path: Path) -> None:
    """Remove a finished checkpoint's own files. Anything else in the folder stops the run."""
    steps = path / "steps"
    has_steps = steps.is_dir() and not steps.is_symlink()
    top = [p for p in path.iterdir() if p.name != _LOCK_NAME and not (has_steps and p == steps)]
    saved = list(steps.iterdir()) if has_steps else []
    foreign = [p for p in top if not (p.is_file() and _OWNED_FILE.fullmatch(p.name))]
    foreign += [p for p in saved if not (p.is_file() and _OWNED_STEP.fullmatch(p.name))]
    if foreign:
        raise AfinarError(
            f"{path} holds files optimize did not write: {foreign[0].name}.",
            hint="Move them, or pick another --out.",
            exit_code=2,
        )
    for owned in [*top, *saved]:
        owned.unlink()


class Checkpoint:
    def __init__(self, path: Path, state: _State, lock: TextIO, pack: Path | None) -> None:
        self.path = path
        self._pack = pack
        self.replayed = 0
        self._state = state
        self._lock = lock
        self._seen: Counter[str] = Counter()

    @classmethod
    def open(
        cls,
        out: Path,
        fingerprint: Mapping[str, object],
        *,
        resume: bool,
        pack: Path | None = None,
    ) -> Checkpoint:
        path = out / CHECKPOINT_DIRNAME
        state_file = path / "state.json"
        if resume and not state_file.is_file():
            raise AfinarError(
                f"No checkpoint to resume in {out}.",
                hint="Pass the --out folder of the stopped run.",
                exit_code=2,
            )
        not_ours = AfinarError(
            f"{path} exists but is not an optimize checkpoint.",
            hint="Pick another --out folder.",
            exit_code=2,
        )
        if any(p.is_symlink() for p in (path, path / "steps", path / _LOCK_NAME)):
            raise AfinarError(
                f"{path} is or holds a symlink.",
                hint="Pick another --out folder.",
                exit_code=2,
            )
        if path.exists() and not path.is_dir():
            raise not_ours
        path.mkdir(parents=True, exist_ok=True)
        lock = _lock(path)
        try:
            state = cast(_State, _read_json(state_file)) if state_file.is_file() else None
            if state is not None and state.get("schema") != CHECKPOINT_SCHEMA:
                state = None
            if state is None and any(p.name != _LOCK_NAME for p in path.iterdir()):
                raise not_ours
            if resume:
                state = cls._check_resumable(out, state, fingerprint)
            else:
                if state is not None and not state["finished"]:
                    raise AfinarError(
                        f"{out} holds an unfinished optimize run.",
                        hint=f"Continue it with --resume {out}, or pick another --out.",
                        exit_code=2,
                    )
                _clear(path)
                state = _State(
                    schema=CHECKPOINT_SCHEMA,
                    fingerprint=dict(fingerprint),
                    finished=False,
                    resumes=0,
                    interruptions=[],
                )
            (path / "steps").mkdir(exist_ok=True)
            checkpoint = cls(path, state, lock, pack)
            checkpoint._save()
        except BaseException:
            lock.close()
            raise
        return checkpoint

    def close(self) -> None:
        self._lock.close()

    @staticmethod
    def _check_resumable(
        out: Path,
        state: _State | None,
        fingerprint: Mapping[str, object],
    ) -> _State:
        if state is None:
            raise AfinarError(
                f"No checkpoint to resume in {out}.",
                hint="Pass the --out folder of the stopped run.",
                exit_code=2,
            )
        if state["finished"]:
            raise AfinarError(
                f"That optimize run already finished: {out}.",
                hint="Read report.json there, or pick a new --out to run again.",
                exit_code=2,
            )
        saved = state["fingerprint"]
        changed = sorted(k for k in {*saved, *fingerprint} if saved.get(k) != fingerprint.get(k))
        if changed:
            raise AfinarError(
                f"Cannot resume: changed since the checkpoint: {', '.join(changed)}.",
                hint="Resume with the same pack, options and Afinar version, or use a new --out.",
                exit_code=2,
            )
        state["resumes"] += 1
        return state

    def _save(self) -> None:
        _write_json(self.path / "state.json", self._state)

    @property
    def saved_steps(self) -> int:
        return sum(1 for _ in (self.path / "steps").glob("*.json"))

    def step(
        self,
        kind: str,
        inputs: object,
        compute: Callable[[], T],
        encode: Callable[[T], object],
        decode: Callable[[Any], T],
        *,
        keep: Callable[[T], bool] = lambda _result: True,
    ) -> T:
        """Return the saved result for this call, or compute it and save it."""
        canonical = json.dumps(inputs, sort_keys=True, default=_jsonable)
        name = f"{kind}-{hashlib.sha256(canonical.encode('utf-8')).hexdigest()[:24]}"
        # Verification repeats are identical calls, so number them.
        self._seen[name] += 1
        saved = self.path / "steps" / f"{name}-{self._seen[name]}.json"
        if saved.is_file():
            self.replayed += 1
            return decode(_read_json(saved))
        result = compute()
        # Never save a result measured against a pack that changed underneath the run.
        if self._pack and _pack_digest(self._pack) != self._state["fingerprint"]["pack files"]:
            raise AfinarError("Source skill pack was modified during optimize.", exit_code=2)
        if keep(result):
            _write_json(saved, encode(result))
        return result

    def write_rounds(self, rounds: Sequence[RoundRecord]) -> None:
        _write_json(self.path / "rounds.json", [dataclasses.asdict(r) for r in rounds])

    def interrupted(self, exc: BaseException) -> None:
        message = getattr(exc, "message", None) or str(exc)
        hint = getattr(exc, "hint", None)
        text = f"{type(exc).__name__}: {message} {hint or ''}".strip()
        self._state["interruptions"].append(redact_harness_text(text)[:_MAX_INTERRUPTION_CHARS])
        self._save()

    def finish(self) -> None:
        self._state["finished"] = True
        self._save()

    def resume_summary(self) -> dict[str, object] | None:
        if not self._state["resumes"]:
            return None
        return {
            "times": self._state["resumes"],
            "replayed_steps": self.replayed,
            "interruptions": list(self._state["interruptions"]),
        }

    def resume_warning(self) -> str | None:
        if not self._state["resumes"]:
            return None
        causes = "; ".join(self._state["interruptions"]) or "the process stopped without a record"
        return (
            f"This run was resumed {self._state['resumes']} time(s) and reused "
            f"{self.replayed} saved step(s). Stopped by: {causes}"
        )


def _encode_run(run: SuiteEvalRun) -> object:
    data = {f.name: getattr(run, f.name) for f in dataclasses.fields(run)}
    data["outcomes"] = [dataclasses.asdict(o) for o in run.outcomes]
    return data


def _decode_run(data: Any) -> SuiteEvalRun:
    outcomes = tuple(
        CaseOutcome(
            **{
                **o,
                "failures": tuple(o["failures"]),
                "judge_reasons": tuple(o["judge_reasons"]),
                "outputs": tuple(o["outputs"]),
            }
        )
        for o in data["outcomes"]
    )
    return SuiteEvalRun(**{**data, "outcomes": outcomes})


class CheckpointScorer:
    def __init__(self, inner: Scorer, checkpoint: Checkpoint) -> None:
        self.inner = inner
        self.checkpoint = checkpoint

    def evaluate(
        self,
        candidate_files: Mapping[str, str],
        *,
        case_ids: Sequence[str] | None = None,
        arm: str | None = None,
    ) -> SuiteEvalRun:
        ids = None if case_ids is None else list(case_ids)
        return self.checkpoint.step(
            "evaluate",
            [dict(candidate_files), ids, arm],
            lambda: self.inner.evaluate(candidate_files, case_ids=case_ids, arm=arm),
            _encode_run,
            _decode_run,
            # A baseline with no results stops the run, so run it again on resume. Any later
            # result, errored or not, was used by the loop and must not be retried.
            keep=lambda run: (
                self.checkpoint.saved_steps > 0 or not (run.error and not run.outcomes)
            ),
        )


def checkpointed_propose(checkpoint: Checkpoint, agent: OptimizerAgent, **kwargs: Any) -> Proposal:
    inputs = [
        kwargs["round_no"],
        dict(kwargs["base_files"]),
        [dataclasses.asdict(o) for o in kwargs["failures"]],
        kwargs["feedback"],
    ]
    return checkpoint.step(
        "propose",
        inputs,
        lambda: propose(agent, **kwargs),
        dataclasses.asdict,
        lambda data: Proposal(**data),
    )
