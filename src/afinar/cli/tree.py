"""Register Typer commands in a fixed order (CLI surface contract)."""

from __future__ import annotations

from afinar.cli.base import (
    _KEY_ENV_HELP,
    app,
    case_app,
    checks_app,
    examples_app,
    judge_app,
    judge_provider_app,
    keys_app,
)
from afinar.cli.cmd_agents import doctor, ingest, login, version
from afinar.cli.cmd_case import case_add_cmd
from afinar.cli.cmd_compare import register_compare_commands
from afinar.cli.cmd_delta import delta_cmd
from afinar.cli.cmd_deploy import connect, deploy, helper, list_assets, sync
from afinar.cli.cmd_filing import filing_ready_cmd
from afinar.cli.cmd_gate import check_pack, run_suite
from afinar.cli.cmd_judge import (
    checks_show_cmd,
    judge_add_question_cmd,
    judge_reset,
    judge_show,
)
from afinar.cli.cmd_judge_provider import (
    judge_provider_set,
    judge_provider_show,
    judge_provider_test,
    judge_test,
)
from afinar.cli.cmd_keys import keys_clear, keys_list, keys_set
from afinar.cli.cmd_lint import lint_cmd
from afinar.cli.cmd_mcp import mcp_cmd
from afinar.cli.cmd_optimize import optimize_cmd
from afinar.cli.cmd_scaffold import (
    example_cmd,
    examples_install_cmd,
    examples_list_cmd,
    examples_show_cmd,
    init_cmd,
    new_cmd,
)
from afinar.cli.cmd_traces import register_traces_commands
from afinar.cli.cmd_try import try_cmd
from afinar.cli.cmd_ui import ui_cmd
from afinar.cli.cmd_verdict import register_verdict_commands
from afinar.cli.pack_commands import register_pack_commands


def register_all() -> None:
    app.command()(version)
    app.command()(login)
    app.command()(doctor)
    app.command()(ingest)
    app.command("check")(check_pack)
    app.command("delta")(delta_cmd)
    app.command("try")(try_cmd)
    app.command("run")(run_suite)
    app.command()(deploy)
    app.command()(sync)
    app.command()(connect)
    app.command()(helper)
    app.command("list")(list_assets)
    keys_app.command("set")(keys_set)
    keys_app.command("clear")(keys_clear)
    keys_app.command("list")(keys_list)
    app.command("init")(init_cmd)
    app.command("new")(new_cmd)
    app.command("example")(example_cmd)
    examples_app.command("list")(examples_list_cmd)
    examples_app.command("install")(examples_install_cmd)
    examples_app.command("show")(examples_show_cmd)
    checks_app.command("show")(checks_show_cmd)
    judge_app.command("show")(judge_show)
    judge_app.command("reset")(judge_reset)
    judge_app.command("add-question")(judge_add_question_cmd)
    case_app.command("add")(case_add_cmd)
    judge_provider_app.command("show")(judge_provider_show)
    judge_provider_app.command("set")(judge_provider_set)
    judge_app.command("test")(judge_test)
    judge_provider_app.command("test")(judge_provider_test)
    app.command("ui")(ui_cmd)
    app.command("mcp")(mcp_cmd)
    app.command("lint")(lint_cmd)
    register_pack_commands(app, case_app, judge_app)
    register_compare_commands(app, key_env_help=_KEY_ENV_HELP)
    register_verdict_commands(app)
    app.command("filing-ready")(filing_ready_cmd)
    app.command("optimize")(optimize_cmd)
    register_traces_commands(app)
