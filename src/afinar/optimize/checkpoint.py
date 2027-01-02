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
import shutil
import tempfile
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, TypeVar

from afinar import __version__
from afinar.errors import AfinarError
from afinar.optimize.editable import copy_pack_tree
from afinar.optimize.models import (
    CaseOutcome,
    OptimizeConfig,
    RoundRecord,
    SplitResult,
    SuiteEvalRun,
)
from afinar.optimize.proposer import OptimizerAgent, Proposal, propose
from afinar.optimize.scoring import Scorer
from afinar.redact import redact_harness_text

CHECKPOINT_DIRNAME = "checkpoint"
CHECKPOINT_SCHEMA = "afinar.optimize.checkpoint/v1"
_MAX_INTERRUPTION_CHARS = 800

T = TypeVar("T")


def _jsonable(value: object) -> object:
    return dict(value) if isinstance(value, Mapping) else str(value)


def _write_json(path: Path, data: object) -> None:
    """Write atomically: a killed process leaves the old file or the new one."""
    partial = path.with_name(path.name + ".tmp")
    partial.write_text(json.dumps(data, indent=2, default=_jsonable) + "\n", encoding="utf-8")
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
    """Hash the files candidates and cases can see (history, dot-dirs and .env excluded)."""
    digest = hashlib.sha256()
    with tempfile.TemporaryDirectory(prefix="afinar-opt-digest-") as tmp:
        copy = Path(tmp).resolve() / "pack"
        copy_pack_tree(pack, copy)
        for path in sorted(p for p in copy.rglob("*") if p.is_file()):
            digest.update(path.relative_to(copy).as_posix().encode("utf-8") + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def run_fingerprint(cfg: OptimizeConfig, split: SplitResult) -> dict[str, object]:
    """Everything that must be unchanged for saved results to still apply."""
    return {
        "Afinar version": __version__,
        "pack files": _pack_digest(cfg.pack),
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


class Checkpoint:
    def __init__(self, path: Path, state: dict[str, Any]) -> None:
        self.path = path
        self.replayed = 0
        self._state = state
        self._seen: Counter[str] = Counter()

    @classmethod
    def open(cls, out: Path, fingerprint: Mapping[str, object], *, resume: bool) -> Checkpoint:
        path = out / CHECKPOINT_DIRNAME
        state_file = path / "state.json"
        state = _read_json(state_file) if state_file.is_file() else None
        if state is not None and state.get("schema") != CHECKPOINT_SCHEMA:
            state = None
        if state is None and path.exists() and any(path.iterdir()):
            raise AfinarError(
                f"{path} exists but is not an optimize checkpoint.",
                hint="Pick another --out folder.",
                exit_code=2,
            )
        if resume:
            state = cls._check_resumable(out, state, fingerprint)
        else:
            if state is not None and not state["finished"]:
                raise AfinarError(
                    f"{out} holds an unfinished optimize run.",
                    hint=f"Continue it with --resume {out}, or pick another --out.",
                    exit_code=2,
                )
            if path.exists():
                shutil.rmtree(path)
            state = {
                "schema": CHECKPOINT_SCHEMA,
                "fingerprint": dict(fingerprint),
                "finished": False,
                "resumes": 0,
                "interruptions": [],
            }
        (path / "steps").mkdir(parents=True, exist_ok=True)
        checkpoint = cls(path, state)
        checkpoint._save()
        return checkpoint

    @staticmethod
    def _check_resumable(
        out: Path,
        state: dict[str, Any] | None,
        fingerprint: Mapping[str, object],
    ) -> dict[str, Any]:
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
            # A check that produced no results is not a finished step.
            keep=lambda run: not (run.error and not run.outcomes),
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
