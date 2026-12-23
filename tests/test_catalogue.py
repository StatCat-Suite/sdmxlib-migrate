from datetime import UTC, datetime
from pathlib import Path

import attrs
import msgspec
import pytest
import sdmxlib as sl

from sdmxlib_migrate.answers import CATALOGUE, Answer, Answers, Catalogue, inherit, load_catalogue
from sdmxlib_migrate.assess import Subject, assess
from sdmxlib_migrate.catalogue import CatalogueReport, ConflictError, Member, blocking, catalogue_report, catalogue_text
from sdmxlib_migrate.config import Fmr
from sdmxlib_migrate.holdings import Holdings, read_holdings
from tests.fixture import NAMES, SOURCE, pull_fixture

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 18, tzinfo=UTC)
NONE = Catalogue(Path(CATALOGUE), {}, {}, frozenset())


def members(tmp_path: Path, answered: dict[str, str] | None = None) -> list[Member]:
    # The fixture, and a copy of it as another source that names CL_A differently.
    fixture = read_holdings(pull_fixture(tmp_path))
    first, *rest = fixture.message.codelists
    renamed = attrs.evolve(first, name=sl.InternationalString.of({"en": "Renamed in the other source"}))
    copy = Holdings("other", fixture.pull, attrs.evolve(fixture.message, codelists=[renamed, *rest]))
    read: list[Member] = []
    # `answered` gives each source's answer to one question, by its catalogue key.
    given: dict[str, str] = {} if answered is None else answered
    for source, holdings in ((SOURCE, fixture), (msgspec.structs.replace(SOURCE, id="other"), copy)):
        assessment = assess([Subject(source, holdings, NAMES)], sdmxlib="0.93.0")
        questions = {f"{source.id}:{key}": Answer(option) for key, option in given.items()}
        own = Answers(assessment.run.id, source.id, {}, questions, frozenset())
        read.append(Member(holdings, assessment, inherit(own, NONE, assessment)))
    return read


def report(read: list[Member], registries: dict[str, Fmr] | None = None) -> CatalogueReport:
    return catalogue_report(read, NONE, {} if registries is None else registries, NOW)


def test_every_question_both_sources_ask_is_shared_and_agrees_while_unanswered(tmp_path: Path) -> None:
    read = members(tmp_path)
    shared = report(read).shared
    assert len(shared) == len(read[0].assessment.questions)
    assert not any(s.disagree for s in shared)
    assert all(set(s.answers) == {"fixture", "other"} for s in shared)


def test_a_question_answered_differently_is_reported(tmp_path: Path) -> None:
    question = next(q for q in members(tmp_path / "a")[0].assessment.questions if len(q.options) > 1)
    key = question.key.removeprefix("fixture:")
    first, second = question.options[0].id, question.options[1].id
    read = members(tmp_path / "b", {key: first})
    read[1] = Member(read[1].holdings, read[1].assessment, members(tmp_path / "c", {key: second})[1].answers)
    (shared,) = [s for s in report(read).shared if s.key == key]
    assert shared.answers == {"fixture": first, "other": second}
    assert shared.disagree


def test_an_artefact_held_differently_blocks_only_a_registry_receiving_both(tmp_path: Path) -> None:
    registries = {"both": Fmr(url="https://a.example"), "apart": Fmr(url="https://b.example", sources=("fixture",))}
    (conflict,) = report(members(tmp_path), registries).conflicts
    assert conflict.urn.endswith("STC:CL_A(1.0)")
    assert conflict.differ == {"other": ("Codelist.name (text)",)}
    assert conflict.registries == ("both",)


def test_a_blocking_conflict_is_an_error_naming_it_and_drift_is_not(tmp_path: Path) -> None:
    read = members(tmp_path)
    apart = {"apart": Fmr(url="https://b.example", sources=("fixture",))}
    assert blocking(report(read, apart)) is None
    err = blocking(report(read, {"both": Fmr(url="https://a.example"), **apart}))
    assert isinstance(err, ConflictError)
    assert str(err).startswith("1 artefacts are held differently by sources one registry receives")
    assert "nothing chooses between them" in str(err)
    assert "STC:CL_A(1.0) (fixture, other to both)" in str(err)


def test_the_catalogue_template_parses_and_answers_nothing_until_uncommented(tmp_path: Path) -> None:
    read = members(tmp_path)
    text = catalogue_text(report(read), read, NONE)
    path = tmp_path / CATALOGUE
    _ = path.write_text(text, encoding="utf-8")
    assert load_catalogue(path).policies == {}
    key = report(read).shared[0].key
    assert f'# [questions."{key}"]' in text


def test_catalogue_entries_no_source_asks_are_stale(tmp_path: Path) -> None:
    path = tmp_path / CATALOGUE
    _ = path.write_text('format = "1"\n[questions."gone@urn:x"]\nchoice = "keep"\n', encoding="utf-8")
    assert catalogue_report(members(tmp_path), load_catalogue(path), {}, NOW).stale == ("gone@urn:x",)
