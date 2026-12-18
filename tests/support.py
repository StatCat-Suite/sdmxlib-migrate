"""A small assessment, and a way to answer its workbook as a person would in Excel."""

import zipfile
from datetime import UTC, datetime
from pathlib import Path

import openpyxl
from lxml import etree
from openpyxl.cell.cell import Cell
from openpyxl.worksheet.worksheet import Worksheet
from sdmxlib import SdmxUrn

from sdmxlib_migrate.assessment import (
    Assessment,
    Change,
    Option,
    Other,
    Policy,
    Question,
    Rule,
    Run,
    Status,
)

_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"

DSD = SdmxUrn.parse("urn:sdmx:org.sdmx.infomodel.datastructure.DataStructure=STC:DSD_A(1.0)")
FLOW = SdmxUrn.parse("urn:sdmx:org.sdmx.infomodel.datastructure.Dataflow=STC:DF_A(1.0)")
CENSUS_FLOW = SdmxUrn.parse("urn:sdmx:org.sdmx.infomodel.datastructure.Dataflow=STC_CENSUS:DF_C(1.0)")
MSD = SdmxUrn.parse("urn:sdmx:org.sdmx.infomodel.metadatastructure.MetadataStructure=STC:MSD_A(1.0)")

DRAFT = Option("draft", "Draft", "Version gets a -draft extension")
FINAL = Option("final", "Final", "Treated as final")
SKIP = Option("skip", "Leave out", "Not migrated")


def run(id: str = "run-1") -> Run:
    return Run(id, datetime(2026, 11, 25, tzinfo=UTC), "0.89.0", "12.5.0", ("demo", "census"))


def assessment(run_id: str = "run-1") -> Assessment:
    return Assessment(
        run=run(run_id),
        rules=(
            Rule("version.semver", "X.Y becomes X.Y.0", "3.0 versions are semantic.", "sdmxlib"),
            Rule("version.non-final", "Non-final artefacts", "3.0 has no isFinal.", "sdmxlib"),
            Rule("msd.remodel", "2.1 MSD", "Targets are gone in 3.0.", "sdmxlib"),
            Rule(
                "codelist.parent-ncname",
                "Parent not an NCName",
                "3.0.0 XSD cannot hold it.",
                "sdmxlib",
                "https://github.com/StatCat-Suite/sdmxlib/issues/398",
            ),
        ),
        policies=(
            Policy("policy.non-final", "demo", "version.non-final", "Non-final become?", (DRAFT, FINAL), "draft", 2),
            Policy("census.non-final", "census", "version.non-final", "Non-final become?", (DRAFT, FINAL), "final", 1),
        ),
        changes=(Change("change.semver.DSD_A", "demo", DSD, "version.semver", "version", "1.0", "1.0.0"),),
        questions=(
            Question(
                "q.non-final.DSD_A",
                "demo",
                DSD,
                "version.non-final",
                "DSD_A is not final",
                (DRAFT, FINAL),
                "draft",
                policy="policy.non-final",
            ),
            Question(
                "q.non-final.DF_A",
                "demo",
                FLOW,
                "version.non-final",
                "DF_A is not final",
                (DRAFT, FINAL),
                "draft",
                policy="policy.non-final",
            ),
            Question("q.msd.MSD_A", "demo", MSD, "msd.remodel", "How to remodel MSD_A?", (FINAL, SKIP), None),
            Question(
                "census.non-final.DF_C",
                "census",
                CENSUS_FLOW,
                "version.non-final",
                "DF_C is not final",
                (DRAFT, FINAL),
                "final",
                policy="census.non-final",
            ),
        ),
        others=(
            Other(
                "other.parent.CL_X",
                "demo",
                None,
                "codelist.parent-ncname",
                Status.BLOCKED,
                "28 codes",
                "https://github.com/StatCat-Suite/sdmxlib/issues/398",
            ),
        ),
    )


def _sheet(book: openpyxl.Workbook, title: str) -> Worksheet:
    sheet = book[title]
    assert isinstance(sheet, Worksheet)
    return sheet


def fill(path: Path, sheet: str, key: str, **cells: str) -> None:
    """Type into the row with this key, by header (`Decided_by` for "Decided by").

    Raises:
        AssertionError: When the sheet has no row with this key.
    """
    book = openpyxl.load_workbook(path)
    rows = _sheet(book, sheet)
    headers = [cell.value for cell in rows[1]]
    for row in rows.iter_rows(min_row=2):
        if row[headers.index("Key")].value == key:
            for header, value in cells.items():
                target = row[headers.index(header.replace("_", " "))]
                assert isinstance(target, Cell)
                target.value = value
            book.save(path)
            return
    msg = f"no row {key!r} on {sheet}"
    raise AssertionError(msg)


def reverse_rows(path: Path, sheet: str) -> None:
    # What sorting a sheet in Excel does to row positions.
    book = openpyxl.load_workbook(path)
    rows = _sheet(book, sheet)
    data = [[cell.value for cell in row] for row in rows.iter_rows(min_row=2)]
    for row, values in zip(rows.iter_rows(min_row=2), reversed(data), strict=True):
        for target, value in zip(row, values, strict=True):
            assert isinstance(target, Cell)
            target.value = value
    book.save(path)


def _sheet_xml(path: Path, sheet: int) -> etree._Element:
    with zipfile.ZipFile(path) as archive:
        return etree.fromstring(archive.read(f"xl/worksheets/sheet{sheet}.xml"))


def links(path: Path, sheet: int) -> set[str]:
    """The cells of one sheet (1-based position) that carry a hyperlink.

    Args:
        path: The workbook.
        sheet: The sheet's position, 1-based.

    Returns:
        The linked cell references.
    """
    return {str(link.get("ref")) for link in _sheet_xml(path, sheet).iter(f"{{{_MAIN}}}hyperlink")}


def dropdowns(path: Path, sheet: int) -> dict[str, str]:
    """The list validations of one sheet, read from its XML (openpyxl types them as `Any`).

    Args:
        path: The workbook.
        sheet: The sheet's position, 1-based.

    Returns:
        Each validation's cell ranges mapped to its list formula.
    """
    with zipfile.ZipFile(path) as archive:
        root = etree.fromstring(archive.read(f"xl/worksheets/sheet{sheet}.xml"))
    return {str(v.get("sqref")): "".join(v.itertext()) for v in root.iter(f"{{{_MAIN}}}dataValidation")}


def cell(path: Path, sheet: str, key: str, header: str) -> object:
    book = openpyxl.load_workbook(path)
    rows = _sheet(book, sheet)
    headers = [c.value for c in rows[1]]
    for row in rows.iter_rows(min_row=2):
        if row[headers.index("Key")].value == key:
            return row[headers.index(header)].value
    msg = f"no row {key!r} on {sheet}"
    raise AssertionError(msg)
