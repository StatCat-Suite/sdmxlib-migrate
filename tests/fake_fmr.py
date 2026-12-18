"""A fake FMR behind an httpx2 mock transport, doing what FMR 12.5.0 was seen to do.

- A submission (one artefact, SDMX-ML 3.0, as `sl.FmrRegistry.submit` sends
  it) is read with sdmxlib. An Actual DataConstraint is refused, and so is a
  final codelist version that removes codes from the final version before
  it, short of the next major.
- What references an artefact it refused is refused in turn, naming it, or
  with `items`, naming an item of it (`Code=STC:CL_B(1.1.0).X`) as FMR does
  for a reference to a concept or code.
- Resubmitting what it already holds answers with no `SubmissionResult`.
- It serves what it holds through SDMX REST 2.0, an id with lower-case
  letters upper-cased, except an id in `unreadable`, which it answers 422.
"""

import re

import httpx2
import sdmxlib as sl
from attrs import define, field

from sdmxlib_migrate.config import Fmr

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
            return self._submit(request.content)
        if request.url.path == "/ws/fusion/info/product":
            return httpx2.Response(200, json={"Version": "12.5.0"})
        parts = request.url.path.split("/")
        _, agency, id, version = parts[parts.index("structure") + 1 :]
        if id.upper() in self.unreadable:
            return httpx2.Response(422)
        found = self.held.get((agency, id.upper(), version))
        if found is None:
            return httpx2.Response(404)
        original, body = found
        # FMR renames the artefact, not the text that happens to contain its id.
        renamed = re.sub(
            rf'(id="|:){re.escape(original)}([("])'.encode(), rf"\g<1>{original.upper()}\g<2>".encode(), body
        )
        return httpx2.Response(200, content=renamed, headers={"content-type": ML30})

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

    def _submit(self, body: bytes) -> httpx2.Response:
        self.submissions += 1
        message = sl.read(body, strict=False)
        assert isinstance(message, sl.StructureMessage)
        (artefact,) = message.all_artefacts()
        urn = str(artefact.urn)
        response = self._judge(artefact, body)
        if b'status="Failure"' in response.content:
            self.refused.add(urn)
        return response

    def _named(self, urn: str) -> str:
        # The URN FMR names for what it could not resolve.
        parsed = sl.SdmxUrn.parse(urn)
        item = _ITEMS.get(parsed.artefact_class)
        if not self.items or item is None:
            return urn
        return urn.replace(f".{parsed.artefact_class}=", f".{item}=", 1) + ".X"

    def _judge(self, artefact: sl.MaintainableArtefact, body: bytes) -> httpx2.Response:
        urn = str(artefact.urn)
        missing = next((other for other in sorted(self.refused) if other.encode() in body), None)
        if missing is not None:
            text = f"Could not resolve reference from structure '{urn}' to structure '{self._named(missing)}'"
            return httpx2.Response(200, content=registry_response(urn, "Failure", text))
        if isinstance(artefact, sl.DataConstraint) and artefact.constraint_type is sl.ConstraintType.ACTUAL:
            text = "Submission of DataConstraints with Role specified as 'Actual' is not supported"
            return httpx2.Response(200, content=registry_response(urn, "Failure", text))
        if isinstance(artefact, sl.Codelist) and artefact.is_final:
            expected = self._codes_removed(artefact)
            if expected is not None:
                text = f"Version is lower then the expected version of {expected}"
                return httpx2.Response(200, content=registry_response(urn, "Failure", text))
        key = (artefact.agency_id, artefact.id.upper(), artefact.version)
        if self.held.get(key) == (artefact.id, body):
            return httpx2.Response(200, content=registry_response(urn, None))
        self.held[key] = (artefact.id, body)
        # FMR's result names the URN it holds: the id upper-cased.
        held = urn.replace(f":{artefact.id}(", f":{artefact.id.upper()}(", 1)
        return httpx2.Response(200, content=registry_response(held, "Success"))
