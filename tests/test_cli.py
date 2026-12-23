from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from sdmxlib_migrate import cli
from sdmxlib_migrate.assess import sdmxlib_version
from sdmxlib_migrate.cli import app
from tests.fixture import pull_fixture
from tests.support import cell, fill

#: The installed sdmxlib, which every run id names.
_SDMXLIB = sdmxlib_version()
_RUN_1 = f"fixture@20261125T120000Z~sdmxlib-{_SDMXLIB}~fmr-12.5.0"
_RUN_2 = f"fixture@20261126T000000Z~sdmxlib-{_SDMXLIB}~fmr-12.5.0"

pytestmark = pytest.mark.unit

runner = CliRunner()


def test_sources_lists_each_source(tmp_path: Path) -> None:
    config = tmp_path / "sources.toml"
    _ = config.write_text('[[sources]]\nid = "stc"\nurl = "https://nsi.example/rest"\n', encoding="utf-8")
    result = runner.invoke(app, ["sources", "--config", str(config)])
    assert result.exit_code == 0
    assert result.output == "stc\t2.1\thttps://nsi.example/rest\n"


def test_a_bad_sources_file_exits_2_with_the_reason(tmp_path: Path) -> None:
    config = tmp_path / "sources.toml"
    _ = config.write_text("[[sources]]\n", encoding="utf-8")
    result = runner.invoke(app, ["sources", "--config", str(config)])
    assert result.exit_code == 2
    assert "Object missing required field `id`" in result.output


def test_fmr_info_reports_an_unreachable_fmr(tmp_path: Path) -> None:
    config = tmp_path / "sources.toml"
    # Port 9 (discard) on loopback: nothing listens, so the connect is refused at once.
    _ = config.write_text('[fmr]\nurl = "http://127.0.0.1:9"\n', encoding="utf-8")
    result = runner.invoke(app, ["fmr", "info", "--config", str(config)])
    assert result.exit_code == 1
    assert "did not answer" in result.output


def test_the_config_option_has_its_short_form_and_env_var(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = tmp_path / "elsewhere.toml"
    _ = config.write_text('[[sources]]\nid = "stc"\nurl = "https://nsi.example/rest"\n', encoding="utf-8")
    assert runner.invoke(app, ["sources", "-c", str(config)]).output.startswith("stc\t")
    monkeypatch.setenv("SDMXLIB_MIGRATE_CONFIG", str(config))
    assert runner.invoke(app, ["sources"]).output.startswith("stc\t")


def test_an_unknown_source_is_refused(tmp_path: Path) -> None:
    config = tmp_path / "sources.toml"
    _ = config.write_text('[[sources]]\nid = "stc"\nurl = "https://nsi.example/rest"\n', encoding="utf-8")
    result = runner.invoke(app, ["pull", "nope", "--config", str(config), "--pulls", str(tmp_path)])
    assert result.exit_code == 2
    assert "not in the sources file: nope" in result.output


def test_assess_writes_a_workbook_and_summary_per_source(tmp_path: Path) -> None:
    _ = pull_fixture(tmp_path / "pulls")
    config = _fixture_config(tmp_path)
    args = ["assess", "-c", str(config), "--pulls", str(tmp_path / "pulls"), "--out", str(tmp_path / "out")]
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    run = tmp_path / "out" / _RUN_1
    assert (run / "decisions-fixture.xlsx").is_file()
    assert (run / "summary.json").is_file()
    assert "fixture: 15 artefacts; 14 decision, 23 automatic, 5 other" in result.output
    assert "run " not in result.output


def _fixture_config(tmp_path: Path) -> Path:
    config = tmp_path / "sources.toml"
    toml = (
        '[[sources]]\nid = "fixture"\nurl = "https://nsi.example/rest"\ntest_agencies = ["TEST"]\nprofile = "dotstat"\n'
    )
    _ = config.write_text(toml, encoding="utf-8")
    names = '"CA1.QOL" = { en = "Quality of life" }\n"CA1:AGENCIES" = { en = "AGENCIES" }\n'
    _ = (tmp_path / "agencies.toml").write_text(names, encoding="utf-8")
    return config


def test_answers_carry_into_a_new_runs_workbook_with_from(tmp_path: Path) -> None:
    config = _fixture_config(tmp_path)
    pulls = tmp_path / "pulls"
    _ = pull_fixture(pulls)
    base = ["assess", "-c", str(config), "--pulls", str(pulls), "--out", str(tmp_path / "out")]
    assert runner.invoke(app, base).exit_code == 0
    first = tmp_path / "out" / _RUN_1
    fill(
        first / "decisions-fixture.xlsx",
        "Decisions",
        "fixture:fmr.id-case@urn:sdmx:org.sdmx.infomodel.codelist.Codelist=STC:CL_mixed(1.0)",
        Choice="accept",
    )
    _ = pull_fixture(pulls, when=datetime(2026, 11, 26, tzinfo=UTC))
    assert runner.invoke(app, [*base, "--from", str(first)]).exit_code == 0
    second = tmp_path / "out" / _RUN_2 / "decisions-fixture.xlsx"
    assert (
        cell(
            second,
            "Decisions",
            "fixture:fmr.id-case@urn:sdmx:org.sdmx.infomodel.codelist.Codelist=STC:CL_mixed(1.0)",
            "Choice",
        )
        == "accept"
    )


def test_assess_without_a_pull_says_how_to_pull(tmp_path: Path) -> None:
    result = runner.invoke(app, ["assess", "-c", str(_fixture_config(tmp_path)), "--pulls", str(tmp_path)])
    assert result.exit_code == 2
    assert "sdmxlib-migrate pull fixture" in result.output


def test_an_answered_workbook_applies_end_to_end(tmp_path: Path) -> None:
    config = _fixture_config(tmp_path)
    pulls = tmp_path / "pulls"
    _ = pull_fixture(pulls)
    out = tmp_path / "out"
    assert runner.invoke(app, ["assess", "-c", str(config), "--pulls", str(pulls), "--out", str(out)]).exit_code == 0
    book = out / _RUN_1 / "decisions-fixture.xlsx"
    answered = (
        "version.non-final",
        "fmr.actual-constraint",
        "fmr.version-increment",
        "fmr.id-case",
        "fmr.legacy-reference",
    )
    for policy in answered:
        key = f"fixture:{policy}:policy"
        fill(book, "Policies", key, Choice=str(cell(book, "Policies", key, "Recommended")))
    fill(book, "Policies", "fixture:version.external:policy", Choice="leave")
    applied = tmp_path / "applied"
    result = runner.invoke(app, ["apply", str(book), "-c", str(config), "--pulls", str(pulls), "--out", str(applied)])
    assert result.exit_code == 0, result.output
    # MSD_A's reference to STC:FN_CONCEPTS(1.0) is left at its two-part version, so
    # fmr.legacy-reference (omit) leaves MSD_A out with the other four.
    assert result.output.startswith("fixture for fmr-12.5.0: 10 migrated, 5 left out")
    source = applied / _RUN_1 / "fixture"
    assert (source / "apply.json").is_file()
    assert (source / "renames.csv").is_file()
    assert "  identity: 1 kept, 9 changed (1 id, 9 version)" in result.output
    assert (source / "structures" / "Codelist" / "STC~CL_MIXED~1.0.0.xml").is_file()


def test_apply_refuses_open_questions_naming_each(tmp_path: Path) -> None:
    config = _fixture_config(tmp_path)
    pulls = tmp_path / "pulls"
    _ = pull_fixture(pulls)
    out = tmp_path / "out"
    assert runner.invoke(app, ["assess", "-c", str(config), "--pulls", str(pulls), "--out", str(out)]).exit_code == 0
    book = out / _RUN_1 / "decisions-fixture.xlsx"
    result = runner.invoke(app, ["apply", str(book), "-c", str(config), "--pulls", str(pulls), "--out", str(tmp_path)])
    assert result.exit_code == 2
    assert "Policies: fixture:version.non-final:policy is not answered (3 questions follow it)" in result.output


def test_apply_refuses_a_workbook_from_another_sdmxlib(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = _fixture_config(tmp_path)
    pulls = tmp_path / "pulls"
    _ = pull_fixture(pulls)
    out = tmp_path / "out"
    assert runner.invoke(app, ["assess", "-c", str(config), "--pulls", str(pulls), "--out", str(out)]).exit_code == 0
    book = out / _RUN_1 / "decisions-fixture.xlsx"
    monkeypatch.setattr(cli, "sdmxlib_version", lambda: "9.9.9")
    result = runner.invoke(app, ["apply", str(book), "-c", str(config), "--pulls", str(pulls)])
    assert result.exit_code == 2
    assert f"answered against sdmxlib {_SDMXLIB}; this is 9.9.9" in result.output


def test_apply_refuses_a_workbook_answered_for_another_target(tmp_path: Path) -> None:
    config = _fixture_config(tmp_path)
    pulls = tmp_path / "pulls"
    _ = pull_fixture(pulls)
    out = tmp_path / "out"
    assert runner.invoke(app, ["assess", "-c", str(config), "--pulls", str(pulls), "--out", str(out)]).exit_code == 0
    book = out / _RUN_1 / "decisions-fixture.xlsx"
    _ = config.write_text('[target]\nkind = "sdmx"\n' + config.read_text(encoding="utf-8"), encoding="utf-8")
    result = runner.invoke(app, ["apply", str(book), "-c", str(config), "--pulls", str(pulls)])
    assert result.exit_code == 2
    assert "answered for fmr-12.5.0; sdmx-3.0 is configured" in result.output


def test_verify_refuses_a_target_that_is_not_fmr(tmp_path: Path) -> None:
    config = _fixture_config(tmp_path)
    _ = config.write_text('[target]\nkind = "sdmx"\n' + config.read_text(encoding="utf-8"), encoding="utf-8")
    pulls = tmp_path / "pulls"
    _ = pull_fixture(pulls)
    result = runner.invoke(app, ["verify", "-c", str(config), "--pulls", str(pulls), "--out", str(tmp_path / "v")])
    assert result.exit_code == 2
    assert "loading needs an FMR target; sdmx-3.0 is configured" in result.output


def test_from_finds_each_sources_latest_run_under_a_directory_of_runs(tmp_path: Path) -> None:
    config = _fixture_config(tmp_path)
    pulls = tmp_path / "pulls"
    _ = pull_fixture(pulls)
    out = tmp_path / "out"
    base = ["assess", "-c", str(config), "--pulls", str(pulls), "--out", str(out)]
    assert runner.invoke(app, base).exit_code == 0
    first = out / _RUN_1 / "decisions-fixture.xlsx"
    fill(
        first,
        "Decisions",
        "fixture:fmr.id-case@urn:sdmx:org.sdmx.infomodel.codelist.Codelist=STC:CL_mixed(1.0)",
        Choice="accept",
    )
    _ = pull_fixture(pulls, when=datetime(2026, 11, 26, tzinfo=UTC))
    result = runner.invoke(app, [*base, "--from", str(out)])
    assert result.exit_code == 0, result.output
    assert f"answers carried from {first}" in result.output
    second = out / _RUN_2 / "decisions-fixture.xlsx"
    assert (
        cell(
            second,
            "Decisions",
            "fixture:fmr.id-case@urn:sdmx:org.sdmx.infomodel.codelist.Codelist=STC:CL_mixed(1.0)",
            "Choice",
        )
        == "accept"
    )


def _answered_workbook(tmp_path: Path) -> tuple[Path, Path, Path]:
    # The fixture assessed, its workbook answered as the end-to-end test answers it: config, pulls, workbook.
    config = _fixture_config(tmp_path)
    pulls = tmp_path / "pulls"
    _ = pull_fixture(pulls)
    out = tmp_path / "out"
    assert runner.invoke(app, ["assess", "-c", str(config), "--pulls", str(pulls), "--out", str(out)]).exit_code == 0
    book = out / _RUN_1 / "decisions-fixture.xlsx"
    for policy in (
        "version.non-final",
        "fmr.actual-constraint",
        "fmr.version-increment",
        "fmr.id-case",
        "fmr.legacy-reference",
    ):
        key = f"fixture:{policy}:policy"
        fill(book, "Policies", key, Choice=str(cell(book, "Policies", key, "Recommended")), Decided_by="GG")
    fill(book, "Policies", "fixture:version.external:policy", Choice="leave")
    return config, pulls, book


def test_an_exported_answers_file_applies_as_its_workbook_does(tmp_path: Path) -> None:
    config, pulls, book = _answered_workbook(tmp_path)
    base = ["-c", str(config), "--pulls", str(pulls)]
    exported = runner.invoke(app, ["answers", str(book), *base])
    assert exported.exit_code == 0, exported.output
    answers = book.with_name("answers-fixture.toml")
    assert exported.output.startswith("fixture: 6 policies and 0 questions answered")
    assert 'decided_by = "GG"' in answers.read_text(encoding="utf-8")
    from_book = runner.invoke(app, ["apply", str(book), *base, "--out", str(tmp_path / "a")])
    from_file = runner.invoke(app, ["apply", str(answers), *base, "--out", str(tmp_path / "b")])
    assert from_file.exit_code == 0, from_file.output
    assert from_file.output.replace(str(tmp_path / "b"), "") == from_book.output.replace(str(tmp_path / "a"), "")


def test_assess_carries_from_an_answers_file_and_refuses_one_its_workbook_contradicts(tmp_path: Path) -> None:
    config, pulls, book = _answered_workbook(tmp_path)
    base = ["-c", str(config), "--pulls", str(pulls)]
    assert runner.invoke(app, ["answers", str(book), *base]).exit_code == 0
    kept = tmp_path / "kept"
    kept.mkdir()
    _ = (kept / "answers-fixture.toml").write_bytes(book.with_name("answers-fixture.toml").read_bytes())
    _ = pull_fixture(pulls, when=datetime(2026, 11, 26, tzinfo=UTC))
    again = [*base, "--out", str(tmp_path / "again"), "--from"]
    carried = runner.invoke(app, ["assess", *again, str(kept)])
    assert carried.exit_code == 0, carried.output
    assert "answers carried from" in carried.output
    renewed = tmp_path / "again" / _RUN_2 / "decisions-fixture.xlsx"
    assert cell(renewed, "Policies", "fixture:version.external:policy", "Choice") == "leave"
    # Both beside each other and answering differently: neither is taken over the other.
    fill(book, "Policies", "fixture:version.external:policy", Choice="")
    contradicted = runner.invoke(app, ["assess", *again, str(book.parent)])
    assert contradicted.exit_code == 2
    assert "answer differently" in contradicted.output


def test_a_catalogue_beside_the_sources_file_answers_every_source(tmp_path: Path) -> None:
    config = _fixture_config(tmp_path)
    policies = {
        "version.non-final": "draft",
        "fmr.actual-constraint": "omit",
        "fmr.version-increment": "renumber",
        "fmr.id-case": "rename",
        "fmr.legacy-reference": "omit",
        "version.external": "leave",
    }
    rows = "".join(
        f'[policies."{rule}:policy"]\nchoice = "{option}"\ndecided_by = "board"\n' for rule, option in policies.items()
    )
    _ = (tmp_path / "answers-catalogue.toml").write_text(f'format = "1"\n{rows}', encoding="utf-8")
    pulls = tmp_path / "pulls"
    _ = pull_fixture(pulls)
    base = ["-c", str(config), "--pulls", str(pulls)]
    assert runner.invoke(app, ["assess", *base, "--out", str(tmp_path / "out")]).exit_code == 0
    book = tmp_path / "out" / _RUN_1 / "decisions-fixture.xlsx"
    assert cell(book, "Policies", "fixture:version.external:policy", "Decided by") == "board"
    applied = runner.invoke(app, ["apply", str(book), *base, "--out", str(tmp_path / "applied")])
    assert applied.exit_code == 0, applied.output
    exported = runner.invoke(app, ["answers", str(book), *base])
    assert exported.output.startswith("fixture: 0 policies and 0 questions answered"), exported.output
    report = runner.invoke(app, ["catalogue", *base, "--out", str(tmp_path / "catalogue")])
    assert report.exit_code == 0, report.output
    assert report.output.startswith("1 sources: 0 questions asked in more than one")
