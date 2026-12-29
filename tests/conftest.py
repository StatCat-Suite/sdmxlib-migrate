from pathlib import Path

import pytest

from sdmxlib_migrate import cli


@pytest.fixture
def directories(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Where assess writes its runs and registries are copied: fixed paths, each test's own.
    monkeypatch.setattr(cli, "DEFAULT_ASSESS", tmp_path / "out")
    monkeypatch.setattr(cli, "DEFAULT_HELD", tmp_path / "held")
