import csv
import io
from pathlib import Path

import pytest

from sdmxlib_migrate.apply import Action
from sdmxlib_migrate.renames import COLUMNS, Part, Rename, renames, renames_csv, write_renames
from tests.test_load import migration

pytestmark = pytest.mark.unit
CODELIST = "urn:sdmx:org.sdmx.infomodel.codelist.Codelist="


def by_source(tmp_path: Path, *, accept_case: bool = False) -> dict[str, Rename]:
    return {r.source.split("=", 1)[1]: r for r in renames(migration(tmp_path, accept_case=accept_case).report).renames}


def test_each_source_artefact_maps_to_its_identity_in_the_target_or_why_not(tmp_path: Path) -> None:
    mapped = by_source(tmp_path)
    assert mapped["STC:CL_A(1.0)"].target == f"{CODELIST}STC:CL_A(1.0.0)"
    assert mapped["STC:CL_A(1.0)"].changed == (Part.VERSION,)
    assert mapped["SDMX:AGENCIES(1.0)"].changed == ()
    left = mapped["TEST:CL_T(1.0)"]
    assert (left.action, left.target, left.changed) == (Action.LEFT_OUT, None, ())
    assert left.reason.startswith("agency.omitted: maintained by TEST")


def test_an_id_fmr_upper_cases_maps_to_what_fmr_holds_not_what_was_sent(tmp_path: Path) -> None:
    report = migration(tmp_path, accept_case=True).report
    (applied,) = [a for a in report.applied if a.source.endswith("STC:CL_mixed(1.0)")]
    assert applied.urn == f"{CODELIST}STC:CL_mixed(1.0.0)"
    assert applied.held == f"{CODELIST}STC:CL_MIXED(1.0.0)"
    (mapped,) = [r for r in renames(report).renames if r.source == applied.source]
    assert mapped.target == applied.held
    assert mapped.changed == (Part.ID, Part.VERSION)


def test_the_summary_counts_by_agency_and_class(tmp_path: Path) -> None:
    summary = renames(migration(tmp_path).report).summary
    assert (summary["SDMX"]["AgencyScheme"].kept, summary["SDMX"]["AgencyScheme"].renamed) == (1, 0)
    assert summary["TEST"]["Codelist"].left_out == 1
    assert summary["STC"]["Codelist"].renamed == 5


def test_the_csv_has_a_row_per_source_artefact(tmp_path: Path) -> None:
    mapped = renames(migration(tmp_path).report)
    write_renames(mapped, tmp_path / "out")
    rows = list(csv.reader(io.StringIO((tmp_path / "out" / "renames.csv").read_text(encoding="utf-8"))))
    assert tuple(rows[0]) == COLUMNS
    assert len(rows) - 1 == len(mapped.renames)
    (mixed,) = [row for row in rows if row[0].endswith("STC:CL_mixed(1.0)")]
    assert mixed[1:4] == ["migrated", f"{CODELIST}STC:CL_MIXED(1.0.0)", "id;version"]
    assert renames_csv(mapped) == (tmp_path / "out" / "renames.csv").read_text(encoding="utf-8")
    assert (tmp_path / "out" / "renames.json").is_file()
