from __future__ import annotations

import importlib.util
import json
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "rename_codemod.py"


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
