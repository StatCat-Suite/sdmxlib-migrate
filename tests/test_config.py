from pathlib import Path

import pytest

from sdmxlib_migrate.answers import answers_meta
from sdmxlib_migrate.config import (
    Config,
    ConfigError,
    Fmr,
    FmrTarget,
    Profile,
    SdmxApi,
    SdmxTarget,
    load_agency_names,
    load_config,
    parse_agency_names,
    parse_config,
)

pytestmark = pytest.mark.unit


def test_an_empty_file_is_no_sources_and_the_default_fmr() -> None:
    assert parse_config("") == Config(sources=(), fmr=Fmr())


def test_a_source_parses_with_its_defaults() -> None:
    config = parse_config('[[sources]]\nid = "stc-prod"\nurl = "https://nsi.example/rest"\n')
    (source,) = config.sources
    assert source.id == "stc-prod"
    assert source.api is SdmxApi.V2_1
    assert source.token_env is None


def test_the_api_version_parses_into_the_enum() -> None:
    config = parse_config('[[sources]]\nid = "a"\nurl = "https://nsi.example/rest"\napi = "3.0"\n')
    assert config.sources[0].api is SdmxApi.V3_0


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("url", "https://nsi.example/rest/"),  # trailing slash
        ("url", "nsi.example/rest"),  # no scheme
        ("id", "has space"),
        ("api", "2.0"),
        ("token_env", "lower_case"),
    ],
)
def test_a_malformed_field_is_refused(field: str, value: str) -> None:
    fields = {"id": "a", "url": "https://nsi.example/rest"} | {field: value}
    body = "".join(f'{key} = "{val}"\n' for key, val in fields.items())
    with pytest.raises(ConfigError, match=field):
        _ = parse_config(f"[[sources]]\n{body}")


def test_an_unknown_field_is_refused_rather_than_ignored() -> None:
    with pytest.raises(ConfigError, match="urll"):
        _ = parse_config('[[sources]]\nid = "a"\nurll = "https://nsi.example/rest"\n')


def test_two_sources_under_one_id_are_refused() -> None:
    source = '[[sources]]\nid = "a"\nurl = "https://nsi.example/rest"\n'
    with pytest.raises(ConfigError, match="more than once"):
        _ = parse_config(source * 2)


def test_a_missing_file_names_the_path(tmp_path: Path) -> None:
    missing = tmp_path / "sources.toml"
    with pytest.raises(ConfigError, match=str(missing)):
        _ = load_config(missing)


EXAMPLES = Path(__file__).parent.parent / "examples"


def test_the_example_sources_file_parses() -> None:
    parsed = load_config(EXAMPLES / "sources.toml")
    assert [source.id for source in parsed.sources] == ["siscc-demo"]
    assert parsed.sources[0].profile is Profile.DOTSTAT


def test_the_tutorial_example_parses() -> None:
    tutorial = EXAMPLES / "siscc-demo"
    parsed = load_config(tutorial / "sources.toml")
    assert [source.id for source in parsed.sources] == ["siscc-demo"]
    names = load_agency_names(tutorial / "agencies.toml")
    assert names["ABS"] == {"en": "Australian Bureau of Statistics"}
    assert all("placeholder" in name["en"] for agency, name in names.items() if agency != "ABS")
    assert answers_meta(tutorial / "answers-siscc-demo.toml").source == "siscc-demo"


def test_agency_names_parse_by_agency_and_scheme() -> None:
    names = parse_agency_names(
        '"CA1.QOL" = { en = "Quality of life", fr = "Qualité de vie" }\n"CA1:AGENCIES" = { en = "AGENCIES" }\n'
    )
    assert names == {
        "CA1.QOL": {"en": "Quality of life", "fr": "Qualité de vie"},
        "CA1:AGENCIES": {"en": "AGENCIES"},
    }


@pytest.mark.parametrize("toml", ['"CA1 QOL" = { en = "x" }\n', '"CA1.QOL" = { EN = "x" }\n'])
def test_an_agency_name_under_a_bad_key_or_language_is_refused(toml: str) -> None:
    with pytest.raises(ConfigError):
        _ = parse_agency_names(toml)


def test_no_agency_names_file_is_no_names(tmp_path: Path) -> None:
    assert load_agency_names(tmp_path / "agencies.toml") == {}


def test_the_example_agency_names_file_parses() -> None:
    assert load_agency_names(EXAMPLES / "agencies.toml") == {"ABS": {"en": "Australian Bureau of Statistics"}}


def test_the_target_is_fmr_12_5_0_unless_named() -> None:
    assert parse_config("").target == FmrTarget(release="12.5.0")
    assert parse_config('[target]\nkind = "fmr"\nrelease = "12.6.0"\n').target.label == "fmr-12.6.0"
    assert parse_config('[target]\nkind = "sdmx"\nversion = "3.1"\n').target == SdmxTarget(version="3.1")


def test_an_unknown_target_kind_is_refused() -> None:
    with pytest.raises(ConfigError, match="kind"):
        _ = parse_config('[target]\nkind = "nsi"\n')


def test_a_source_names_its_profile() -> None:
    config = parse_config('[[sources]]\nid = "a"\nurl = "https://nsi.example/rest"\nprofile = "dotstat"\n')
    assert config.sources[0].profile is Profile.DOTSTAT
    with pytest.raises(ConfigError, match="profile"):
        _ = parse_config('[[sources]]\nid = "a"\nurl = "https://nsi.example/rest"\nprofile = "nsi"\n')


def test_registries_are_named_fmrs_and_local_is_the_containers_name() -> None:
    parsed = parse_config('[registries.shared]\nurl = "https://fmr.example.ca"\ncredential_env = "SHARED_FMR"\n')
    assert parsed.registries == {"shared": Fmr(url="https://fmr.example.ca", credential_env="SHARED_FMR")}
    with pytest.raises(ConfigError, match=r"\[registries\.local\] is the local FMR's name"):
        _ = parse_config('[registries.local]\nurl = "http://127.0.0.1:8180"\n')


def test_a_registry_receives_only_sources_the_file_names() -> None:
    source = '[[sources]]\nid = "a"\nurl = "https://nsi.example/rest"\n'
    parsed = parse_config(source + '[registries.shared]\nurl = "https://fmr.example.ca"\nsources = ["a"]\n')
    assert parsed.registries["shared"].receives("a")
    assert not parsed.registries["shared"].receives("b")
    assert parsed.fmr.receives("b")
    with pytest.raises(ConfigError, match=r"\[registries\.shared\] receives b, which \[\[sources\]\] does not name"):
        _ = parse_config(source + '[registries.shared]\nurl = "https://fmr.example.ca"\nsources = ["a", "b"]\n')
