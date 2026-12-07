"""Human-readable reports for CLI and GitHub Actions.

Re-export shim. Code lives in the submodules listed below. Patching a name on this
shim does not affect code inside the package; patch the submodule that defines it.
"""

from __future__ import annotations

from afinar.report.dicts import _advice_to_dict as _advice_to_dict
from afinar.report.dicts import _progress_task_to_dict as _progress_task_to_dict
from afinar.report.dicts import _task_status as _task_status
from afinar.report.dicts import _task_to_dict as _task_to_dict
from afinar.report.dicts import hydrate_report_spans as hydrate_report_spans
from afinar.report.dicts import progress_to_dict as progress_to_dict
from afinar.report.dicts import report_to_dict as report_to_dict
from afinar.report.formatting import _cost_line as _cost_line
from afinar.report.formatting import format_cli as format_cli
from afinar.report.formatting import format_github as format_github
from afinar.report.lines import _GENERIC_FAILS as _GENERIC_FAILS
from afinar.report.lines import _cell_answer as _cell_answer
from afinar.report.lines import _check_source as _check_source
from afinar.report.lines import _extra_source_lines as _extra_source_lines
from afinar.report.lines import _named_builtin_fail as _named_builtin_fail
from afinar.report.lines import _source_label as _source_label
from afinar.report.lines import _task_check_answers as _task_check_answers
from afinar.report.lines import _task_fail_line as _task_fail_line
from afinar.report.lines import _task_happened as _task_happened
from afinar.report.lines import _task_warnings as _task_warnings
from afinar.report.scoring import _has_choice_answers as _has_choice_answers
from afinar.report.scoring import _judge_stamp as _judge_stamp
from afinar.report.scoring import _report_gate as _report_gate
from afinar.report.scoring import _scoring_endpoint as _scoring_endpoint
from afinar.report.scoring import scored_by_line as scored_by_line
