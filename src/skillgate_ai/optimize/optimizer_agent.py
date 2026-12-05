from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from skillgate_ai.optimize.config import RoleSpec
from skillgate_ai.optimize.layout import OptimizeLayout, guard_cli_turn
from skillgate_ai.sandbox import LocalSandbox


class OptimizerAgent(Protocol):
    def turn(self, prompt: str) -> tuple[str, str]: ...


class CliOptimizerAgent:
    def __init__(
        self,
        spec: RoleSpec,
        layout: OptimizeLayout,
        *,
        bin_path: str,
        timeout_sec: int = 600,
        runner: Callable[[list[str], float], tuple[int, str, str]] | None = None,
    ) -> None:
        self.spec = spec
        self.layout = layout
        self.bin_path = bin_path
        self.timeout_sec = timeout_sec
        self.runner = runner

    def argv(self, prompt: str) -> list[str]:
        if self.spec.cli == "cursor-agent":
            return [
                self.bin_path,
                "-p",
                "--mode",
                "ask",
                "--trust",
                "--sandbox",
                "enabled",
                "--workspace",
                str(self.layout.agent_ws),
                "--output-format",
                "stream-json",
                "--model",
                self.spec.model,
                prompt,
            ]
        return [
            "claude",
            "-p",
            "--model",
            self.spec.model,
            "--output-format",
            "json",
            prompt,
        ]

    def turn(self, prompt: str) -> tuple[str, str]:
        argv = self.argv(prompt)
        if self.runner is not None:
            code, out, err = self.runner(argv, float(self.timeout_sec))
            del code
            raw = out + err
            guard_cli_turn(
                self.spec.cli or "claude",
                raw,
                self.layout.agent_ws,
                self.layout,
                escape_role="optimizer",
            )
            return out, raw
        sandbox = LocalSandbox(
            self.layout.agent_ws,
            protected_roots=self.layout.protected,
        )
        proc = sandbox.run(argv, timeout=self.timeout_sec)
        out, err = proc.stdout, proc.stderr
        raw = out + err
        guard_cli_turn(
            self.spec.cli or "claude",
            raw,
            self.layout.agent_ws,
            self.layout,
            escape_role="optimizer",
        )
        return out, raw
