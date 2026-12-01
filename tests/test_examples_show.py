from __future__ import annotations

from typer.testing import CliRunner

from skillgate_ai.cli.base import app


def test_examples_show_credit_guard_recorded() -> None:
    runner = CliRunner()
    result = runner.invoke(app, ["examples", "show", "credit-guard"])
    out = result.stdout
    assert result.exit_code == 0, out
    assert "no-false-credit-promise" in out
    assert "no skill" in out
    assert "skill (fixed)" in out or "skill (broken)" in out
