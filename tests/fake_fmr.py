"""A fake FMR behind an httpx2 mock transport, doing what FMR 12.5.0 was seen to do.

- A submission (one artefact, SDMX-ML 3.0, as `sl.FmrRegistry.submit` sends
  it) is read with sdmxlib. An Actual DataConstraint is refused, and so is a
  final codelist version that removes codes from the final version before
  it, short of the next major.
- What references an artefact it refused is refused in turn, naming it, or
  with `items`, naming an item of it (`Code=STC:CL_B(1.1.0).X`) as FMR does
  for a reference to a concept or code.
- Resubmitting what it already holds answers with no `SubmissionResult`.
- Under `APPEND` it refuses, with an `Error` and a 400, what it holds with
  other content, and any version of what it holds at a stable version.
- It refuses a stable version lower than the highest stable version it
  holds of the artefact in the same major, under either action.
- A submission of several artefacts (`granularity="message"`) is judged
  against what it held before it, so versions of one artefact sent together
  do not refuse each other; any of it refused refuses the whole, with an
  `Error` and a 400, and nothing of it is held.
- A `REPLACE` of `SDMX:AGENCIES` adds the agencies sent to the ones it
  declares. `shipped` is a fake holding that scheme, as every FMR does.
- It does not check that an artefact's agency is declared.
- It serves what it holds through SDMX REST 2.0, an id with lower-case
  letters upper-cased, except an id in `unreadable`, which it answers 422.
  A query for every artefact of a resource (`structure/codelist/*/*/*`)
  answers them in one message, or 404 when it holds none.
"""

import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

import httpx2
import sdmxlib as sl
from attrs import define, field

from sdmxlib_migrate.assess import Against
from sdmxlib_migrate.config import Fmr
from sdmxlib_migrate.holdings import read_holdings
from sdmxlib_migrate.pull import pull_registry

FMR = Fmr(url="http://127.0.0.1:8180")
_REGISTRY = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<message:RegistryInterface xmlns:message="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/message"'
    ' xmlns:com="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/common"'
    ' xmlns:reg="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/registry">'
    "<message:Header><message:ID>IDREF1</message:ID><message:Test>false</message:Test>"
    '<message:Prepared>2026-11-25T00:00:00Z</message:Prepared><message:Sender id="Unknown"/></message:Header>'
    "<message:SubmitStructureResponse>{results}</message:SubmitStructureResponse></message:RegistryInterface>"
)
_RESULT = (
    "<reg:SubmissionResult><reg:SubmittedStructure><reg:MaintainableObject><URN>{urn}</URN>"
    '</reg:MaintainableObject></reg:SubmittedStructure><reg:StatusMessage status="{status}">{text}'
    "</reg:StatusMessage></reg:SubmissionResult>"
)
ML30 = "application/vnd.sdmx.structure+xml; version=3.0.0"
_ERROR = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<mes:Error xmlns:mes="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/message"'
    ' xmlns:com="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/common">'
    '<mes:ErrorMessage code="100"><com:Text>{text}</com:Text></mes:ErrorMessage></mes:Error>'
)
#: A version FMR takes as stable: three parts, major 1 or more, no suffix.
_STABLE = re.compile(r"[1-9]\d*\.\d+\.\d+")
AGENCIES: Key = ("SDMX", "AGENCIES", "1.0")


def registry_response(urn: str, status: str | None, text: str = "") -> bytes:
    """A `RegistryInterface` reply: one result, or none at all for "unchanged".

    Args:
        urn: The artefact submitted.
        status: `Success`, `Failure`, or None for no result.
        text: FMR's message.

    Returns:
        The reply.
    """
    message = "" if text == "" else f"<com:Text>{text}</com:Text>"
    results = "" if status is None else _RESULT.format(urn=urn, status=status, text=message)
    return _REGISTRY.format(results=results).encode()


type Key = tuple[str, str, str]
#: The item class of each item scheme the fixture references items of.
_ITEMS = {"Codelist": "Code", "ConceptScheme": "Concept"}


def _major(version: str) -> int:
    return int(version.split(".", 1)[0])


@define
class FakeFmr:
    """What the fake holds."""

    held: dict[Key, tuple[str, bytes]] = field(factory=dict)
    refused: set[str] = field(factory=set)
    submissions: int = 0
    items: bool = False
    unreadable: frozenset[str] = frozenset()
    actions: dict[str, str] = field(factory=dict)
    """The action each artefact was last submitted under, by its URN as sent."""
    failing: frozenset[str] = frozenset()
    """Resources whose query for every artefact it answers with a 500."""

    def hold(self, artefact: sl.MaintainableArtefact) -> None:
        """Hold an artefact, as one loaded before.

        Args:
            artefact: What it holds.
        """
        body = sl.to_xml(sl.StructureMessage.containing(artefact), version="3.0", validate=False)
        self.held[artefact.agency_id, artefact.id.upper(), artefact.version] = (artefact.id, body)

    def transport(self) -> httpx2.MockTransport:
        """The fake as a transport for `fmr.connect`.

        Returns:
            The transport.
        """
        return httpx2.MockTransport(self.handle)

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        """Answer one request.

        Args:
            request: The request.

        Returns:
            What FMR would answer.
        """
        if request.method == "POST":
            return self._submit(request.content, request.headers["ACTION"])
        if request.url.path == "/ws/fusion/info/product":
            return httpx2.Response(200, json={"Version": "12.5.0"})
        parts = request.url.path.split("/")
        resource, agency, id, version = parts[parts.index("structure") + 1 :]
        if (agency, id, version) == ("*", "*", "*"):
            return self._every(resource)
        if id.upper() in self.unreadable:
            return httpx2.Response(422)
        found = self.held.get((agency, id.upper(), version))
        if found is None:
            return httpx2.Response(404)
        return httpx2.Response(200, content=_served(*found), headers={"content-type": ML30})

    def _every(self, resource: str) -> httpx2.Response:
        # Every artefact of one resource, as one message.
        if resource in self.failing:
            return httpx2.Response(500, text="Internal Server Error")
        served: list[sl.MaintainableArtefact] = []
        for found in self.held.values():
            message = sl.read(_served(*found), strict=False)
            assert isinstance(message, sl.StructureMessage)
            served.extend(a for a in message.all_artefacts() if a.urn.artefact_class.lower() == resource)
        if len(served) == 0:
            return httpx2.Response(404)
        body = sl.to_xml(sl.StructureMessage.containing(*served), version="3.0", validate=False)
        return httpx2.Response(200, content=body, headers={"content-type": ML30})

    def _codes_removed(self, codelist: sl.Codelist) -> str | None:
        # The version FMR would expect, when this one removes codes from the final version before it.
        codes = {code.id for code in codelist.codes}
        for (agency, id, version), (_, body) in self.held.items():
            if (agency, id) != (codelist.agency_id, codelist.id.upper()) or "-" in version:
                continue
            if _major(version) != _major(codelist.version) or sl.version_key(version) >= sl.version_key(
                codelist.version
            ):
                continue
            earlier = sl.read(body)
            assert isinstance(earlier, sl.StructureMessage)
            (before,) = earlier.codelists
            if not {code.id for code in before.codes} <= codes:
                return f"{_major(version) + 1}.0.0"
        return None

    def _add_agencies(self, sent: sl.AgencyScheme) -> bytes:
        # FMR's own scheme with the agencies sent that it does not declare.
        message = sl.read(self.held[AGENCIES][1])
        assert isinstance(message, sl.StructureMessage)
        (held,) = message.agency_schemes
        declared = {agency.id for agency in held.agencies}
        added = held.add([agency for agency in sent.agencies if agency.id not in declared])
        return sl.to_xml(sl.StructureMessage.containing(added), version="3.0", validate=False)

    def _submit(self, body: bytes, action: str) -> httpx2.Response:
        self.submissions += 1
        message = sl.read(body, strict=False)
        assert isinstance(message, sl.StructureMessage)
        artefacts = message.all_artefacts()
        self.actions.update((str(artefact.urn), action) for artefact in artefacts)
        if len(artefacts) > 1:
            return self._submit_whole(artefacts, action)
        (artefact,) = artefacts
        urn = str(artefact.urn)
        response = self._judge(artefact, body, action, dict(self.held))
        if _failed(response):
            self.refused.add(urn)
        return response

    def _submit_whole(self, artefacts: Sequence[sl.MaintainableArtefact], action: str) -> httpx2.Response:
        # One message: judged against what was held before it, and held only if none of it is refused.
        before = dict(self.held)
        results: list[str] = []
        for artefact in artefacts:
            body = sl.to_xml(sl.StructureMessage.containing(artefact), version="3.0", validate=False)
            response = self._judge(artefact, body, action, before)
            if _failed(response):
                self.held = before
                self.refused.update(str(a.urn) for a in artefacts)
                return httpx2.Response(400, content=_ERROR.format(text=_text(response)).encode())
            results.append(_results(response))
        return httpx2.Response(200, content=_REGISTRY.format(results="".join(results)).encode())

    def _named(self, urn: str) -> str:
        # The URN FMR names for what it could not resolve.
        parsed = sl.SdmxUrn.parse(urn)
        item = _ITEMS.get(parsed.artefact_class)
        if not self.items or item is None:
            return urn
        return urn.replace(f".{parsed.artefact_class}=", f".{item}=", 1) + ".X"

    def _refusal(self, artefact: sl.MaintainableArtefact, body: bytes) -> str | None:
        # FMR's text for a submission it refuses with a result, not an `Error`; None when it does not.
        urn = str(artefact.urn)
        missing = next((other for other in sorted(self.refused) if other.encode() in body), None)
        if missing is not None:
            return f"Could not resolve reference from structure '{urn}' to structure '{self._named(missing)}'"
        if isinstance(artefact, sl.DataConstraint) and artefact.constraint_type is sl.ConstraintType.ACTUAL:
            return "Submission of DataConstraints with Role specified as 'Actual' is not supported"
        if isinstance(artefact, sl.Codelist) and artefact.is_final:
            expected = self._codes_removed(artefact)
            if expected is not None:
                return f"Version is lower then the expected version of {expected}"
        return None

    def _judge(
        self, artefact: sl.MaintainableArtefact, body: bytes, action: str, before: Mapping[Key, object]
    ) -> httpx2.Response:
        urn = str(artefact.urn)
        refusal = self._refusal(artefact, body)
        if refusal is not None:
            return httpx2.Response(200, content=registry_response(urn, "Failure", refusal))
        key = (artefact.agency_id, artefact.id.upper(), artefact.version)
        if self.held.get(key) == (artefact.id, body):
            return httpx2.Response(200, content=registry_response(urn, None))
        if action == "APPEND" and (replaced := _replaced(artefact, before)) is not None:
            text = (
                "Can not process submission with action APPEND as it is attempting to REPLACE the structure "
                f"'{replaced}'.  Change action to REPLACE for submission to succeed."
            )
            return httpx2.Response(400, content=_ERROR.format(text=text).encode())
        if (latest := _higher(artefact, before)) is not None:
            text = (
                f"Version '{artefact.version}' is lower then the latest version '{latest}' for this the major release"
            )
            return httpx2.Response(200, content=registry_response(urn, "Failure", text))
        if isinstance(artefact, sl.AgencyScheme) and key == AGENCIES and key in self.held:
            body = self._add_agencies(artefact)
        self.held[key] = (artefact.id, body)
        # FMR's result names the URN it holds: the id upper-cased.
        held = urn.replace(f":{artefact.id}(", f":{artefact.id.upper()}(", 1)
        return httpx2.Response(200, content=registry_response(held, "Success"))


def _served(original: str, body: bytes) -> bytes:
    # What is held as FMR serves it: it renames the artefact, not the text that happens to contain its id.
    return re.sub(rf'(id="|:){re.escape(original)}([("])'.encode(), rf"\g<1>{original.upper()}\g<2>".encode(), body)


def _higher(artefact: sl.MaintainableArtefact, before: Mapping[Key, object]) -> str | None:
    # The highest stable version held of `artefact` in its major, when it is above `artefact`'s stable version.
    if _STABLE.fullmatch(artefact.version) is None:
        return None
    agency, id, major = artefact.agency_id, artefact.id.upper(), _major(artefact.version)
    above = [
        version
        for held_agency, held_id, version in before
        if (held_agency, held_id) == (agency, id)
        and _STABLE.fullmatch(version) is not None
        and _major(version) == major
        and sl.version_key(version) > sl.version_key(artefact.version)
    ]
    return max(above, key=sl.version_key) if len(above) > 0 else None


def _replaced(artefact: sl.MaintainableArtefact, before: Mapping[Key, object]) -> str | None:
    # The URN an append of `artefact` would replace: itself, held, or the highest stable version held of it.
    agency, id = artefact.agency_id, artefact.id.upper()
    if (agency, id, artefact.version) in before:
        version = artefact.version
    else:
        versions = [v for (a, i, v) in before if (a, i) == (agency, id) and _STABLE.fullmatch(v) is not None]
        if len(versions) == 0:
            return None
        version = max(versions, key=sl.version_key)
    return str(artefact.urn).replace(f":{artefact.id}({artefact.version})", f":{id}({version})", 1)


def _failed(response: httpx2.Response) -> bool:
    return b'status="Failure"' in response.content or not response.is_success


def _text(response: httpx2.Response) -> str:
    # The text of FMR's message in a reply.
    content = response.content
    found = re.search(rb"<com:Text>(.*?)</com:Text>", content)
    return "" if found is None else content[found.start(1) : found.end(1)].decode()


def _results(response: httpx2.Response) -> str:
    # The `SubmissionResult`s of a reply, to gather into one.
    content = response.content
    found = re.finditer(rb"<reg:SubmissionResult>.*?</reg:SubmissionResult>", content)
    return "".join(content[m.start() : m.end()].decode() for m in found)


def shipped(*others: str) -> FakeFmr:
    """A fake holding the `SDMX:AGENCIES` an FMR ships with, declaring its own agencies.

    Args:
        others: Agencies it declares besides SDMX and METATECH, as one loaded into before does.

    Returns:
        The fake.
    """
    agencies = [sl.Agency(id=id, name={"en": id}) for id in ("SDMX", "METATECH", *others)]
    scheme = sl.AgencyScheme("AGENCIES", "SDMX", name={"en": "SDMX Agency Scheme"}, agencies=agencies)
    body = sl.to_xml(sl.StructureMessage.containing(scheme), version="3.0", validate=False)
    return FakeFmr(held={AGENCIES: ("AGENCIES", body)})


def pulled(fake: FakeFmr, root: Path, *, when: datetime = datetime(2026, 11, 25, 12, 30, tzinfo=UTC)) -> Against:
    """Pull a fake as the registry `shared`, for a run assessed against it.

    Args:
        fake: The fake.
        root: The pulls directory.
        when: The clock's time for the pull.

    Returns:
        What it holds.
    """
    with sl.FmrRegistry(f"{FMR.url}/sdmx/v2", api="3.0", transport=fake.transport()) as registry:
        return Against("shared", read_holdings(pull_registry("shared", FMR.url, registry, root, now=lambda: when)))
