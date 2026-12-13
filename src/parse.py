"""Parse the OFAC SDN Advanced XML and extract all digital currency addresses.

The file is processed in a single streaming ``iterparse`` pass (via
``defusedxml``) so memory stays bounded on the ~130 MB production file. The
document is laid out as::

    <Sanctions>
      <DateOfIssue/>            -> ofac_date_of_issue
      <ReferenceValueSets/>     -> feature types, party types, relation types
      <Locations/>, <IDRegDocuments/>
      <DistinctParties/>        -> entities, names, aliases, address features
      <ProfileRelationships/>   -> links between profiles
      <SanctionsEntries/>       -> programs + designation date per profile
    </Sanctions>

Relationships and sanctions entries come *after* the parties, so the parser
keeps a compact record per digital-currency party (plus a name map for every
party, so related entities can be named) and joins everything at the end.
"""

from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as StdET
from dataclasses import dataclass, field

import defusedxml.ElementTree as ET

logger = logging.getLogger(__name__)

DC_FEATURE_PREFIX = "Digital Currency Address - "


@dataclass
class RawAddress:
    """One digital currency address (one FeatureVersion) as listed by OFAC."""

    address: str
    ofac_ticker: str
    entity_id: str
    entity_name: str
    programs: list[str]
    entity_designation_date: str | None
    feature_id: int
    party_type: str | None = None
    aliases: list[str] = field(default_factory=list)
    comments: list[str] = field(default_factory=list)
    related_entities: list[dict] = field(default_factory=list)

    @property
    def date_listed(self) -> str:
        """Backward-compatible alias for ``entity_designation_date`` ("" if unknown)."""
        return self.entity_designation_date or ""


# Backward-compatible name used by earlier versions of this module.
SanctionedAddress = RawAddress


@dataclass
class ParseResult:
    addresses: list[RawAddress]
    ofac_date_of_issue: str | None
    digital_currency_feature_type_count: int
    source_xml_sha256: str | None = None


@dataclass
class _Party:
    """Compact per-party record kept until the end of the pass."""

    entity_id: str
    profile_id: str
    entity_name: str
    party_sub_type_id: str | None
    aliases: list[str]
    comments: list[str]
    # (feature_id, ticker, address, feature-version comments)
    features: list[tuple[int, str, str, list[str]]]


def get_namespace(root: StdET.Element) -> dict[str, str]:
    """Extract namespace from root element tag."""
    match = re.match(r'\{(.+?)\}', root.tag)
    return {'ns': match.group(1)} if match else {}


def _local(tag: str) -> str:
    """Strip a ``{namespace}`` prefix from an element tag."""
    return tag.rsplit("}", 1)[-1] if tag.startswith("{") else tag


def _children(elem: StdET.Element, name: str) -> list[StdET.Element]:
    return [c for c in elem if _local(c.tag) == name]


def _child(elem: StdET.Element, name: str) -> StdET.Element | None:
    for c in elem:
        if _local(c.tag) == name:
            return c
    return None


def _text(elem: StdET.Element | None) -> str:
    return elem.text.strip() if elem is not None and elem.text else ""


def _format_date(elem: StdET.Element | None) -> str | None:
    """Format a Year/Month/Day date (child elements or attributes) as YYYY-MM-DD."""
    if elem is None:
        return None
    parts = {
        name: _text(_child(elem, name)) or (elem.get(name) or "").strip()
        for name in ("Year", "Month", "Day")
    }
    if not parts["Year"]:
        return None
    try:
        year = int(parts["Year"])
        month = int(parts["Month"] or 1)
        day = int(parts["Day"] or 1)
    except ValueError:
        return None
    return f"{year:04d}-{month:02d}-{day:02d}"


def _alias_name(alias: StdET.Element) -> str:
    """Join the name parts of the first non-empty DocumentedName in an Alias."""
    for doc_name in _children(alias, "DocumentedName"):
        parts = [
            text
            for part in _children(doc_name, "DocumentedNamePart")
            for value in _children(part, "NamePartValue")
            if (text := _text(value))
        ]
        if parts:
            return " ".join(parts)
    return ""


def _comments(elem: StdET.Element) -> list[str]:
    return [t for t in (_text(c) for c in _children(elem, "Comment")) if t]


def _dedupe(items: list[str]) -> list[str]:
    return list(dict.fromkeys(items))


def _parse_party(elem: StdET.Element, dc_types: dict[str, str]) -> _Party:
    entity_id = elem.get("FixedRef", "") or ""
    profile = _child(elem, "Profile")
    profile_id = entity_id
    sub_type_id = None
    entity_name = "UNKNOWN"
    aliases: list[str] = []
    features: list[tuple[int, str, str, list[str]]] = []

    if profile is not None:
        profile_id = profile.get("ID") or entity_id
        sub_type_id = profile.get("PartySubTypeID")

        for identity in _children(profile, "Identity"):
            for alias in _children(identity, "Alias"):
                name = _alias_name(alias)
                if not name:
                    continue
                if alias.get("Primary", "").lower() == "true":
                    if entity_name == "UNKNOWN":
                        entity_name = name
                else:
                    aliases.append(name)

        for feature in _children(profile, "Feature"):
            ticker = dc_types.get(feature.get("FeatureTypeID", ""))
            if ticker is None:
                continue
            feature_id = int(feature.get("ID", "0") or 0)
            for fv in _children(feature, "FeatureVersion"):
                address = next(
                    (t for t in (_text(vd) for vd in _children(fv, "VersionDetail")) if t), ""
                )
                if not address:
                    logger.warning(
                        "Empty address for feature %d on entity %s", feature_id, entity_id
                    )
                    continue
                features.append((feature_id, ticker, address, _comments(fv)))

    return _Party(
        entity_id=entity_id,
        profile_id=profile_id,
        entity_name=entity_name,
        party_sub_type_id=sub_type_id,
        aliases=_dedupe([a for a in aliases if a != entity_name]),
        comments=_comments(elem),
        features=features,
    )


def parse_sdn_xml_detailed(xml_path: str) -> ParseResult:
    """
    Parse the SDN Advanced XML in one streaming pass.

    Args:
        xml_path: Path to the downloaded sdn_advanced.xml (or cons_advanced.xml).

    Returns:
        ParseResult with every digital currency address and file-level metadata.
        ``source_xml_sha256`` is left as None; callers that downloaded the file
        fill it in with ``src.fetch.sha256_file``.
    """
    dc_types: dict[str, str] = {}  # FeatureType ID -> ticker
    party_sub_types: dict[str, tuple[str, str | None]] = {}  # ID -> (name, PartyTypeID)
    party_types: dict[str, str] = {}  # ID -> name
    relation_types: dict[str, str] = {}  # ID -> name
    sanctions_types: dict[str, str] = {}  # ID -> name

    date_of_issue: str | None = None
    names_by_profile: dict[str, tuple[str, str]] = {}  # profile ID -> (entity_id, name)
    dc_parties: dict[str, _Party] = {}  # profile ID -> party (only parties with addresses)
    relationships: dict[str, list[dict]] = {}  # profile ID -> raw relationship records
    sanctions: dict[str, tuple[list[str], str | None]] = {}  # profile ID -> (programs, date)

    stack: list[StdET.Element] = []
    for event, elem in ET.iterparse(xml_path, events=("start", "end")):
        if event == "start":
            stack.append(elem)
            continue
        stack.pop()
        depth = len(stack)  # 0 = root, 1 = child of root, 2 = grandchild, ...
        tag = _local(elem.tag)

        if tag == "DateOfIssue" and depth == 1:
            date_of_issue = _format_date(elem)
        elif tag == "FeatureType":
            name = _text(elem)
            if name.startswith(DC_FEATURE_PREFIX):
                dc_types[elem.get("ID", "")] = name[len(DC_FEATURE_PREFIX):].strip()
        elif tag == "PartySubType":
            party_sub_types[elem.get("ID", "")] = (_text(elem), elem.get("PartyTypeID"))
        elif tag == "PartyType":
            party_types[elem.get("ID", "")] = _text(elem)
        elif tag == "RelationType":
            relation_types[elem.get("ID", "")] = _text(elem)
        elif tag == "SanctionsType":
            sanctions_types[elem.get("ID", "")] = _text(elem)
        elif tag == "DistinctParty":
            party = _parse_party(elem, dc_types)
            names_by_profile[party.profile_id] = (party.entity_id, party.entity_name)
            if party.features:
                dc_parties[party.profile_id] = party
        elif tag == "ProfileRelationship":
            src = elem.get("From-ProfileID", "")
            dst = elem.get("To-ProfileID", "")
            if src in dc_parties or dst in dc_parties:
                record = {
                    "from": src,
                    "to": dst,
                    "relation_type_id": elem.get("RelationTypeID", ""),
                    "former": elem.get("Former", "false").lower() == "true",
                }
                relationships.setdefault(src, []).append(record)
                if dst != src:
                    relationships.setdefault(dst, []).append(record)
        elif tag == "SanctionsEntry":
            profile_id = elem.get("ProfileID", "")
            if profile_id in dc_parties:
                programs: list[str] = []
                for sm in _children(elem, "SanctionsMeasure"):
                    type_name = sanctions_types.get(sm.get("SanctionsTypeID", ""))
                    # Only "Program" measures carry program codes. If the file has no
                    # SanctionsType reference values, accept any non-empty comment.
                    if type_name is not None and type_name != "Program":
                        continue
                    programs.extend(_comments(sm))
                dates = [_format_date(_child(ev, "Date")) for ev in _children(elem, "EntryEvent")]
                prev_programs, prev_date = sanctions.get(profile_id, ([], None))
                all_dates = [d for d in (prev_date, *dates) if d]
                sanctions[profile_id] = (
                    _dedupe(prev_programs + programs),
                    min(all_dates) if all_dates else None,
                )

        # Free memory: once a grandchild of the root (one record inside a top-level
        # section, e.g. a DistinctParty or a FeatureTypeValues block) has been
        # handled, nothing else needs it. DateOfIssue's Year/Month/Day children are
        # also grandchildren but are read when DateOfIssue itself closes.
        if depth == 2 and _local(stack[-1].tag) != "DateOfIssue":
            elem.clear()
            stack[-1].remove(elem)

    logger.info("Found %d digital currency feature types", len(dc_types))
    logger.info("Found %d parties with digital currency addresses", len(dc_parties))

    def party_type_for(sub_type_id: str | None) -> str | None:
        if sub_type_id is None or sub_type_id not in party_sub_types:
            return None
        sub_name, type_id = party_sub_types[sub_type_id]
        if sub_name and sub_name.lower() != "unknown":
            return sub_name
        return party_types.get(type_id or "") or None

    results: list[RawAddress] = []
    for profile_id, party in dc_parties.items():
        programs, designation_date = sanctions.get(profile_id, ([], None))
        related = []
        for rel in relationships.get(profile_id, []):
            outgoing = rel["from"] == profile_id
            other = rel["to"] if outgoing else rel["from"]
            other_entity_id, other_name = names_by_profile.get(other, (other, "UNKNOWN"))
            related.append({
                "entity_id": other_entity_id,
                "entity_name": other_name,
                "relation_type": relation_types.get(rel["relation_type_id"],
                                                    rel["relation_type_id"]),
                "direction": "outgoing" if outgoing else "incoming",
                "former": rel["former"],
            })
        related.sort(key=lambda r: (r["entity_id"], r["relation_type"], r["direction"]))
        party_type = party_type_for(party.party_sub_type_id)

        for feature_id, ticker, address, fv_comments in party.features:
            results.append(RawAddress(
                address=address,
                ofac_ticker=ticker,
                entity_id=party.entity_id,
                entity_name=party.entity_name,
                programs=list(programs),
                entity_designation_date=designation_date,
                feature_id=feature_id,
                party_type=party_type,
                aliases=list(party.aliases),
                comments=_dedupe(party.comments + fv_comments),
                related_entities=[dict(r) for r in related],
            ))

    logger.info("Discovered tickers: %s", sorted({a.ofac_ticker for a in results}))
    return ParseResult(
        addresses=results,
        ofac_date_of_issue=date_of_issue,
        digital_currency_feature_type_count=len(dc_types),
    )


def parse_sdn_xml(xml_path: str) -> list[RawAddress]:
    """Parse the SDN Advanced XML and return only the address records."""
    return parse_sdn_xml_detailed(xml_path).addresses
