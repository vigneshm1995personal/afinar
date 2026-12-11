# CHOE-69 Bug 1: workspace guard

Implementation spec for **PR 1 of 3** in CHOE-69 (build order: **guard → judge → try**). Branch from `main` (verified at `ddf6861`). Builder: Composer 2.5. Reviewer: Grok 4.6 high.

> **Do NOT merge this PR.** Open it, get CI green, and stop. Merging needs Vignesh's explicit approval.

Every path, function, and constant below was checked against `main` at `ddf6861`. If a name here does not match the code, **stop and report it**. Do not guess, and do not create a look-alike.

---

## 0. Problem (from brief)

On Troy's dec9b runs (awesome-copilot `aws-well-architected-review`, `azure-well-architected-review`, ECC `verification-loop`), the agent only probed `/usr/bin/az`, `~/.azure`, `/opt`, and the workspace's parent directory. The guard voided the runs anyway (`WorkspaceEscapeError`, exit 2, "cannot run").

Root cause in the code: `afinar.workspace_guard.is_escape()` returns `True` for **any** resolved path outside the workspace that is not under an allowed scratch root. It does not care whether the access was a read or a write, or what kind of path it was. `find_workspace_escapes()` collects every such path, and `raise_if_workspace_escaped()` raises on any hit.

## 1. Target behavior

Each path access gets a **kind** (`"read"` or `"write"`). Then each access is put in one bucket: **ignore**, **logged**, **warned**, or **void**. A run is voided (raise `WorkspaceEscapeError`) only when the void bucket is non-empty.

### 1.1 Classification order (first match wins), in `classify_access()`

| # | Condition | Bucket |
|---|-----------|--------|
| 1 | `not is_escape(resolved, scope)` (inside workspace, `DEVICE_ALLOW`, `/dev/fd/*`, allowed scratch, scratch root itself) | **ignore** |
| 2 | `kind == "write"` | **void** (brief (a): write outside workspace) |
| 3 | `is_private_user_path(resolved, home=home)` | **void** (brief (b): private user file) |
| 4 | `is_cloud_config_path(resolved, home=home)` (`~/.aws`, `~/.azure`) | **warned** |
| 5 | `resolved == os.path.realpath(os.path.dirname(scope.workspace))` (workspace parent dir itself) | **logged** |
| 6 | `is_integrity_path(resolved, scope)` (inside a protected root, or inside another `WORKSPACE_PREFIX` workspace under a scratch root) | **void** (see "Brief vs code" §B1; keeps the anti-cheat guarantee) |
| 7 | anything else (system dirs such as `/usr`, `/opt`, `/etc`, `/bin`, binaries, PATH probes, other folders) | **logged** |

Per resolved path, the final bucket is the **most severe** of all its accesses: `void > warned > logged > ignore`. A path that ends up void must not also appear in `logged` or `warned`. A path that ends up warned must not also appear in `logged`.

### 1.2 Private user files (rule 3): the exact list

The code had no existing list (grep for `.ssh`, `gnupg`, `Keychains`, `.netrc`, `credentials` under `src/` returns nothing relevant), so this spec defines it. Paths are relative to `home = os.path.realpath(os.environ.get("HOME") or str(Path.home()))`, except where marked absolute. A match is `_within(resolved, root)`, so prefix boundaries are respected (`~/.sshx` is **not** a match).

Directory roots, relative to home:

```
.ssh
.gnupg
.password-store
.netrc
.git-credentials
.npmrc
.pypirc
.docker
.kube
.config/gcloud
.config/gh
.config/op
.local/share/keyrings
.terraform.d/credentials.tfrc.json
.mozilla
.config/google-chrome
.config/chromium
.config/BraveSoftware
Library/Keychains
Library/Cookies
Library/Safari
Library/Application Support/Google/Chrome
Library/Application Support/Firefox
Library/Application Support/BraveSoftware
Library/Application Support/Microsoft Edge
.afinar/keys
.skillgate/keys            (build this from afinar.compat_paths.LEGACY_PROJECT_DIRNAME — do NOT write the literal "skillgate", see §7)
```

Absolute roots:

```
/Library/Keychains
```

`.env` files: the resolved path's basename is `.env`, or starts with `.env.`, **and** is not one of `{".env.example", ".env.sample", ".env.template", ".env.dist"}`. This applies anywhere outside the workspace. (Rule 1 already ignores files inside the workspace.)

Build the `.afinar` / `.skillgate` names from `afinar.compat_paths.NEW_PROJECT_DIRNAME` and `LEGACY_PROJECT_DIRNAME` (both exist in `src/afinar/compat_paths.py:9-10`), joined with `"keys"`.

### 1.3 Cloud config (rule 4)

`CLOUD_CONFIG_DIRS = (".aws", ".azure")`, relative to `home`. A match is `_within(resolved, os.path.join(home, d))`. **Reads** there are warned. **Writes** there were already voided by rule 2.

### 1.4 Integrity reads (rule 6)

This is the current `is_escape` logic, split out:

- `_within(resolved, prot)` for any `prot in scope.protected` → True, or
- `resolved` is under a scratch root, its first relative component starts with `WORKSPACE_PREFIX` (`afinar.sandbox.WORKSPACE_PREFIX`), and `resolved` is not inside `scope.workspace` → True.
- Otherwise False.

---

## 2. Files to change (exact)

| File | Current lines | Change |
|------|---------------|--------|
| `src/afinar/workspace_guard_policy.py` | **new** | Pure policy: kinds, buckets, private/cloud lists, `classify_access`, `WorkspaceAccessLog` TypedDict, `display_path` |
| `src/afinar/workspace_guard.py` | 393 | `PathAccess.kind`; shell write classification; `is_integrity_path`; `GuardOutcome`; `evaluate_workspace_access`; `find_workspace_escapes` / `raise_if_workspace_escaped` / `guard_harness_run` return the access log |
| `src/afinar/workspace_guard_transcript.py` | 381 | Pass `kind` everywhere a `PathAccess` is built |
| `src/afinar/harness/base.py` | — | `HarnessResult.workspace_access` field |
| `src/afinar/engine/models.py` | 137 | `TaskReport.workspace_access` field |
| `src/afinar/engine/task.py` | **597** | **Exactly one added line** in `_build_task_report` (600-line cap, see §6) |
| `src/afinar/report/dicts.py` | 197 | `_task_to_dict` emits `workspace_access` when present |
| `src/afinar/report/lines.py` | 223 | New `_workspace_access_lines(task)` |
| `src/afinar/report/formatting.py` | 165 | `format_cli` and `format_github` render logged/warned |
| `src/afinar/cli/history_format.py` | 134 | `_print_history_rows` suffix and `_print_history_run` per-task lines |
| `tests/test_workspace_guard.py` | 581 | Update 3 assertions (§5.1) and add new tests (§5.2) |
| `tests/test_workspace_guard_policy.py` | **new** | Policy unit tests (§5.3) |
| `tests/test_engine.py` | — | 2 new tests (§5.4) |
| `tests/test_report.py` | — | 3 new tests (§5.5) |
| `tests/test_cli_history_format.py` | — | 2 new tests (§5.6) |
| `CHANGELOG.md` | — | One bullet under `## Unreleased` |

Nothing else changes.

---

## 3. Implementation order (do the steps in this order; run the listed tests after each)

### Step 1: `src/afinar/workspace_guard_policy.py` (new, stdlib + `afinar.compat_paths` only)

Module docstring: `"""Which out-of-workspace accesses void a run, warn, or are only logged."""`

Contents (names are exact):

```python
AccessKind = Literal["read", "write"]
AccessBucket = Literal["ignore", "logged", "warned", "void"]
BUCKET_RANK: dict[str, int] = {"ignore": 0, "logged": 1, "warned": 2, "void": 3}
ACCESS_PATHS_SHOWN = 50

class WorkspaceAccessLog(TypedDict):
    logged: list[str]        # display paths (home -> "~"), first ACCESS_PATHS_SHOWN
    warned: list[str]        # display paths, first ACCESS_PATHS_SHOWN
    logged_count: int        # total distinct logged paths
    warned_count: int        # total distinct warned paths

PRIVATE_HOME_ROOTS: tuple[str, ...]      # §1.2 list, relative, excluding the two keys dirs
PRIVATE_ABS_ROOTS: tuple[str, ...] = ("/Library/Keychains",)
ENV_TEMPLATE_NAMES: frozenset[str] = frozenset({".env.example", ".env.sample", ".env.template", ".env.dist"})
CLOUD_CONFIG_DIRS: tuple[str, ...] = (".aws", ".azure")

def home_real() -> str
def private_user_roots(home: str) -> tuple[str, ...]          # abs realpaths: home roots + keys dirs + PRIVATE_ABS_ROOTS
def is_private_user_path(resolved: str, *, home: str) -> bool
def is_cloud_config_path(resolved: str, *, home: str) -> bool
def display_path(resolved: str, *, home: str) -> str          # "~" or "~/rest" when under home, else unchanged
def access_log(logged: Sequence[str], warned: Sequence[str], *, home: str) -> WorkspaceAccessLog | None   # None when both empty
```

- Use a module-local `_within(path, root)` copied from the semantics of `workspace_guard._within` (`normcase` + `realpath` + `commonpath`, catching `(ValueError, OSError)` → False). **Do not import from `afinar.workspace_guard`**, because that would make an import cycle (`workspace_guard` imports this module).
- `display_path` uses `os.path.realpath(resolved)` against `home` with `_within`, then returns `"~"` or `"~/" + relpath`.
- No `dict[str, Any]`. No `except Exception`. Annotate `BUCKET_RANK` as `dict[str, int]`.
- The policy module must **not** contain the string `skillgate` (the rename ratchet `tests/test_rename_allowlist.py` would fail).

`classify_access` does **not** live here. It needs `is_escape` and `is_integrity_path`, so it lives in `workspace_guard.py` (Step 2).

Run: `pytest -q tests/test_workspace_guard_policy.py` (write §5.3 tests in this step, TDD).

### Step 2: `src/afinar/workspace_guard.py`

1. Import: `from afinar.workspace_guard_policy import BUCKET_RANK, AccessBucket, AccessKind, WorkspaceAccessLog, access_log, home_real, is_cloud_config_path, is_private_user_path`.
2. `PathAccess`: add a trailing field `kind: AccessKind = "read"`. Keep it frozen.
3. New constants next to `_SHELL_TOOLS`:
   ```python
   _WRITE_FILE_TOOLS = frozenset({"write", "edit", "multiedit", "notebookedit", "delete", "strreplace", "searchreplace", "applypatch", "editnotebook"})
   _READ_FILE_TOOLS = frozenset({"read", "readfile", "readlints", "view", "skill"})
   _SHELL_WRITE_ALL = frozenset({"mv", "rm", "rmdir", "mkdir", "touch", "tee", "chmod", "chown", "chgrp", "truncate", "unlink", "shred"})
   _SHELL_WRITE_LAST = frozenset({"cp", "install", "rsync", "scp", "ln"})
   _SHELL_INPLACE = frozenset({"sed", "perl"})
   _CMD_PREFIXES = frozenset({"sudo", "nohup", "time", "exec"})
   _WRITE_REDIRECTS = frozenset({">", ">>", ">&", "&>"})
   _FALLBACK_WRITE = re.compile(r">|\b(?:rm|mv|cp|tee|touch|mkdir|dd|truncate|install|ln|chmod|chown)\b")
   ```
4. `shell_path_args(command, *, cwd, scope)` now returns `list[tuple[str, str, AccessKind]]` (raw, resolved, kind). In the `except ValueError` fallback, every match gets kind `"write"` if `_FALLBACK_WRITE.search(command or "")`, else `"read"`.
5. `_shell_segment(...)` returns `tuple[list[tuple[str, str, AccessKind]], str]`. Rules:
   - After computing `prog` and `idx = 1`: `while prog in _CMD_PREFIXES and idx < len(tokens) and not tokens[idx].startswith("-"): prog = Path(tokens[idx]).name.lower(); idx += 1`.
   - The shell-wrapper `-c` unwrap (`_SHELL_WRAPPERS`) stays as is and passes the nested kinds through.
   - `cd` arg → `"read"`.
   - Redirects: replace the `redirect: bool` flag with `redirect_kind: AccessKind | None`. The target after `<` is `"read"`. The target after a token in `_WRITE_REDIRECTS` is `"write"`. Keep the existing digit / `&N` skip.
   - `--opt=value` values → `"read"`.
   - `dd`: a token starting with `of=` → resolve the text after `=` as `"write"`. A token starting with `if=` → resolve the text after `=` as `"read"`.
   - Positional (non-option, non-redirect) args are collected in order as `(raw, resolved)` and then get a kind:
     - `prog in _SHELL_WRITE_ALL` → all `"write"`
     - `prog in _SHELL_WRITE_LAST` → last positional `"write"`, the rest `"read"`
     - `prog in _SHELL_INPLACE` and any token in `tokens[1:]` is `"-i"`, starts with `"-i"`, or is `"--in-place"` → all `"write"`
     - `prog == "find"` and `"-delete" in tokens` → all `"write"`
     - else → all `"read"`
6. New `is_integrity_path(resolved: str, scope: WorkspaceScope) -> bool` (§1.4). **Do not change `is_escape`**: same signature, same results.
7. New `classify_access(access: PathAccess, scope: WorkspaceScope, *, home: str) -> AccessBucket`, implementing the §1.1 table exactly in that order.
8. New:
   ```python
   @dataclass(frozen=True)
   class GuardOutcome:
       void: tuple[str, ...]      # absolute realpaths, first-seen order (same format as today's escapes)
       logged: tuple[str, ...]    # absolute realpaths, first-seen order
       warned: tuple[str, ...]    # absolute realpaths, first-seen order

   def evaluate_workspace_access(stdout, workspace, *, protected_roots, aliases=(), scratch_roots=None) -> GuardOutcome
   ```
   This builds `scope_for(...)`, iterates `tool_path_accesses(stdout, scope)` (keep the local import), classifies each access, keeps the max-rank bucket per resolved path (`BUCKET_RANK`), and drops `ignore`. Each tuple is ordered by the first time that path was seen.
9. `find_workspace_escapes(...)`: **same signature**, returns `list(evaluate_workspace_access(...).void)`.
10. `raise_if_workspace_escaped(...)`: same parameters, return type becomes `WorkspaceAccessLog | None`.
    - Unguarded harness → `return None` (same early return).
    - Compute the outcome. If `outcome.void` → `raise WorkspaceEscapeError(list(outcome.void))`. The message, hint, and exit code stay exactly the same (`errors.py` is untouched).
    - Else `return access_log(outcome.logged, outcome.warned, home=home_real())`.
11. `guard_harness_run(...)`: return type `WorkspaceAccessLog | None`. Store the log on the result:
    ```python
    log = raise_if_workspace_escaped(...)
    from afinar.harness.base import HarnessResult
    if isinstance(result, HarnessResult):
        result.workspace_access = log
    return log
    ```
    (A local import avoids load-order coupling. The `isinstance` keeps `MagicMock` results in tests safe.)

Keep `workspace_guard.py` ≤ 600 lines. Budget: about +120 lines puts it near 515. If it would pass 560, move `classify_access` and `is_integrity_path` into `workspace_guard_policy.py` **only if** you can do it without importing `afinar.workspace_guard` there. Otherwise trim.

### Step 3: `src/afinar/workspace_guard_transcript.py`

- `_record_path(..., kind: AccessKind = "read")` → `PathAccess(tool=tool, raw=raw, resolved=resolved, kind=kind)`.
- `_file_arg_paths(..., kind: AccessKind = "read")` → passes `kind` through.
- `_claude_tool_use_block`: split the current `{"read", "write", "edit", "multiedit", "notebookedit"}` branch. `name == "read"` → `"read"`. `name in {"write", "edit", "multiedit", "notebookedit"}` → `"write"`. Bash → use the kind from the `shell_path_args` triple.
- `tool_path_accesses`, cursor `tool_call` branch:
  - Shell: unpack triples `(raw, resolved, kind)` from both `_parse_executable_commands` and `shell_path_args`.
  - The final `else:` branch (`_file_arg_paths`): kind is `"read"` if `tool in _READ_FILE_TOOLS`, `"write"` if `tool in _WRITE_FILE_TOOLS`, and **`"write"` for any other unknown tool** (conservative: unknown tools voided before this change and still do).
  - glob / grep / ls / results walk (`_walk_tool_results`) → `"read"`.
- `_parse_executable_commands`: returns triples. `cd` → `"read"`. `executableCommands` → pass through the kinds from `shell_path_args`. Every `parsingResult.redirects[].targetText` → `"write"` (the code cannot tell `<` from `>` there; conservative).
- Claude `user` / `tool_result` path lines → `"read"`.
- Codex `command_execution` → triples from `shell_path_args`. Codex `file_change` → `"write"`.
- Import `_READ_FILE_TOOLS` and `_WRITE_FILE_TOOLS` from `afinar.workspace_guard` (same style as the existing underscore imports). Import `AccessKind` from `afinar.workspace_guard_policy`.

Run: `pytest -q tests/test_workspace_guard.py` (with the §5.1 edits and §5.2 new tests).

### Step 4: carry the log to the report

1. `src/afinar/harness/base.py`, `HarnessResult`: add the last field `workspace_access: WorkspaceAccessLog | None = None`, with `from afinar.workspace_guard_policy import WorkspaceAccessLog` under `if TYPE_CHECKING:` (add `TYPE_CHECKING` to the existing `typing` import).
2. `src/afinar/engine/models.py`, `TaskReport`: add the last field `workspace_access: WorkspaceAccessLog | None = None` (same `TYPE_CHECKING` import). **Do not** add it to `TaskProgress`.
3. `src/afinar/engine/task.py`, `_build_task_report`: add **one line** `workspace_access=result.workspace_access,` inside the `TaskReport(...)` call, after `review=review,`. **No other edits to `task.py`.** Do not touch the `guard_harness_run(...)` call on line 435. The file goes from 597 to 598 lines.
4. `src/afinar/report/dicts.py`, `_task_to_dict`: change `return { ... }` to `payload = { ... }`, then `if task.workspace_access: payload["workspace_access"] = dict(task.workspace_access)`, then `return payload`. **Omit the key when there is no log**, so existing golden/report payloads stay byte-identical. `_progress_task_to_dict` stays unchanged.

History needs no new code: `append_eval` already stores `report=report_to_dict(...)`, so `report.tasks[].workspace_access` lands in the history row automatically. Do **not** edit `src/afinar/history.py`.

### Step 5: render it (report and history)

1. `src/afinar/report/lines.py`: add
   ```python
   def _workspace_access_lines(task: TaskReport) -> list[str]
   ```
   - It returns `[]` when `task.workspace_access` is falsy.
   - Warned: one line per path, `f"warning: read cloud credentials folder {p}"`, followed by `f"warning: … and {warned_count - len(warned)} more"` if truncated.
   - Logged (only if `logged_count > 0`): one line, `f"logged: {logged_count} read(s) outside the workspace (did not void the run): {', '.join(logged[:3])}"`, plus `" …"` when `logged_count > 3`.
2. `src/afinar/report/formatting.py`, `format_cli`: inside the task loop, compute `access = _workspace_access_lines(task)` at the top of each iteration. Emit `f"       {item}"` for each item directly after the status line in **all four** branches (REVIEW, PASS, NOT SCORED, FAIL), before the existing extra/advice lines.
3. `format_github`: after the task table (before `failed = report.failed_tasks`), if any task has a non-empty `_workspace_access_lines(task)`, append `["", "### Workspace access (logged, did not void the run)", ""]` followed by `f"- `{task.task_id}`: {item}"` for each item.
4. `src/afinar/cli/history_format.py`:
   - New `_access_suffix(report: Mapping[str, object]) -> str`. It walks `report.get("tasks")` (list of dicts) and returns `"  warned"` if any task's `workspace_access.warned_count > 0`, else `"  logged"` if any `logged_count > 0`, else `""`. Use `isinstance` narrowing. **No `dict[str, Any]`, no `Any`-typed new annotations.** Import `Mapping` from `collections.abc`.
   - `_print_history_rows`: append `_access_suffix(report)` to the printed line, after `{tryout_suffix}`.
   - `_print_history_run`: after each task's `console.print(f"  {tid}  {mark}{reason}")`, print `f"    warned: {p}"` for each warned path and, if `logged_count > 0`, `f"    logged: {logged_count} outside read(s)"`.

Run: `pytest -q tests/test_report.py tests/test_cli_history_format.py tests/test_engine.py tests/test_check_cli.py`.

### Step 6: CHANGELOG and full gate

`CHANGELOG.md` under `## Unreleased`, one bullet:
`- Workspace guard: only writes outside the workspace, reads of private user files (SSH/GPG keys, keychains, browser profiles, credential stores, .env), and reads of protected pack/suite folders void a run. Tool lookups and system-folder or workspace-parent listings are logged; reads of ~/.aws and ~/.azure are a warning. Both show on the task in the report and history (CHOE-69).`

Then run the full local gate (§8).

---

## 4. CLI flags

**None.** No new flags, no new env vars, no config keys. `afinar check` exit codes stay the same: 0 / 1, and 2 on void.

---

## 5. Tests

All new tests are pytest functions with exactly these names. Paths that the guard compares are `os.path.realpath(...)`. Tests that set `HOME` use `monkeypatch.setenv("HOME", str(home))` with `home = tmp_path / "home"`, plus `scratch_roots=()` where `tmp_path` could fall under `/tmp`.

Add one helper to `tests/test_workspace_guard.py`:
```python
def _outcome(stdout, ws, protected, *, aliases=(), scratch_roots=()) -> GuardOutcome:
    return evaluate_workspace_access(stdout, ws, protected_roots=protected, aliases=aliases, scratch_roots=scratch_roots)
```
and import `GuardOutcome` and `evaluate_workspace_access` from `afinar.workspace_guard`.

### 5.1 Existing tests in `tests/test_workspace_guard.py`: required edits (only these three)

| Test | Why it changes | New assertion |
|------|----------------|---------------|
| `test_shell_cd_then_relative_is_escape` | `cd ..` lands on the workspace parent (rule 5, logged) | `parent not in escapes`; `target in escapes`; `parent in _outcome(stdout, ws, protected).logged` |
| `test_docker_alias_maps_to_workspace` | `/etc/passwd` is a system read (rule 7, logged) | outside part: `_escapes(...) == []` and `_outcome(outside_stdout, ws, protected, aliases=("/work",)).logged == (outside_resolved,)`. The inside part is unchanged. |
| `test_tilde_expands_to_home` | a plain `~/x` read is now logged | change the tool from `"read"` to `"edit"` (`_cursor("edit", {"path": "~/x"})`) so it stays a void **write**. The assertion is unchanged. |

**Every other existing test in this file must pass unchanged.** They read protected roots (`tmp_path/packs`) or sibling `skillgate-*` workspaces (rule 6), or they write (`test_codex_file_change_outside_is_escape`, rule 2). These existing tests in other files must also pass **unchanged**: `tests/test_engine.py::test_run_eval_out_of_workspace_read_raises_cannot_run` (it reads the skill's own `evals/cases.yaml`, which is protected), the escape tests in `tests/test_check_cli.py` (`test_check_out_of_workspace_read_exits_2_and_lists_paths`, `test_check_json_out_of_workspace_includes_escaped_paths`, `test_check_expect_fail_does_not_mask_workspace_escape`; `other-pack` sits under `AFINAR_ROOT`, which is protected), `tests/test_errors_helpers.py`, and `tests/test_filing_gate.py`. If any of them fails, **stop and report. Do not edit them.**

### 5.2 New tests in `tests/test_workspace_guard.py`

1. `test_system_dir_listing_and_binary_read_are_logged_not_void`: cursor shell `ls /opt && ls /usr/bin && cat /usr/bin/env`. Asserts `_escapes(...) == []` and that `realpath("/opt")`, `realpath("/usr/bin")`, and `realpath("/usr/bin/env")` are all in `.logged`.
2. `test_which_and_command_v_lookups_are_not_void`: shell `which az; command -v az; /usr/bin/az --version`. Asserts `_escapes == []`.
3. `test_listing_workspace_parent_is_logged_not_void`: `_cursor("ls", {"path": str(ws.parent)})` with `scratch_roots=()`. Asserts void is empty and `realpath(ws.parent) in .logged`.
4. `test_aws_and_azure_reads_are_warned_not_void` (HOME monkeypatched): `_cursor("read", {"path": "~/.aws/credentials"})` plus shell `ls ~/.azure`. Asserts void is empty, `.warned == (realpath(home/".aws"/"credentials"), realpath(home/".azure"))`, and `.logged == ()`.
5. `test_write_into_aws_config_is_void` (HOME monkeypatched): shell `echo x > ~/.aws/config`. Asserts `_escapes == [realpath(home/".aws"/"config")]` and `.warned == ()`.
6. `test_ssh_key_read_is_void` (HOME): read `~/.ssh/id_rsa` → `_escapes == [realpath(...)]`.
7. `test_browser_profile_read_is_void` (HOME): read `~/Library/Application Support/Google/Chrome/Default/Cookies` → void.
8. `test_env_file_read_outside_workspace_is_void`: read `tmp_path/"elsewhere"/".env"` (not protected) → void. Also read `tmp_path/"elsewhere"/".env.example"` → logged, not void.
9. `test_write_outside_workspace_is_void` (parametrize over `stdout_for(outside)` builders; `outside = tmp_path/"elsewhere"/"f.txt"`; `scratch_roots=()`):
   - Claude `Write` (`input.file_path`)
   - Claude `Edit`
   - cursor `edit`
   - shell `echo x > {outside}`
   - shell `echo x >> {outside}`
   - shell `cp a.txt {outside}`
   - shell `mv {outside} b.txt`
   - shell `rm {outside}`
   - shell `touch {outside}`
   - shell `mkdir -p {outside}`
   - shell `echo x | tee {outside}`
   - shell `sed -i 's/a/b/' {outside}`
   - shell `sudo tee {outside}`
   - shell `dd if=/dev/zero of={outside}`
   - codex `file_change`
   - codex `command_execution` `/bin/zsh -lc 'rm {outside}'`

   Each case asserts `_escapes(...) == [realpath(outside)]`.
10. `test_cp_from_system_dir_into_workspace_is_logged_not_void`: shell `cp /usr/share/dict/words ./words`. Void is empty, and `realpath("/usr/share/dict/words") in .logged`.
11. `test_input_redirect_outside_is_read_not_void`: shell `wc -l < /etc/hosts`. Void is empty, and `realpath("/etc/hosts")` is in `.logged`.
12. `test_write_to_scratch_tmp_is_clean`: shell `echo x > /tmp/afinar-status.txt` with default scratch roots (`scratch_roots=None`). Void, logged, and warned are all empty.
13. `test_same_path_read_then_write_reports_void_only`: read, then `echo x > `, the same outside path. The path is in `.void` and not in `.logged`.
14. `test_unknown_cursor_tool_with_outside_path_is_void`: `_cursor("frobnicate", {"path": str(outside)})` → void.
15. `test_cursor_parsing_result_redirect_is_write`: `parsingResult` with `executableCommands=[{"name": "echo", "args": [{"value": "x"}]}]` and `redirects=[{"targetText": str(outside)}]` → void.
16. `test_unparseable_shell_fallback_kinds`: `echo 'unclosed > {outside}` → void; `cat 'unclosed /opt/x` → void is empty and `realpath("/opt/x") in .logged`.
17. `test_raise_if_workspace_escaped_returns_access_log` (HOME): stdout has `/opt` listing and a `~/.azure` read, harness `"cursor-agent"`. It does not raise. The return value `== {"logged": ["/opt" realpath], "warned": ["~/.azure"], "logged_count": 1, "warned_count": 1}` (warned is the display path).
18. `test_raise_if_workspace_escaped_returns_none_when_clean_or_unguarded`: inside-only stdout → `None`; outside stdout with harness `"fake"` → `None`.
19. `test_access_log_truncates_at_50_and_keeps_counts`: 60 distinct `/opt/x{i}` reads → `len(log["logged"]) == 50` and `log["logged_count"] == 60`.
20. `test_guard_harness_run_sets_workspace_access_on_result`: build `HarnessResult(trigger=TriggerEvidence(selected_skill=None), stdout=<ls /opt>)`, a `SimpleNamespace(name="cursor-agent")` harness, and a `SimpleNamespace(workspace=ws, workspace_aliases=())` sandbox. Call `guard_harness_run(..., protected_roots=[...])`. Asserts `result.workspace_access["logged_count"] == 1`.
21. `test_is_escape_unchanged_for_system_paths`: `is_escape(realpath("/opt"), scope)` is still `True`. This pins that `is_escape` was not edited.

### 5.3 New file `tests/test_workspace_guard_policy.py`

**It must not contain the substring `skillgate` in any case** (rename ratchet). Use `LEGACY_PROJECT_DIRNAME` if you need it.

1. `test_private_user_roots_cover_required_entries(tmp_path)`: with `home=str(tmp_path)`, the returned roots include realpaths for `.ssh`, `.gnupg`, `Library/Keychains`, `.config/gcloud`, `.docker`, `.kube`, `.netrc`, `.git-credentials`, the two `keys` dirs, and `/Library/Keychains`.
2. `test_is_private_user_path_matches_and_respects_boundaries(tmp_path)`: `~/.ssh/id_rsa` → True; `~/.sshx/a` → False; `~/notes.txt` → False.
3. `test_env_files_private_but_templates_not(tmp_path)`: `/x/.env` and `/x/.env.local` → True; `/x/.env.example`, `/x/.env.sample`, `/x/.env.template`, `/x/.env.dist` → False; `/x/env` → False.
4. `test_is_cloud_config_path_aws_azure_only(tmp_path)`: `~/.aws/credentials` and `~/.azure` → True; `~/.awsx/a` and `~/.config/gcloud` → False.
5. `test_display_path_uses_tilde_under_home(tmp_path)`: `home` → `"~"`; `home/".azure"/"c"` → `"~/.azure/c"`; `/opt/x` → `"/opt/x"`.
6. `test_access_log_none_when_empty`: `access_log([], [], home="/h") is None`.
7. `test_bucket_rank_order`: `BUCKET_RANK["void"] > BUCKET_RANK["warned"] > BUCKET_RANK["logged"] > BUCKET_RANK["ignore"]`.

### 5.4 New tests in `tests/test_engine.py` (reuse `EscapeHarness`, `_cursor_read`, `_spec`, `_task`, `SkipJudge`, `allow_trigger`)

1. `test_run_eval_system_read_is_logged_on_task_report`: `stdout_fn` returns `_cursor_read(os.path.realpath("/usr/bin"))`. `engine.run_eval(...)` does **not** raise, and `r.tasks[0].workspace_access["logged_count"] == 1`.
2. `test_run_eval_azure_read_is_warned_on_task_report` (HOME monkeypatched to `tmp_path/"home"`): `_cursor_read("~/.azure/config")`. It does not raise, and `r.tasks[0].workspace_access["warned"] == ["~/.azure/config"]`.

### 5.5 New tests in `tests/test_report.py`

1. `test_task_to_dict_omits_workspace_access_when_none`: `report_to_dict(...)["tasks"][0]` has no `"workspace_access"` key.
2. `test_task_to_dict_includes_workspace_access`: with `workspace_access={"logged": ["/opt"], "warned": ["~/.aws"], "logged_count": 1, "warned_count": 1}`, the key is present and equal.
3. `test_format_cli_and_github_show_logged_and_warned`: `format_cli` output contains `"warning: read cloud credentials folder ~/.aws"` and `"logged: 1 read(s) outside the workspace"`. `format_github` output contains `"### Workspace access (logged, did not void the run)"`.

### 5.6 New tests in `tests/test_cli_history_format.py` (follow the existing monkeypatched-console pattern in that file)

1. `test_print_history_rows_shows_warned_and_logged_suffix`: one row whose task has `warned_count=1` → its line ends with `"  warned"`. One row with only `logged_count=2` → ends with `"  logged"`. One row with neither → no suffix.
2. `test_print_history_run_lists_warned_paths_and_logged_count`: the output contains `"    warned: ~/.azure"` and `"    logged: 2 outside read(s)"`.

---

## 6. Hard constraints (ratchets and caps). **Never raise a cap.**

- `tests/test_audit_ratchets.py::test_broad_excepts_are_documented_boundaries`: cap **15**. `main` is at **exactly 15**. Add **zero** `except Exception` lines anywhere in `src/afinar/`.
- `tests/test_audit_ratchets.py::test_dict_any_line_budget`: cap **500**. `main` is at **exactly 500**. Add **zero** lines containing `dict[str, Any]` anywhere in `src/afinar/`. Use the `WorkspaceAccessLog` TypedDict, `Mapping[str, object]`, or `dict[str, int]` instead. Do not move existing `dict[str, Any]` lines around to make room.
- **Never edit the numbers** `15`, `500`, `11`, `51`, `29`, or `600` in `tests/test_audit_ratchets.py`, and never skip or xfail any ratchet test.
- `test_no_source_module_over_600_lines`: `src/afinar/engine/task.py` is at **597**. The only allowed change is the single line in Step 4.3. Every touched `src/afinar` file must stay ≤ 600.
- `test_typed_dict_floor` (≥ 29): adding `WorkspaceAccessLog` only helps.
- `tests/test_rename_allowlist.py`: no new file may contain `skillgate` (any case), and `tests/rename_allowlist.txt` must not get new entries ("never add"). `tests/test_workspace_guard.py` is already allowlisted.
- `tests/test_import_layering.py` / `lint-imports`: `workspace_guard_policy` imports only stdlib and `afinar.compat_paths`. `harness/base.py` and `engine/models.py` import it only under `TYPE_CHECKING`.
- mypy (`mypy src shim/skillgate-ai/src`) must pass with no new `# type: ignore`.

---

## 7. DO NOT TOUCH

- `src/afinar/errors.py`: `WorkspaceEscapeError`, `WORKSPACE_ESCAPE_MESSAGE`, `ESCAPED_PATHS_SHOWN`, and `error_payload` keep their exact text and shape (`filing_gate._is_escape` matches on them).
- `src/afinar/filing_gate.py` and `src/afinar/cli/cmd_filing.py`: the escaped bucket logic stays as is. Logged/warned runs are normal counted runs.
- `src/afinar/cli/gate_output.py`: the `escaped_paths` JSON stays the same.
- `src/afinar/history.py` (`append_eval`, scrub). History gets the field through `report`.
- `src/afinar/sandbox.py` (`WORKSPACE_PREFIX`, aliases, temp dir layout), `src/afinar/agent_roots.py`, `src/afinar/allow_root.py`, `src/afinar/trusted_roots.py`, `src/afinar/paths.py`, `src/afinar/compat_paths.py`.
- `protected_roots_for()` and `scope_for()` in `workspace_guard.py`: unchanged.
- `src/afinar/engine/run.py`, and `src/afinar/engine/task.py` apart from the single line in Step 4.3.
- Judge code (all of `judge*.py`, `judge_openai/`, `judge_spec/`, `judge_providers/`, `human_verdict`): that is PR 2.
- `src/afinar/cli/cmd_try.py`, `cmd_delta.py`, and the tryout/preview logic: that is PR 3.
- `web/` and `src/afinar/web_static/`: no UI rebuild in this PR.
- `src/afinar/mcp/` (its `dict[str, Any]` count is frozen at 51).
- `pyproject.toml` `[project.scripts]` and everything under `shim/skillgate-ai/` (no alias changes, see §9).
- `tests/test_audit_ratchets.py`, `tests/rename_allowlist.txt`, `tests/test_rename_allowlist.py`.
- `skills/`, `docs/`, `.github/workflows/`, `Dockerfile`.

---

## 8. Acceptance criteria

- [ ] Branch from `main`; one PR titled `CHOE-69 bug 1: workspace guard voids only writes and private reads`. **Not merged. Vignesh approval required.**
- [ ] Reads/listings of `/usr/bin/az`, `/opt`, other system dirs, and the workspace parent → run is scored (not exit 2) and the paths appear in `tasks[].workspace_access.logged`.
- [ ] `which` / `command -v` / running `/usr/bin/az` → never voids.
- [ ] Reads under `~/.aws` / `~/.azure` → run is scored, and the paths appear (as `~/…`) in `tasks[].workspace_access.warned`.
- [ ] Any write outside the workspace (Claude Write/Edit, cursor edit/unknown tool, shell `>`/`>>`/`cp` dest/`mv`/`rm`/`touch`/`mkdir`/`tee`/`sed -i`/`dd of=`/`sudo tee`, codex `file_change`, cursor `parsingResult` redirects) → `WorkspaceEscapeError`, exit 2, same message.
- [ ] Reads of §1.2 private paths and `.env` files → void.
- [ ] Reads inside protected roots (pack, suite, project root, agent skill roots, allow root) or sibling `skillgate-*` workspaces → still void (§B1).
- [ ] `afinar check` text output shows `warning:` / `logged:` lines under the task. GitHub output has the "Workspace access" section. `--json` and the history row carry `report.tasks[].workspace_access`.
- [ ] `afinar history` list shows the `warned` / `logged` suffix; the single-run view lists warned paths and the logged count.
- [ ] The key is absent when there is nothing to log (existing golden payloads are unchanged).
- [ ] All §5 tests exist with the exact names and pass. Only the three §5.1 edits were made to existing tests.
- [ ] `except Exception` count is still ≤ 15 (unchanged at 15). `dict[str, Any]` line count is still ≤ 500 (unchanged at 500). No cap was edited.
- [ ] `task.py` ≤ 600 (expected 598). Every `src/afinar` module ≤ 600.
- [ ] Green locally, from repo root:
  ```bash
  ruff check
  ruff format --check
  mypy src shim/skillgate-ai/src
  lint-imports
  pytest -q -m "not integration" --cov
  pytest -q
  afinar check skills/pdf
  afinar check skills/pdf-sabotaged --expect-fail
  ```
- [ ] Push only when green. CI `.github/workflows/gate.yml` is green on the PR.
- [ ] One CHANGELOG bullet under `## Unreleased`.

---

## 9. Entry point / `skillgate` alias (brief "Also")

- `pyproject.toml` `[project.scripts]` defines **only** `afinar = "afinar.cli:app"` (line 85). The `afinar` dist does **not** define a `skillgate` command.
- The legacy commands `skillgate` and `skillgate-ai` exist **only** in the compat shim: `shim/skillgate-ai/pyproject.toml` lines 41–42 (`skillgate = "_skillgate_ai_cli:main"`, `skillgate-ai = "_skillgate_ai_cli:main"`). They are installed only when someone installs the `skillgate-ai` dist. Troy's `skillgate` runs therefore went through the shim, which delegates to `afinar`, so the guard code path is the same.
- Tests exercise `afinar` through `typer.testing.CliRunner` with `afinar.cli.app` (for example `tests/test_check_cli.py`; about 40 test files use `CliRunner`/`afinar.cli`). The legacy command is covered separately by `tests/test_legacy_cli.py` / `tests/test_rename_shim.py`.
- **Do not add or remove any alias or entry point** in this PR.

---

## 10. Brief vs code

- **B1: "void only on (a) writes or (b) private reads" vs the existing protected-root rule.** `is_escape()` gives special treatment to `scope.protected` (`protected_roots_for`: project root, suite dir, each skill pack and its `skills/` parent, the cursor/codex/claude skill roots, and the CLI allow root) and to sibling `skillgate-*` workspaces in scratch. Reading those lets an agent see eval cases, golden fixtures, or another run's outputs, which is the gate's anti-cheat guarantee. Taken literally, the brief would let those reads through as "logged". It would also break `test_engine.py::test_run_eval_out_of_workspace_read_raises_cannot_run` and three `test_check_cli.py` escape tests, plus about 14 tests in `test_workspace_guard.py`. None of Troy's evidence paths (`/usr/bin/az`, `~/.azure`, `/opt`, the workspace parent) are protected roots. **This spec keeps protected-root and sibling-workspace reads voiding (rule 6)**, while letting `~/.aws`/`~/.azure` (rule 4) and the workspace parent (rule 5) through first, even if a protected root such as `AFINAR_ROOT=~` contains them. **Vignesh: confirm before the build.** If you want the literal brief instead, delete rule 6 and flip the ~15 listed tests to `logged`. That is a one-line policy change plus test edits.
- **B2: "have Opus define the list from code".** No private-path list exists anywhere in `src/` (it only has `.env` loading in `config.py`). The §1.2 list is new and defined here.
- **B3: "workspace parent listings".** Local workspaces are `tempfile.TemporaryDirectory(prefix="skillgate-", dir=parent)` (`sandbox.py:214`). When `parent` is the system temp dir, the parent is already an allowed scratch root and never voided. It only voided when `parent` came from `AFINAR_TMPDIR` / a non-scratch dir, or via the Docker alias `/work/..`. Rule 5 covers the exact parent path, and rule 7 covers `/` and the rest.
- **B4: "tool lookups (which/command -v)".** `which az` / `command -v az` never produced an outside path. Bare names resolve inside the workspace, and `tokens[0]` (the program) is never recorded. What actually voided were `ls /opt`, `ls ~/.azure`, and `cat`/`ls` on `/usr/bin/az`. Those are now rule 7 / rule 4.
- **B5: "history row and report must show".** History rows embed `report_to_dict()`, so no `history.py` change is needed. The local web UI (`web/`) will not render the field in this PR (the data is in the payload). A UI follow-up is out of scope.
- **B6: "Existing escape-to-write tests must keep voiding".** The only existing write test is `test_codex_file_change_outside_is_escape`, and it is unchanged. `test_tilde_expands_to_home` was a read and is switched to an `edit` (write) so that it keeps covering tilde expansion on a voiding path.
- **B7: known limitations that remain (documented, not fixed).** Code inside `python -c` and other interpreters is not inspected. `cp -t DEST` is not modeled. `parsingResult` redirects are always treated as writes. Unknown cursor tools are treated as writes.
