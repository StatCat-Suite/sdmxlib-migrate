"""What a source's software does beyond SDMX, by profile: plain SDMX by default.

A source with no profile is read as SDMX alone: a 501 is a failed pull, no
annotation is a reference, and annotations are not counted. A profile adds
what one kind of software is known to do:

- `dotstat`, .Stat Suite's NSI web service and Data Explorer: NSI v8.19
  answers 501 for the resources it does not implement (attachment
  constraints, processes, reporting taxonomies), so it holds none; a DSD's
  `METADATA` annotation holds its MSD's URN as its title; and .Stat acts on
  several annotations (ORDER, NOT_DISPLAYED, LAYOUT_*, NonProductionDataflow …),
  which each have to survive the move and still mean the same to .Stat.
"""

from attrs import frozen

from sdmxlib_migrate.config import Profile


@frozen
class Conventions:
    """What the software serving a source does beyond SDMX."""

    not_implemented_holds_none: bool
    """A 501 means the source holds none of the resource, as a 404 does."""
    annotation_refs: frozenset[str]
    """Annotation types whose title is a reference to another artefact (`sl.migration.plan`)."""
    annotation_census: bool
    """Report each annotation type in use (`rules.ANNOTATION`): its software acts on some."""


PLAIN = Conventions(not_implemented_holds_none=False, annotation_refs=frozenset(), annotation_census=False)
DOTSTAT = Conventions(not_implemented_holds_none=True, annotation_refs=frozenset({"METADATA"}), annotation_census=True)
_BY_PROFILE = {Profile.DOTSTAT: DOTSTAT}


def conventions(profile: Profile | None) -> Conventions:
    """The conventions a source's profile names.

    Args:
        profile: The source's profile; None for plain SDMX.

    Returns:
        Its conventions.
    """
    return PLAIN if profile is None else _BY_PROFILE[profile]
