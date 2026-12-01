from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from skillgate_ai.baseline import BaselineArm, BaselineComparison
from skillgate_ai.cli.tree import app

runner = CliRunner()


def test_check_baseline_prints_no_agent_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    root = Path(__file__).resolve().parents[1]
    pack = root / "skills" / "pdf"

    def _no_agent(_pack, **_kwargs):
        return BaselineComparison(
            pack=_pack,
            arms=[BaselineArm("none", "no skill", None, "none")],
            rows=[],
            exit_code=2,
            regression=False,
            activation_pct=0.0,
            message=(
                "No agent is available to run checks.\n\n"
                "Checked agent CLIs:\n  Editor agent: not installed"
            ),
        )

    monkeypatch.setattr("skillgate_ai.baseline.run_baseline_comparison", _no_agent)
    result = runner.invoke(app, ["check", str(pack), "--baseline"])
    assert result.exit_code == 2
    assert "Checked agent CLIs" in result.stdout
