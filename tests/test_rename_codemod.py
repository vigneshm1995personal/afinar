from __future__ import annotations

import importlib.util
import json
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "rename_codemod.py"


def _make_tree(tmp: Path) -> None:
    (tmp / "src/afinar").mkdir(parents=True, exist_ok=True)
    (tmp / "src/afinar/__init__.py").write_text("", encoding="utf-8")
    (tmp / "src/afinar/compat_env.py").write_text(
        'LEGACY_PREFIX = "SKILLGATE_"\n', encoding="utf-8"
    )
    (tmp / "src/afinar/mod.py").write_text(
        textwrap.dedent(
            """\
            from skillgate_ai.config import x  # see skillgate_ai.y
            HELP = "Run skillgate check"
            HINT = "Set SKILLGATE_TMPDIR to a folder"
            TITLE = "Skill Gate"
            """
        ),
        encoding="utf-8",
    )
    shim = tmp / "src/skillgate_ai"
    shim.mkdir(parents=True)
    (shim / "__init__.py").write_text('_OLD = "skillgate_ai"\n', encoding="utf-8")
    opt = shim / "optimize"
    opt.mkdir()
    (opt / "__init__.py").write_text("", encoding="utf-8")
    (opt / "runner.py").write_text(
        'import os\nv = os.environ.get("SKILLGATE_ISOLATE_MCP", "").strip().lower()\n',
        encoding="utf-8",
    )
    (opt / "bundle.dat").write_text("skillgate_ai\n", encoding="utf-8")
    tests = tmp / "tests"
    tests.mkdir()
    (tests / "test_x.py").write_text(
        'import os\nos.setenv("SKILLGATE_MODE", "local")\n', encoding="utf-8"
    )
    (tests / "conftest.py").write_text('os.setenv("SKILLGATE_ROOT", "/x")\n', encoding="utf-8")
    (tests / "test_compat_env.py").write_text(
        'os.setenv("SKILLGATE_MODE", "x")\n', encoding="utf-8"
    )
    (tests / "integration").mkdir()
    (tests / "integration/test_i.py").write_text(
        'os.setenv("SKILLGATE_MODE", "x")\n', encoding="utf-8"
    )
    wf = tmp / ".github/workflows"
    wf.mkdir(parents=True)
    (wf / "gate.yml").write_text(
        "x: files('skillgate_ai')\ny: dist/skillgate_ai-*.whl\n", encoding="utf-8"
    )
    (tmp / "docs/plans").mkdir(parents=True)
    (tmp / "docs/plans/p.md").write_text("skillgate_ai\n", encoding="utf-8")
    (tmp / "CHANGELOG.md").write_text("skillgate_ai\n", encoding="utf-8")


def _load():
    spec = importlib.util.spec_from_file_location("rename_codemod", SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(name="codemod")
def _codemod_fixture():
    return _load()


def test_rename_codemod_max_600_lines() -> None:
    # Spec §B: stdlib codemod must stay ≤600 lines (no format pass — would reflow longer).
    assert len(SCRIPT.read_text(encoding="utf-8").splitlines()) <= 600


def test_offset_byte_position(codemod) -> None:
    text = "ab\ncde\n"
    starts = codemod._line_starts(text)
    assert codemod._offset(2, 1, starts) == 4


def test_in_scope_r1_includes_scripts_py(codemod) -> None:
    assert codemod.in_scope_r1("scripts/foo.py")


def test_in_scope_r1_skips_shim_and_self(codemod) -> None:
    assert not codemod.in_scope_r1("src/skillgate_ai/__init__.py")
    assert not codemod.in_scope_r1("scripts/rename_codemod.py")


def test_in_scope_r1_skips_rename_tests(codemod) -> None:
    assert not codemod.in_scope_r1("tests/test_rename_codemod.py")


def test_in_scope_r2_only_tests(codemod) -> None:
    assert codemod.in_scope_r3("tests/test_foo.py")
    assert not codemod.in_scope_r3("src/skillgate_ai/mode.py")


def test_in_scope_r2_skips_conftest(codemod) -> None:
    assert not codemod.in_scope_r3("tests/conftest.py")


def test_in_scope_r3_skips_compat_env(codemod) -> None:
    assert not codemod.in_scope_r4("src/skillgate_ai/compat_env.py")
    assert codemod.in_scope_r4("src/skillgate_ai/mode.py")


def test_r1_py_renames_import_name_token(codemod) -> None:
    src = "import skillgate_ai.paths\n"
    out, n = codemod.rewrite_r1_py(src)
    assert n == 1
    assert out == "import afinar.paths\n"


def test_r1_py_renames_string_literal(codemod) -> None:
    src = 'x = "skillgate_ai.cli"\n'
    out, n = codemod.rewrite_r1_py(src)
    assert n == 1
    assert 'x = "afinar.cli"\n' in out


def test_r1_py_skips_pragma_line(codemod) -> None:
    src = "import skillgate_ai  # afinar: keep-legacy\n"
    out, n = codemod.rewrite_r1_py(src)
    assert n == 0
    assert out == src


def test_r1_py_skips_skillgate_ai_egg_info(codemod) -> None:
    src = 'p = "skillgate_ai-1.0.dist-info"\n'
    out, n = codemod.rewrite_r1_py(src)
    assert n == 0


def test_r1_other_rewrites_yaml(codemod) -> None:
    text = "module: skillgate_ai.gate\n"
    out, n = codemod.rewrite_r1_other(text)
    assert n == 1
    assert out == "module: afinar.gate\n"


def test_r3_rewrites_os_setenv_literal(codemod, tmp_path: Path) -> None:
    rel = "tests/test_sample_env.py"
    src = textwrap.dedent(
        """\
        import os
        os.setenv("SKILLGATE_MODE", "local")
        """
    )
    report = codemod.Report()
    out, n = codemod.rewrite_r3_py(src, rel, report)
    assert n == 1
    assert 'os.setenv("AFINAR_MODE", "local")' in out


def test_r3_skips_mixed_key_reference(codemod) -> None:
    rel = "tests/test_sample_env.py"
    src = textwrap.dedent(
        """\
        import os
        os.setenv("SKILLGATE_MODE", "local")
        assert "SKILLGATE_MODE" in repr(os.environ)
        """
    )
    report = codemod.Report()
    out, n = codemod.rewrite_r3_py(src, rel, report)
    assert n == 0
    assert report.kept["mixed-use"] == 1


def test_r3_skips_dynamic_value(codemod) -> None:
    rel = "tests/test_sample_env.py"
    src = "import os\nos.setenv('SKILLGATE_ROOT', root)\n"
    report = codemod.Report()
    _, n = codemod.rewrite_r3_py(src, rel, report)
    assert n == 0
    assert report.kept["dynamic-or-blank-value"] == 1


def test_r3_skips_excluded_env_key(codemod) -> None:
    rel = "tests/test_sample_env.py"
    src = 'import os\nos.setenv("SKILLGATE_FORCE_WEB_BUILD", "1")\n'
    report = codemod.Report()
    _, n = codemod.rewrite_r3_py(src, rel, report)
    assert n == 0
    assert report.kept["env-excluded"] == 1


def test_r3_respects_keep_legacy_pragma(codemod) -> None:
    rel = "tests/test_sample_env.py"
    src = 'import os\nos.setenv("SKILLGATE_MODE", "local")  # afinar: keep-legacy\n'
    report = codemod.Report()
    _, n = codemod.rewrite_r3_py(src, rel, report)
    assert n == 0
    assert report.kept["pragma"] == 1


def test_r3_out_of_scope_for_conftest_path(codemod) -> None:
    report = codemod.Report()
    _, n = codemod.rewrite_r3_py('os.setenv("SKILLGATE_MODE", "x")\n', "tests/conftest.py", report)
    assert n == 0


def test_r4_os_getenv_to_env_raw(codemod) -> None:
    rel = "src/skillgate_ai/sample.py"
    src = "import os\nx = os.getenv('SKILLGATE_MODE')\n"
    report = codemod.Report()
    out, n = codemod.rewrite_r4_py(src, rel, report)
    assert n == 1
    assert 'env_raw("MODE")' in out
    assert "from afinar.compat_env import env_raw" in out


def test_r4_os_getenv_default_none_to_env_raw(codemod) -> None:
    rel = "src/skillgate_ai/sample.py"
    src = "import os\nx = os.getenv('SKILLGATE_ROOT', None)\n"
    out, n = codemod.rewrite_r4_py(src, rel, codemod.Report())
    assert n == 1
    assert 'env_raw("ROOT")' in out


def test_r4_os_getenv_empty_default_strip_to_env_str(codemod) -> None:
    rel = "src/skillgate_ai/sample.py"
    src = "import os\nx = os.getenv('SKILLGATE_MODE', '').strip()\n"
    out, n = codemod.rewrite_r4_py(src, rel, codemod.Report())
    assert n == 1
    assert 'env_str("MODE")' in out
    assert ".strip()" not in out


def test_r4_os_environ_get_default_to_env_get(codemod) -> None:
    rel = "src/skillgate_ai/sample.py"
    src = "import os\nx = os.environ.get('SKILLGATE_MODE', 'local')\n"
    out, n = codemod.rewrite_r4_py(src, rel, codemod.Report())
    assert n == 1
    assert "env_get(\"MODE\", 'local')" in out


def test_r4_os_environ_setdefault_statement(codemod) -> None:
    rel = "src/skillgate_ai/sample.py"
    src = "import os\nos.environ.setdefault('SKILLGATE_MODE', 'local')\n"
    out, n = codemod.rewrite_r4_py(src, rel, codemod.Report())
    assert n == 1
    assert "env_setdefault(\"MODE\", 'local')" in out


def test_r4_skillgate_key_in_os_environ_compare(codemod) -> None:
    rel = "src/skillgate_ai/sample.py"
    src = "import os\nok = 'SKILLGATE_MODE' in os.environ\n"
    out, n = codemod.rewrite_r4_py(src, rel, codemod.Report())
    assert n == 1
    assert 'env_is_set("MODE")' in out


def test_r4_subscript_load_manual(codemod) -> None:
    rel = "src/skillgate_ai/sample.py"
    src = "import os\nx = os.environ['SKILLGATE_ROOT']\n"
    report = codemod.Report()
    out, n = codemod.rewrite_r4_py(src, rel, report)
    assert n == 0
    assert len(report.manual) == 1
    assert report.manual[0].reason == "subscript-load"


def test_r4_environ_pop_manual(codemod) -> None:
    rel = "src/skillgate_ai/sample.py"
    src = "import os\nos.environ.pop('SKILLGATE_MODE')\n"
    report = codemod.Report()
    _, n = codemod.rewrite_r4_py(src, rel, report)
    assert n == 0
    assert report.manual[0].reason == "pop"


def test_r4_adds_compat_env_import(codemod) -> None:
    rel = "src/skillgate_ai/sample.py"
    src = "import os\nv = os.getenv('SKILLGATE_JUDGE')\n"
    out, _ = codemod.rewrite_r4_py(src, rel, codemod.Report())
    assert out.startswith("import os\nfrom afinar.compat_env import env_raw\n")


def test_r4_merges_existing_compat_import(codemod) -> None:
    rel = "src/skillgate_ai/sample.py"
    src = textwrap.dedent(
        """\
        from afinar.compat_env import env_raw
        import os
        v = os.environ.get("SKILLGATE_MODE", "local")
        """
    )
    out, n = codemod.rewrite_r4_py(src, rel, codemod.Report())
    assert n == 1
    assert "from afinar.compat_env import env_get, env_raw" in out


def test_r0_reports_pending_straggler(codemod, tmp_path: Path) -> None:
    (tmp_path / "src/skillgate_ai").mkdir(parents=True)
    shim = tmp_path / "src/skillgate_ai/__init__.py"
    shim.write_text("# shim\n", encoding="utf-8")
    extra = tmp_path / "src/skillgate_ai/extra.py"
    extra.write_text("x = 1\n", encoding="utf-8")
    report = codemod.Report()
    codemod.r0_stragglers(tmp_path, ["src/skillgate_ai/extra.py"], apply=False, report=report)
    assert report.changes["R0"] == 1
    assert report.pending[0].reason == "move-straggler"


def test_r0_skips_shim_init(codemod, tmp_path: Path) -> None:
    report = codemod.Report()
    codemod.r0_stragglers(tmp_path, ["src/skillgate_ai/__init__.py"], apply=False, report=report)
    assert report.changes["R0"] == 0


def test_run_apply_chains_r1_then_r3(codemod, tmp_path: Path) -> None:
    pkg = tmp_path / "src/skillgate_ai"
    pkg.mkdir(parents=True)
    path = pkg / "use_env.py"
    path.write_text(
        "import os\nfrom skillgate_ai.compat_env import env_raw\nv = os.getenv('SKILLGATE_MODE')\n",
        encoding="utf-8",
    )
    report = codemod.run(tmp_path, "apply", frozenset({"R1", "R4"}))
    text = path.read_text(encoding="utf-8")
    assert report.changes["R1"] >= 1
    assert "afinar.compat_env" in text
    assert 'env_raw("MODE")' in text
    assert "os.getenv" not in text


def test_run_check_exit_nonzero_on_drift(codemod, tmp_path: Path) -> None:
    pkg = tmp_path / "src/skillgate_ai"
    pkg.mkdir(parents=True)
    (pkg / "mod.py").write_text("import skillgate_ai.paths\n", encoding="utf-8")
    rc = codemod.main(["--check", "--root", str(tmp_path), "--rules", "R1"])
    assert rc == 1


def test_run_check_exit_zero_clean_mini_repo(codemod, tmp_path: Path) -> None:
    pkg = tmp_path / "src/skillgate_ai"
    pkg.mkdir(parents=True)
    (pkg / "mod.py").write_text("import afinar.paths\n", encoding="utf-8")
    rc = codemod.main(["--check", "--root", str(tmp_path), "--rules", "R1"])
    assert rc == 0


def test_main_lint_prints_r3_hint(
    codemod, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tests = tmp_path / "tests"
    tests.mkdir()
    body = 'import os\nos.setenv("SKILLGATE_MODE", "local")\n'
    (tests / "t.py").write_text(body, encoding="utf-8")
    rc = codemod.main(["--lint", "--root", str(tmp_path), "--rules", "R3"])
    assert rc == 1
    err = capsys.readouterr().out
    assert "AFINAR_<X>" in err


def test_inventory_skips_skillgate_ai_tree(codemod, tmp_path: Path) -> None:
    tree = tmp_path / "src/skillgate_ai"
    tree.mkdir(parents=True)
    (tree / "x.py").write_text("skillgate\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("SkillGate brand\n", encoding="utf-8")
    lines = codemod._inventory(tmp_path)
    assert "README.md" in lines
    assert not any(p.startswith("src/skillgate_ai/") for p in lines)


def test_cli_inventory_mode(codemod, tmp_path: Path) -> None:
    (tmp_path / "brand.txt").write_text("skillgate\n", encoding="utf-8")
    rc = codemod.main(["--inventory", "--root", str(tmp_path)])
    assert rc == 0


def test_apply_twice_equals_once(codemod, tmp_path: Path) -> None:
    pkg = tmp_path / "src" / "afinar"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "mod.py").write_text("import skillgate_ai.config\n", encoding="utf-8")
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "t.py").write_text('import os\nos.setenv("SKILLGATE_ROOT", "x")\n', encoding="utf-8")
    codemod.run(tmp_path, "apply")
    snap1 = {
        str(p.relative_to(tmp_path)): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()
    }
    r2 = codemod.run(tmp_path, "apply")
    snap2 = {
        str(p.relative_to(tmp_path)): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()
    }
    assert snap1 == snap2
    assert all(v == 0 for v in r2.changes.values())


def test_report_json_written(codemod, tmp_path: Path) -> None:
    pkg = tmp_path / "src/skillgate_ai"
    pkg.mkdir(parents=True)
    (pkg / "mod.py").write_text("import skillgate_ai.x\n", encoding="utf-8")
    report_path = tmp_path / "report.json"
    codemod.main(
        ["--check", "--root", str(tmp_path), "--rules", "R1", "--report", str(report_path)]
    )
    data = json.loads(report_path.read_text(encoding="utf-8"))
    assert data["mode"] == "check"
    assert data["rules"]["R1"]["changes"] >= 1


def test_check_reports_pending_and_exits_1(codemod, tmp_path: Path) -> None:
    _make_tree(tmp_path)
    assert codemod.main(["--check", "--root", str(tmp_path)]) == 1


def test_apply_then_check_exits_0(codemod, tmp_path: Path) -> None:
    _make_tree(tmp_path)
    codemod.main(["--apply", "--root", str(tmp_path)])
    assert codemod.main(["--check", "--root", str(tmp_path)]) == 0


def test_pkg_ident_rewrites_imports_comments_paths(codemod, tmp_path: Path) -> None:
    _make_tree(tmp_path)
    codemod.main(["--apply", "--root", str(tmp_path), "--rules", "R1"])
    mod = (tmp_path / "src/afinar/mod.py").read_text(encoding="utf-8")
    assert "from afinar.config import x" in mod
    assert "afinar.y" in mod
    gate = (tmp_path / ".github/workflows/gate.yml").read_text(encoding="utf-8")
    assert "files('afinar')" in gate


def test_pkg_ident_keeps_dist_names(codemod, tmp_path: Path) -> None:
    _make_tree(tmp_path)
    codemod.main(["--apply", "--root", str(tmp_path), "--rules", "R1"])
    gate = (tmp_path / ".github/workflows/gate.yml").read_text(encoding="utf-8")
    assert "skillgate_ai-*.whl" in gate


def test_pragma_keeps_line(codemod, tmp_path: Path) -> None:
    _make_tree(tmp_path)
    path = tmp_path / "src/afinar/mod.py"
    path.write_text(
        path.read_text(encoding="utf-8") + 'Z = "skillgate_ai"  # afinar: keep-legacy\n',
        encoding="utf-8",
    )
    codemod.main(["--apply", "--root", str(tmp_path), "--rules", "R1"])
    assert 'Z = "skillgate_ai"  # afinar: keep-legacy' in path.read_text(encoding="utf-8")


def test_user_visible_strings_untouched(codemod, tmp_path: Path) -> None:
    _make_tree(tmp_path)
    before = (tmp_path / "src/afinar/mod.py").read_text(encoding="utf-8").splitlines()
    codemod.main(["--apply", "--root", str(tmp_path), "--rules", "R1"])
    after = (tmp_path / "src/afinar/mod.py").read_text(encoding="utf-8").splitlines()
    for tag in ("HELP =", "HINT =", "TITLE ="):
        assert [ln for ln in before if tag in ln] == [ln for ln in after if tag in ln]


def test_compat_env_legacy_prefix_untouched(codemod, tmp_path: Path) -> None:
    _make_tree(tmp_path)
    codemod.main(["--apply", "--root", str(tmp_path)])
    assert (tmp_path / "src/afinar/compat_env.py").read_text(
        encoding="utf-8"
    ) == 'LEGACY_PREFIX = "SKILLGATE_"\n'


def test_shim_init_untouched(codemod, tmp_path: Path) -> None:
    _make_tree(tmp_path)
    before = (tmp_path / "src/skillgate_ai/__init__.py").read_text(encoding="utf-8")
    codemod.main(["--apply", "--root", str(tmp_path)])
    assert (tmp_path / "src/skillgate_ai/__init__.py").read_text(encoding="utf-8") == before


def test_out_of_scope_files_untouched(codemod, tmp_path: Path) -> None:
    _make_tree(tmp_path)
    docs_before = (tmp_path / "docs/plans/p.md").read_bytes()
    changelog_before = (tmp_path / "CHANGELOG.md").read_bytes()
    codemod.main(["--apply", "--root", str(tmp_path)])
    assert (tmp_path / "docs/plans/p.md").read_bytes() == docs_before
    assert (tmp_path / "CHANGELOG.md").read_bytes() == changelog_before


def test_generic_env_map_unknown_suffix(codemod, tmp_path: Path) -> None:
    _make_tree(tmp_path)
    pkg = tmp_path / "src/skillgate_ai/optimize"
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "runner.py").write_text(
        textwrap.dedent(
            """\
            import os
            from afinar.compat_env import env_flag
            x = os.environ.get("SKILLGATE_ISOLATE_MCP", "").strip().lower()
            y = env_flag("ISOLATE_MCP", False)
            """
        ),
        encoding="utf-8",
    )
    tests = tmp_path / "tests"
    (tests / "test_mcp.py").write_text(
        'import os\nos.setenv("SKILLGATE_ISOLATE_MCP", "1")\n', encoding="utf-8"
    )
    codemod.main(["--apply", "--root", str(tmp_path)])
    text = (tmp_path / "src/afinar/optimize/runner.py").read_text(encoding="utf-8")
    assert 'env_str("ISOLATE_MCP").lower()' in text
    assert 'env_flag("ISOLATE_MCP", False)' in text
    assert 'os.setenv("AFINAR_ISOLATE_MCP", "1")' in (tests / "test_mcp.py").read_text(
        encoding="utf-8"
    )


def test_override_and_exclusion_tables(
    codemod, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(codemod, "ENV_SUFFIX_OVERRIDES", {"OLD": "NEW"})
    rel_r4 = "src/afinar/t.py"
    rel_r3 = "tests/test_ov.py"
    (tmp_path / "src/afinar").mkdir(parents=True, exist_ok=True)
    (tmp_path / "src/afinar/compat_env.py").write_text('LEGACY_PREFIX = "X"\n', encoding="utf-8")
    (tmp_path / "src/afinar/t.py").write_text(
        "import os\nv = os.getenv('SKILLGATE_OLD')\n", encoding="utf-8"
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_ov.py").write_text(
        'import os\nos.setenv("SKILLGATE_OLD", "1")\nos.setenv("SKILLGATE_FORCE_WEB_BUILD", "1")\n',
        encoding="utf-8",
    )
    report = codemod.Report()
    out, _ = codemod.rewrite_r4_py(
        (tmp_path / "src/afinar/t.py").read_text(encoding="utf-8"), rel_r4, report
    )
    assert 'env_raw("NEW")' in out
    rep3 = codemod.Report()
    out3, n3 = codemod.rewrite_r3_py(
        (tmp_path / "tests/test_ov.py").read_text(encoding="utf-8"), rel_r3, rep3
    )
    assert "AFINAR_NEW" in out3
    assert rep3.kept["env-excluded"] == 1


@pytest.mark.parametrize(
    ("src", "expect"),
    [
        ("import os\nx = os.environ.get('SKILLGATE_MODE')\n", 'env_raw("MODE")'),
        ("import os\nx = os.getenv('SKILLGATE_MODE')\n", 'env_raw("MODE")'),
        ("import os\nx = os.environ.get('SKILLGATE_MODE', None)\n", 'env_raw("MODE")'),
        (
            "import os\nx = os.environ.get('SKILLGATE_MODE', '').strip()\n",
            'env_str("MODE")',
        ),
        (
            "import os\nx = os.environ.get('SKILLGATE_MODE', 'local')\n",
            "env_get(\"MODE\", 'local')",
        ),
        ("import os\nok = 'SKILLGATE_MODE' in os.environ\n", 'env_is_set("MODE")'),
        ("import os\nok = 'SKILLGATE_MODE' not in os.environ\n", 'not env_is_set("MODE")'),
        (
            "import os\nos.environ.setdefault('SKILLGATE_MODE', 'local')\n",
            "env_setdefault(\"MODE\", 'local')",
        ),
    ],
    ids=["S1", "S2a", "S2b", "S3", "S4", "S5", "S6", "S7"],
)
def test_direct_read_shapes(codemod, src: str, expect: str) -> None:
    rel = "src/afinar/shape.py"
    out, n = codemod.rewrite_r4_py(src, rel, codemod.Report())
    assert n >= 1
    assert expect in out


def test_compat_env_import_inserted_and_merged(codemod) -> None:
    rel = "src/afinar/a.py"
    src = (
        "import os\nfrom afinar.compat_env import env_raw\nv = os.environ.get('SKILLGATE_X', 'y')\n"
    )
    out, n = codemod.rewrite_r4_py(src, rel, codemod.Report())
    assert n == 1
    assert "from afinar.compat_env import env_get, env_raw" in out


MANUAL_CASES = [
    ("subscript-load", "import os\nx = os.environ['SKILLGATE_MODE']\n"),
    ("subscript-store", "import os\nos.environ['SKILLGATE_MODE'] = 'x'\n"),
    ("subscript-del", "import os\ndel os.environ['SKILLGATE_MODE']\n"),
    ("pop", "import os\nos.environ.pop('SKILLGATE_MODE')\n"),
    ("putenv-unsetenv", "import os\nos.putenv('SKILLGATE_MODE', 'x')\n"),
    ("setdefault-value-used", "import os\nx = os.environ.setdefault('SKILLGATE_MODE', 'x')\n"),
    ("unsupported-default", "import os\nx = os.getenv('SKILLGATE_MODE', f(x))\n"),
    ("bare-environ", "from os import environ\nx = environ.get('SKILLGATE_MODE')\n"),
    ("constant-indirection", "import os\nK = 'SKILLGATE_MODE'\nx = os.getenv(K)\n"),
    ("dict-literal-key", "import os\n_ = {'SKILLGATE_MODE': 1}\n"),
    ("bad-suffix", "import os\nx = os.getenv('SKILLGATE_AFINAR_OOPS')\n"),
]


@pytest.mark.parametrize("reason,src", MANUAL_CASES, ids=[c[0] for c in MANUAL_CASES])
def test_unsupported_shapes_are_manual(codemod, tmp_path: Path, reason: str, src: str) -> None:
    _make_tree(tmp_path)
    path = tmp_path / "src/afinar/manual.py"
    path.write_text(src, encoding="utf-8")
    before = path.read_text(encoding="utf-8")
    report = codemod.Report()
    codemod.rewrite_r4_py(before, "src/afinar/manual.py", report)
    reasons = [f.reason for f in report.manual]
    assert reason in reasons
    assert path.read_text(encoding="utf-8") == before
    assert codemod.main(["--check", "--root", str(tmp_path), "--rules", "R4"]) == 1
    assert codemod.main(["--apply", "--root", str(tmp_path), "--rules", "R4"]) == 1
    assert path.read_text(encoding="utf-8") == before


def test_unseen_optimize_package_moved_and_rewritten(codemod, tmp_path: Path) -> None:
    _make_tree(tmp_path)
    bundle = (tmp_path / "src/skillgate_ai/optimize/bundle.dat").read_bytes()
    assert bundle == b"skillgate_ai\n"
    assert codemod.main(["--check", "--root", str(tmp_path)]) == 1
    assert codemod.main(["--apply", "--root", str(tmp_path)]) == 0
    assert (tmp_path / "src/afinar/optimize/runner.py").is_file()
    assert (tmp_path / "src/afinar/optimize/bundle.dat").read_bytes() == bundle
    assert not (tmp_path / "src/skillgate_ai/optimize/runner.py").exists()
    runner = (tmp_path / "src/afinar/optimize/runner.py").read_text(encoding="utf-8")
    assert "skillgate_ai" not in runner
    assert 'env_str("ISOLATE_MCP").lower()' in runner
    assert codemod.main(["--check", "--root", str(tmp_path)]) == 0


@pytest.mark.parametrize(
    "src",
    [
        "import os\nK = 'SKILLGATE_MODE'\nos.environ.setdefault(K, 'local')\n",
        "import os\nK = 'SKILLGATE_ROOT'\nos.putenv(K, 'x')\n",
        "import os\nK = 'SKILLGATE_ROOT'\nos.unsetenv(K)\n",
    ],
    ids=["setdefault", "putenv", "unsetenv"],
)
def test_constant_indirection_environ_calls(codemod, src: str) -> None:
    rel = "src/afinar/indirect.py"
    report = codemod.Report()
    out, n = codemod.rewrite_r4_py(src, rel, report)
    assert n == 0
    assert any(f.reason == "constant-indirection" for f in report.manual)
    assert out == src


def test_setdefault_constant_indirection_recorded_once(codemod, tmp_path: Path) -> None:
    _make_tree(tmp_path)
    (tmp_path / "src/afinar/m.py").write_text(
        "import os\nK = 'SKILLGATE_MODE'\nos.environ.setdefault(K, 'local')\n", encoding="utf-8"
    )
    report = codemod.run(tmp_path, "check", frozenset({"R4"}))
    assert len(report.manual) == 1
    assert report.manual[0].reason == "constant-indirection"
    assert report.manual[0].path == "src/afinar/m.py"


def test_setdefault_literal_still_rewritten_once(codemod) -> None:
    report = codemod.Report()
    out, n = codemod.rewrite_r4_py(
        "import os\nos.environ.setdefault('SKILLGATE_X', 'a')\n", "src/afinar/m.py", report
    )
    assert n == 1
    assert out.count('env_setdefault("X", \'a\')') == 1
    assert report.manual == []


def test_setenv_guards(codemod, tmp_path: Path) -> None:
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "blank.py").write_text(
        'import os\nos.setenv("SKILLGATE_MODE", "")\n', encoding="utf-8"
    )
    (tests / "dynamic.py").write_text(
        "import os\nroot = 'x'\nos.setenv('SKILLGATE_ROOT', root)\n", encoding="utf-8"
    )
    (tests / "mixed.py").write_text(
        textwrap.dedent(
            """\
            import os
            os.setenv("SKILLGATE_Y", "1")
            del os.environ["SKILLGATE_Y"]
            """
        ),
        encoding="utf-8",
    )
    compat = tests / "test_compat_env.py"
    compat.write_text('import os\nos.setenv("SKILLGATE_MODE", "x")\n', encoding="utf-8")
    rep = codemod.Report()
    codemod.rewrite_r3_py((tests / "blank.py").read_text(), "tests/blank.py", rep)
    assert rep.kept["dynamic-or-blank-value"] >= 1
    rep2 = codemod.Report()
    codemod.rewrite_r3_py((tests / "dynamic.py").read_text(), "tests/dynamic.py", rep2)
    assert rep2.kept["dynamic-or-blank-value"] >= 1
    rep3 = codemod.Report()
    codemod.rewrite_r3_py((tests / "mixed.py").read_text(), "tests/mixed.py", rep3)
    assert rep3.kept["mixed-use"] >= 1
    before = compat.read_text(encoding="utf-8")
    codemod.rewrite_r3_py(before, "tests/test_compat_env.py", codemod.Report())
    assert compat.read_text(encoding="utf-8") == before


def test_report_json_schema(codemod, tmp_path: Path) -> None:
    _make_tree(tmp_path)
    report_path = tmp_path / "out.json"
    codemod.main(["--check", "--root", str(tmp_path), "--report", str(report_path)])
    data = json.loads(report_path.read_text(encoding="utf-8"))
    assert data["version"] == 1
    assert "rules" in data and "manual" in data and "kept" in data


def test_main_exit_codes(codemod, tmp_path: Path) -> None:
    _make_tree(tmp_path)
    assert codemod.main(["--check", "--root", str(tmp_path)]) == 1
    assert codemod.main(["--apply", "--root", str(tmp_path)]) == 0
    assert codemod.main(["--check", "--root", str(tmp_path)]) == 0
    assert codemod.main(["--check", "--root", str(tmp_path / "nope")]) == 2


def test_codemod_is_stdlib_only(codemod) -> None:
    allowed = {
        "__future__",
        "argparse",
        "ast",
        "collections",
        "dataclasses",
        "fnmatch",
        "io",
        "json",
        "os",
        "re",
        "shutil",
        "subprocess",
        "sys",
        "tokenize",
        "pathlib",
    }
    tree = __import__("ast").parse(SCRIPT.read_text(encoding="utf-8"))
    seen = {
        a.name.split(".")[0]
        for n in tree.body
        if isinstance(n, __import__("ast").Import)
        for a in n.names
    }
    seen |= {
        n.module.split(".")[0]
        for n in tree.body
        if isinstance(n, __import__("ast").ImportFrom) and n.module
    }
    assert seen <= allowed
