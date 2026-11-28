from pathlib import Path

from typer.testing import CliRunner

from moneno import launcher


def _write(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")


def test_discover_skips_underscore(tmp_path: Path) -> None:
    _write(tmp_path / "good.py", '"""A good one."""\n')
    _write(tmp_path / "_hidden.py", '"""Hidden."""\n')
    _write(tmp_path / "not_python.txt", "nope")

    names = [name for name, _ in launcher.discover(tmp_path)]

    assert "good" in names
    assert "_hidden" not in names
    assert "not_python" not in names


def test_syntax_error_does_not_break_listing(tmp_path: Path) -> None:
    _write(tmp_path / "broken.py", "def ::\n")
    _write(tmp_path / "ok.py", '"""A summary line."""\n')

    results = dict(launcher.discover(tmp_path))

    assert results["ok"] == "A summary line."
    assert results["broken"] == "(unparseable)"


def test_unknown_name_exit_2(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(launcher, "experiments_dir", lambda: tmp_path)
    _write(tmp_path / "sample_experiment.py", '"""Example."""\n')

    runner = CliRunner()
    result = runner.invoke(launcher.app, ["sample_experimnt"])

    assert result.exit_code == 2
    assert "sample_experiment" in result.output


def test_new_refuses_bad_name(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(launcher, "experiments_dir", lambda: tmp_path)

    runner = CliRunner()
    result = runner.invoke(launcher.app, ["--new", "1bad_name"])

    assert result.exit_code == 1
    assert not (tmp_path / "1bad_name.py").exists()


def test_new_refuses_overwrite(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(launcher, "experiments_dir", lambda: tmp_path)
    _write(tmp_path / "taken.py", '"""Already here."""\n')

    runner = CliRunner()
    result = runner.invoke(launcher.app, ["--new", "taken"])

    assert result.exit_code == 1
    assert (tmp_path / "taken.py").read_text() == '"""Already here."""\n'


def test_new_scaffolds(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(launcher, "experiments_dir", lambda: tmp_path)

    runner = CliRunner()
    result = runner.invoke(launcher.app, ["--new", "my_idea"])

    assert result.exit_code == 0
    path = tmp_path / "my_idea.py"
    assert path.exists()
    assert "def main()" in path.read_text()
    assert "my_idea" in result.output


def test_cli_argument_forwarding(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(launcher, "experiments_dir", lambda: tmp_path)
    _write(tmp_path / "exp.py", 'import sys\nif __name__ == "__main__": print("ARGS:", sys.argv[1:])\n')

    monkeypatch.setattr("sys.argv", ["moneno-x", "exp", "--help", "-v"])
    called = False

    def fake_run(name, args):
        nonlocal called
        assert name == "exp"
        assert args == ["--help", "-v"]
        called = True

    monkeypatch.setattr(launcher, "_run", fake_run)
    launcher.cli()
    assert called


def test_package_for_import_maps_known_mismatches() -> None:
    assert launcher.package_for_import("zxingcpp") == "zxing-cpp"
    assert launcher.package_for_import("PIL") == "pillow"
    assert launcher.package_for_import("PIL.Image") == "pillow"
    assert launcher.package_for_import("requests") == "requests"


def test_missing_dependency_hint_uses_package_name(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(launcher, "experiments_dir", lambda: tmp_path)
    _write(tmp_path / "needs_qr.py", '"""Needs a missing dep."""\n')

    def fake_run_module(*_a, **_k):
        raise ModuleNotFoundError("No module named 'zxingcpp'", name="zxingcpp")

    monkeypatch.setattr(launcher.runpy, "run_module", fake_run_module)
    try:
        launcher._run("needs_qr", [])
    except SystemExit as exc:
        assert exc.code == 1
    err = capsys.readouterr().err
    assert "uv add --optional experimental zxing-cpp" in err


def test_suggest_finds_transposed_prefix() -> None:
    known = ["qr_string", "sample_experiment"]
    assert launcher.suggest("sampel", known)[0] == "sample_experiment"
    assert launcher.suggest("sample_experimnt", known)[0] == "sample_experiment"
    assert launcher.suggest("qr", known)[0] == "qr_string"
    assert launcher.suggest("zzzz", known) == []


# --- unusual input ------------------------------------------------------------


def test_markup_in_unknown_name_does_not_crash(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(launcher, "experiments_dir", lambda: tmp_path)

    result = CliRunner().invoke(launcher.app, ["[/red]"])

    assert result.exit_code == 2
    assert "[/red]" in result.output


def test_markup_in_new_name_does_not_crash(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(launcher, "experiments_dir", lambda: tmp_path)

    result = CliRunner().invoke(launcher.app, ["--new", "[/x]"])

    assert result.exit_code == 1
    assert "[/x]" in result.output


def test_markup_in_docstring_is_listed_verbatim(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(launcher, "experiments_dir", lambda: tmp_path)
    _write(tmp_path / "tagged.py", '"""Uses [bold]brackets[/bold] and [/oops]."""\n')

    result = CliRunner().invoke(launcher.app, ["--list"])

    assert result.exit_code == 0, result.output
    assert "[bold]brackets[/bold]" in result.output


def test_empty_name_has_no_suggestions() -> None:
    assert launcher.suggest("", ["qr_string", "sample_experiment"]) == []


def test_leading_double_dash_is_dropped(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(launcher, "experiments_dir", lambda: tmp_path)
    _write(tmp_path / "exp.py", '"""x"""\n')
    seen = {}
    monkeypatch.setattr(launcher, "_run", lambda name, args: seen.update(name=name, args=args))

    monkeypatch.setattr("sys.argv", ["moneno-x", "exp", "--", "--help", "--", "x"])
    launcher.cli()

    assert seen == {"name": "exp", "args": ["--help", "--", "x"]}


def test_module_not_found_without_name_is_reraised(tmp_path: Path, monkeypatch) -> None:
    import pytest

    monkeypatch.setattr(launcher, "experiments_dir", lambda: tmp_path)
    _write(tmp_path / "buggy.py", '"""x"""\n')

    def fake_run_module(*_a, **_k):
        raise ModuleNotFoundError("custom failure")

    monkeypatch.setattr(launcher.runpy, "run_module", fake_run_module)

    with pytest.raises(ModuleNotFoundError):
        launcher._run("buggy", [])


def test_experiment_exit_code_is_preserved(tmp_path: Path, monkeypatch) -> None:
    import pytest

    monkeypatch.setattr(launcher, "experiments_dir", lambda: tmp_path)
    _write(tmp_path / "exits.py", '"""x"""\n')

    def fake_run_module(*_a, **_k):
        raise SystemExit(7)

    monkeypatch.setattr(launcher.runpy, "run_module", fake_run_module)

    with pytest.raises(SystemExit) as info:
        launcher._run("exits", [])
    assert info.value.code == 7


def test_non_utf8_experiment_is_listed_as_unparseable(tmp_path: Path) -> None:
    (tmp_path / "latin1.py").write_bytes(b'"""caf\xe9"""\n')

    assert dict(launcher.discover(tmp_path))["latin1"] == "(unparseable)"
