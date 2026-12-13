"""Derived artifacts built from the v2 address records (pure stdlib).

Everything here is a deterministic function of the records written by
``src.output`` (plus the changelog history on disk), so re-running on the same
dataset reproduces the same bytes:

* ``feed.xml`` (Atom 1.0) and ``feed.json`` (JSON Feed 1.1) from ``changelog/``
* ``exports/all.txt``, ``exports/evm.txt``, ``exports/<chain>.txt``
* ``exports/all.csv`` and ``exports/all.ndjson``
* ``exports/naughtylist.sqlite``
* ``exports/filters/{all,evm}.bloom`` (+ ``.bloom.json`` parameters)
* ``exports/merkle/evm.json`` + ``evm_root.txt`` (OpenZeppelin StandardMerkleTree)
* ``exports/stix2.json`` (STIX 2.1 bundle)
* static site templates copied from ``static/``
* ``manifest.json`` + ``SHA256SUMS`` over every published file (written last)
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import math
import os
import sqlite3
import tempfile
import uuid
from datetime import datetime, timezone
from typing import Iterable
from xml.sax.saxutils import escape as xml_escape

from src.categorize import keccak256

logger = logging.getLogger(__name__)

# Bump when the set or format of generated artifacts changes, so the
# content-addressed no-op in ``src.output`` regenerates everything once.
GENERATOR_VERSION = "2.0.0"

DEFAULT_BASE_URL = "https://raw.githubusercontent.com/cylon56/ofac-naughtylist/main/data"
BASE_URL_ENV = "NAUGHTYLIST_BASE_URL"
PROJECT_URL = "https://github.com/cylon56/ofac-naughtylist"

BLOOM_TARGET_FPR = 0.0001
FEED_MAX_ITEMS = 50
STATIC_FILES = ("_headers", "index.html", "llms.txt", "openapi.json")
MANIFEST_EXCLUDE = frozenset({"manifest.json", "SHA256SUMS"})

# Deterministic UUIDv5 namespace for STIX / feed identifiers.
_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, PROJECT_URL)

# STIX 2.1 predefined TLP:WHITE marking definition (spec section 7.2.1.4).
_TLP_WHITE = {
    "type": "marking-definition",
    "spec_version": "2.1",
    "id": "marking-definition--613f2e26-407d-48c7-9eca-b8e91df99dc9",
    "created": "2017-01-20T00:00:00.000Z",
    "definition_type": "tlp",
    "name": "TLP:WHITE",
    "definition": {"tlp": "white"},
}


# --------------------------------------------------------------------------- #
# File helpers
# --------------------------------------------------------------------------- #


def _default_file_mode() -> int:
    umask = os.umask(0)
    os.umask(umask)
    return 0o666 & ~umask


_FILE_MODE = _default_file_mode()


def atomic_write_bytes(path: str, data: bytes) -> None:
    """Write ``data`` to ``path`` via a temp file + ``os.replace``."""
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".tmp-", suffix=os.path.basename(path))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, _FILE_MODE)  # mkstemp creates 0600; publish world-readable
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def atomic_write_text(path: str, text: str) -> None:
    atomic_write_bytes(path, text.encode("utf-8"))


def dump_json(obj) -> str:
    """Canonical pretty JSON used for every published JSON file."""
    return json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def write_json(path: str, obj) -> None:
    atomic_write_text(path, dump_json(obj))


def load_json(path: str):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def resolve_base_url(base_url: str | None = None) -> str:
    return (base_url or os.environ.get(BASE_URL_ENV) or DEFAULT_BASE_URL).rstrip("/")


# --------------------------------------------------------------------------- #
# Feeds
# --------------------------------------------------------------------------- #


def _feed_entries(output_dir: str) -> list[dict]:
    """Newest-first changelog entries, each joined with its day file."""
    index = load_json(os.path.join(output_dir, "changelog", "index.json")) or {}
    entries = []
    for entry in (index.get("entries") or [])[:FEED_MAX_ITEMS]:
        day = load_json(os.path.join(output_dir, entry.get("path", ""))) or {}
        entries.append({**entry, "added": day.get("added", []), "removed": day.get("removed", [])})
    return entries


def _entry_title(entry: dict) -> str:
    issue = f" (OFAC list dated {entry['ofac_date_of_issue']})" if entry.get("ofac_date_of_issue") else ""
    return (
        f"{entry['date']}: +{entry.get('added_count', 0)} added, "
        f"-{entry.get('removed_count', 0)} removed{issue}"
    )


def _entry_text(entry: dict) -> str:
    lines = [_entry_title(entry), ""]
    for label, sign, items in (("Added", "+", entry["added"]), ("Removed", "-", entry["removed"])):
        if items:
            lines.append(f"{label}:")
            lines.extend(
                f"{sign} {i.get('address')} [{i.get('chain')}] {i.get('entity_name') or ''}".rstrip()
                for i in items
            )
            lines.append("")
    return "\n".join(lines).strip() + "\n"


def _entry_timestamp(entry: dict) -> str:
    return entry.get("updated_at") or f"{entry['date']}T00:00:00Z"


def write_feeds(output_dir: str, metadata: dict, base_url: str | None = None) -> None:
    """Render ``feed.xml`` (Atom 1.0) and ``feed.json`` (JSON Feed 1.1)."""
    base = resolve_base_url(base_url)
    entries = _feed_entries(output_dir)
    feed_updated = max(
        [_entry_timestamp(e) for e in entries] + [metadata.get("last_updated") or "1970-01-01T00:00:00Z"]
    )
    title = "OFAC Naughty List: sanctioned digital currency address changes"
    subtitle = "Additions and delistings of OFAC SDN digital currency addresses."

    # Atom 1.0 (RFC 4287)
    atom = [
        '<?xml version="1.0" encoding="utf-8"?>',
        '<feed xmlns="http://www.w3.org/2005/Atom">',
        f"  <id>urn:uuid:{uuid.uuid5(_NAMESPACE, 'feed')}</id>",
        f"  <title>{xml_escape(title)}</title>",
        f"  <subtitle>{xml_escape(subtitle)}</subtitle>",
        f"  <updated>{feed_updated}</updated>",
        f'  <link rel="self" type="application/atom+xml" href="{xml_escape(base)}/feed.xml"/>',
        f'  <link rel="alternate" type="text/html" href="{PROJECT_URL}"/>',
        "  <author><name>ofac-naughtylist</name></author>",
        f'  <generator uri="{PROJECT_URL}">ofac-naughtylist</generator>',
    ]
    for e in entries:
        url = f"{base}/{e['path']}"
        atom += [
            "  <entry>",
            f"    <id>urn:uuid:{uuid.uuid5(_NAMESPACE, 'changelog:' + e['date'])}</id>",
            f"    <title>{xml_escape(_entry_title(e))}</title>",
            f"    <updated>{_entry_timestamp(e)}</updated>",
            f'    <link rel="alternate" type="application/json" href="{xml_escape(url)}"/>',
            f'    <content type="text">{xml_escape(_entry_text(e))}</content>',
            "  </entry>",
        ]
    atom.append("</feed>")
    atomic_write_text(os.path.join(output_dir, "feed.xml"), "\n".join(atom) + "\n")

    # JSON Feed 1.1
    json_feed = {
        "version": "https://jsonfeed.org/version/1.1",
        "title": title,
        "description": subtitle,
        "home_page_url": PROJECT_URL,
        "feed_url": f"{base}/feed.json",
        "authors": [{"name": "ofac-naughtylist", "url": PROJECT_URL}],
        "items": [
            {
                "id": f"urn:uuid:{uuid.uuid5(_NAMESPACE, 'changelog:' + e['date'])}",
                "url": f"{base}/{e['path']}",
                "title": _entry_title(e),
                "content_text": _entry_text(e),
                "date_published": f"{e['date']}T00:00:00Z",
                "date_modified": _entry_timestamp(e),
                "tags": [t for t, n in (("added", e.get("added_count")), ("removed", e.get("removed_count"))) if n],
            }
            for e in entries
        ],
    }
    write_json(os.path.join(output_dir, "feed.json"), json_feed)


# --------------------------------------------------------------------------- #
# Flat text, CSV, NDJSON
# --------------------------------------------------------------------------- #


def _write_lines(path: str, values: Iterable[str]) -> None:
    lines = sorted(set(values))
    atomic_write_text(path, "".join(f"{v}\n" for v in lines))


def write_text_lists(exports_dir: str, records: list[dict]) -> None:
    _write_lines(os.path.join(exports_dir, "all.txt"), (r["address_normalized"] for r in records))
    _write_lines(
        os.path.join(exports_dir, "evm.txt"),
        (r["address_normalized"] for r in records if r["evm_compatible"]),
    )
    chains = sorted({r["chain"] for r in records})
    for chain in chains:
        _write_lines(
            os.path.join(exports_dir, f"{chain}.txt"),
            (r["address_normalized"] for r in records if r["chain"] == chain),
        )
    # Drop per-chain lists for chains that no longer exist.
    keep = {"all.txt", "evm.txt"} | {f"{c}.txt" for c in chains}
    for name in os.listdir(exports_dir):
        if name.endswith(".txt") and name not in keep:
            os.remove(os.path.join(exports_dir, name))


CSV_COLUMNS = [
    "address", "address_normalized", "address_checksum", "chain", "chains", "ofac_tickers",
    "evm_compatible", "entity_id", "entity_name", "entity_ids", "entity_names", "programs",
    "date_listed", "entity_designation_date", "first_seen", "source_feature_ids",
]


def write_tabular(exports_dir: str, records: list[dict]) -> None:
    """``all.csv`` (list fields joined with ``;``) and ``all.ndjson`` (full records)."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    for r in records:
        writer.writerow([
            r["address"], r["address_normalized"], r["address_checksum"] or "", r["chain"],
            ";".join(r["chains"]), ";".join(r["ofac_tickers"]),
            "true" if r["evm_compatible"] else "false",
            r["entity_id"], r["entity_name"],
            ";".join(e["entity_id"] for e in r["entities"]),
            ";".join(e["entity_name"] for e in r["entities"]),
            ";".join(r["programs"]), r["date_listed"] or "", r["entity_designation_date"] or "",
            r["first_seen"] or "", ";".join(str(i) for i in r["source_feature_ids"]),
        ])
    atomic_write_text(os.path.join(exports_dir, "all.csv"), buf.getvalue())

    ndjson = "".join(
        json.dumps(r, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n"
        for r in records
    )
    atomic_write_text(os.path.join(exports_dir, "all.ndjson"), ndjson)


# --------------------------------------------------------------------------- #
# SQLite
# --------------------------------------------------------------------------- #

_SQLITE_SCHEMA = """
CREATE TABLE metadata (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE entities (
    entity_id TEXT PRIMARY KEY,
    entity_name TEXT NOT NULL,
    party_type TEXT,
    entity_designation_date TEXT,
    comments TEXT,          -- JSON array of strings
    related_entities TEXT   -- JSON array of objects
);
CREATE TABLE addresses (
    address_normalized TEXT PRIMARY KEY,
    address TEXT NOT NULL,
    address_checksum TEXT,
    chain TEXT NOT NULL,
    chains TEXT NOT NULL,         -- JSON array
    ofac_tickers TEXT NOT NULL,   -- JSON array
    evm_compatible INTEGER NOT NULL,
    entity_id TEXT NOT NULL,      -- primary (earliest-designated) entity
    entity_name TEXT NOT NULL,
    programs TEXT NOT NULL,       -- JSON array (union across entities)
    date_listed TEXT,
    entity_designation_date TEXT,
    first_seen TEXT,
    source_feature_ids TEXT NOT NULL  -- JSON array
);
CREATE TABLE address_entities (
    address_normalized TEXT NOT NULL REFERENCES addresses(address_normalized),
    entity_id TEXT NOT NULL REFERENCES entities(entity_id),
    PRIMARY KEY (address_normalized, entity_id)
);
CREATE TABLE aliases (
    entity_id TEXT NOT NULL REFERENCES entities(entity_id),
    alias TEXT NOT NULL,
    PRIMARY KEY (entity_id, alias)
);
CREATE TABLE programs (
    entity_id TEXT NOT NULL REFERENCES entities(entity_id),
    program TEXT NOT NULL,
    PRIMARY KEY (entity_id, program)
);
CREATE TABLE changelog (
    date TEXT NOT NULL,
    ofac_date_of_issue TEXT,
    change TEXT NOT NULL CHECK (change IN ('added', 'removed')),
    address_normalized TEXT NOT NULL,
    address TEXT,
    chain TEXT,
    entity_id TEXT,
    entity_name TEXT,
    PRIMARY KEY (date, change, address_normalized)
);
CREATE INDEX idx_addresses_chain ON addresses(chain);
CREATE INDEX idx_addresses_entity ON addresses(entity_id);
CREATE INDEX idx_address_entities_entity ON address_entities(entity_id);
CREATE INDEX idx_programs_program ON programs(program);
CREATE INDEX idx_changelog_address ON changelog(address_normalized);
"""


def _merged_entities(records: list[dict]) -> dict[str, dict]:
    """entity_id -> entity dict merged across every address it appears on."""
    merged: dict[str, dict] = {}
    for r in records:
        for e in r["entities"]:
            m = merged.get(e["entity_id"])
            if m is None:
                merged[e["entity_id"]] = json.loads(json.dumps(e))  # deep copy
                continue
            for key in ("programs", "aliases", "comments", "related_entities"):
                for item in e.get(key) or []:
                    if item not in m[key]:
                        m[key].append(item)
    return merged


def write_sqlite(path: str, records: list[dict], metadata: dict, changelog: list[dict]) -> None:
    """Build the SQLite export in a temp file, then atomically replace ``path``."""
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".tmp-", suffix=".sqlite")
    os.close(fd)
    os.remove(tmp)  # sqlite3 creates the file itself
    try:
        conn = sqlite3.connect(tmp)
        try:
            conn.executescript(_SQLITE_SCHEMA)
            conn.executemany(
                "INSERT INTO metadata (key, value) VALUES (?, ?)",
                [
                    (k, v if isinstance(v, str) or v is None else json.dumps(v, sort_keys=True))
                    for k, v in sorted(metadata.items())
                ],
            )
            entities = _merged_entities(records)
            for eid in sorted(entities):
                e = entities[eid]
                conn.execute(
                    "INSERT INTO entities VALUES (?, ?, ?, ?, ?, ?)",
                    (eid, e["entity_name"], e.get("party_type"), e.get("entity_designation_date"),
                     json.dumps(e.get("comments") or [], ensure_ascii=False),
                     json.dumps(e.get("related_entities") or [], ensure_ascii=False, sort_keys=True)),
                )
                conn.executemany(
                    "INSERT OR IGNORE INTO aliases VALUES (?, ?)",
                    [(eid, a) for a in e.get("aliases") or []],
                )
                conn.executemany(
                    "INSERT OR IGNORE INTO programs VALUES (?, ?)",
                    [(eid, p) for p in e.get("programs") or []],
                )
            for r in records:
                conn.execute(
                    "INSERT INTO addresses VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (r["address_normalized"], r["address"], r["address_checksum"], r["chain"],
                     json.dumps(r["chains"]), json.dumps(r["ofac_tickers"]),
                     int(r["evm_compatible"]), r["entity_id"], r["entity_name"],
                     json.dumps(r["programs"]), r["date_listed"], r["entity_designation_date"],
                     r["first_seen"], json.dumps(r["source_feature_ids"])),
                )
                conn.executemany(
                    "INSERT OR IGNORE INTO address_entities VALUES (?, ?)",
                    [(r["address_normalized"], e["entity_id"]) for e in r["entities"]],
                )
            conn.executemany(
                "INSERT OR IGNORE INTO changelog VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (c["date"], c.get("ofac_date_of_issue"), c["change"], c["address_normalized"],
                     c.get("address"), c.get("chain"), c.get("entity_id"), c.get("entity_name"))
                    for c in changelog
                ],
            )
            conn.commit()
        finally:
            conn.close()
        os.chmod(tmp, _FILE_MODE)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def _changelog_rows(output_dir: str) -> list[dict]:
    index = load_json(os.path.join(output_dir, "changelog", "index.json")) or {}
    rows = []
    for entry in index.get("entries") or []:
        day = load_json(os.path.join(output_dir, entry.get("path", ""))) or {}
        for change in ("added", "removed"):
            for item in day.get(change) or []:
                rows.append({
                    "date": entry["date"],
                    "ofac_date_of_issue": day.get("ofac_date_of_issue"),
                    "change": change,
                    **item,
                })
    return rows


# --------------------------------------------------------------------------- #
# Bloom filters
# --------------------------------------------------------------------------- #


def bloom_parameters(n: int, fpr: float = BLOOM_TARGET_FPR) -> tuple[int, int]:
    """Return (m bits rounded up to a whole byte, k hash functions) for n items."""
    n = max(n, 1)
    m = math.ceil(-n * math.log(fpr) / (math.log(2) ** 2))
    m = ((m + 7) // 8) * 8
    k = max(1, round(m / n * math.log(2)))
    return m, k


def bloom_indexes(item: str, m: int, k: int) -> list[int]:
    """Kirsch-Mitzenmacher double hashing over SHA-256(item UTF-8).

    h1 = uint32_be(digest[0:4]), h2 = uint32_be(digest[4:8]),
    index_i = (h1 + i * h2) mod m for i in 0..k-1. 32-bit halves keep the
    arithmetic exact in JavaScript doubles.
    """
    digest = hashlib.sha256(item.encode("utf-8")).digest()
    h1 = int.from_bytes(digest[0:4], "big")
    h2 = int.from_bytes(digest[4:8], "big")
    return [(h1 + i * h2) % m for i in range(k)]


def bloom_contains(bits: bytes, m: int, k: int, item: str) -> bool:
    return all(bits[j >> 3] & (1 << (j & 7)) for j in bloom_indexes(item, m, k))


def write_bloom(path: str, items: Iterable[str], dataset_sha256: str | None) -> None:
    values = sorted(set(items))
    m, k = bloom_parameters(len(values))
    bits = bytearray(m // 8)
    for v in values:
        for j in bloom_indexes(v, m, k):
            bits[j >> 3] |= 1 << (j & 7)
    data = bytes(bits)
    atomic_write_bytes(path, data)
    n = len(values)
    write_json(path + ".json", {
        "file": os.path.basename(path),
        "file_sha256": _sha256_hex(data),
        "byte_length": len(data),
        "item_count": n,
        "bit_count": m,
        "hash_count": k,
        "target_false_positive_rate": BLOOM_TARGET_FPR,
        "estimated_false_positive_rate": (1 - math.exp(-k * n / m)) ** k if n else 0.0,
        "item_encoding": "UTF-8 bytes of address_normalized",
        "hash": "sha256",
        "index_formula": "(h1 + i * h2) mod bit_count for i in 0..hash_count-1; "
                         "h1 = uint32_be(sha256[0:4]), h2 = uint32_be(sha256[4:8])",
        "bit_order": "bit j is (byte[j >> 3] >> (j & 7)) & 1 (LSB-first)",
        "dataset_sha256": dataset_sha256,
    })


# --------------------------------------------------------------------------- #
# EVM Merkle tree (OpenZeppelin StandardMerkleTree, leaf encoding ["address"])
# --------------------------------------------------------------------------- #


def merkle_leaf(address: str) -> bytes:
    """keccak256(keccak256(abi.encode(address))), as in OZ StandardMerkleTree."""
    raw = bytes.fromhex(address.lower()[2:])
    if len(raw) != 20:
        raise ValueError(f"Not an EVM address: {address}")
    return keccak256(keccak256(b"\x00" * 12 + raw))


def merkle_hash_pair(a: bytes, b: bytes) -> bytes:
    return keccak256(a + b if a <= b else b + a)


def verify_merkle_proof(root: str, leaf: str, proof: list[str]) -> bool:
    """Check an OZ-style proof (hex strings). Mirrors ``MerkleProof.verify``."""
    computed = bytes.fromhex(leaf.removeprefix("0x"))
    for p in proof:
        computed = merkle_hash_pair(computed, bytes.fromhex(p.removeprefix("0x")))
    return "0x" + computed.hex() == root.lower()


def build_merkle_tree(addresses: Iterable[str]) -> dict:
    """Build an OZ ``StandardMerkleTree`` (``format: standard-v1``) dump with proofs.

    Values are lowercase addresses sorted ascending; leaves are sorted by hash
    and laid out exactly like ``@openzeppelin/merkle-tree``'s ``makeMerkleTree``,
    so ``StandardMerkleTree.load(json).root`` reproduces ``root``.
    """
    values = sorted({a.lower() for a in addresses})
    zero = "0x" + "00" * 32
    if not values:
        return {"format": "standard-v1", "leafEncoding": ["address"], "tree": [], "values": [],
                "root": zero, "leaf_count": 0, "proofs": {}}

    leaves = sorted(((merkle_leaf(v), i) for i, v in enumerate(values)), key=lambda t: t[0])
    size = 2 * len(leaves) - 1
    tree: list[bytes] = [b""] * size
    tree_index_of_value = [0] * len(values)
    for i, (leaf, value_index) in enumerate(leaves):
        tree[size - 1 - i] = leaf
        tree_index_of_value[value_index] = size - 1 - i
    for i in range(size - 1 - len(leaves), -1, -1):
        tree[i] = merkle_hash_pair(tree[2 * i + 1], tree[2 * i + 2])

    def proof_for(index: int) -> list[str]:
        proof = []
        while index > 0:
            sibling = index + 1 if index % 2 == 1 else index - 1
            proof.append("0x" + tree[sibling].hex())
            index = (index - 1) // 2
        return proof

    proofs = {
        v: {
            "leaf": "0x" + tree[tree_index_of_value[i]].hex(),
            "tree_index": tree_index_of_value[i],
            "proof": proof_for(tree_index_of_value[i]),
        }
        for i, v in enumerate(values)
    }
    return {
        "format": "standard-v1",
        "leafEncoding": ["address"],
        "tree": ["0x" + h.hex() for h in tree],
        "values": [{"value": [v], "treeIndex": tree_index_of_value[i]} for i, v in enumerate(values)],
        "root": "0x" + tree[0].hex(),
        "leaf_count": len(values),
        "proofs": proofs,
    }


def write_merkle(merkle_dir: str, records: list[dict], metadata: dict) -> dict:
    tree = build_merkle_tree(r["address_normalized"] for r in records if r["evm_compatible"])
    tree.update({
        "hash": "keccak256",
        "leaf_hash": "keccak256(bytes.concat(keccak256(abi.encode(address))))",
        "pair_hash": "keccak256 of the sorted pair (commutative)",
        "dataset_sha256": metadata.get("dataset_sha256"),
        "ofac_date_of_issue": metadata.get("ofac_date_of_issue"),
    })
    write_json(os.path.join(merkle_dir, "evm.json"), tree)
    atomic_write_text(os.path.join(merkle_dir, "evm_root.txt"), tree["root"] + "\n")
    return tree


# --------------------------------------------------------------------------- #
# STIX 2.1
# --------------------------------------------------------------------------- #


def _stix_id(kind: str, key: str) -> str:
    return f"{kind}--{uuid.uuid5(_NAMESPACE, f'{kind}:{key}')}"


def _stix_ts(value: str | None, fallback: str) -> str:
    """Normalize a date or ISO timestamp to STIX millisecond-precision UTC."""
    value = value or fallback
    if len(value) == 10:
        return f"{value}T00:00:00.000Z"
    dt = datetime.strptime(value.replace("Z", "+0000"), "%Y-%m-%dT%H:%M:%S%z")
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _stix_pattern_literal(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


_IDENTITY_CLASS = {"individual": "individual", "entity": "organization"}


def build_stix_bundle(records: list[dict], metadata: dict) -> dict:
    updated = _stix_ts(metadata.get("last_updated"), "1970-01-01T00:00:00Z")
    creator_id = _stix_id("identity", "ofac-naughtylist")
    marking = [_TLP_WHITE["id"]]
    common = {"spec_version": "2.1", "created_by_ref": creator_id, "object_marking_refs": marking}
    objects: list[dict] = [
        _TLP_WHITE,
        {
            "type": "identity",
            "spec_version": "2.1",
            "id": creator_id,
            "created": "2020-01-01T00:00:00.000Z",
            "modified": "2020-01-01T00:00:00.000Z",
            "name": "ofac-naughtylist",
            "identity_class": "system",
            "description": "Structured export of U.S. Treasury OFAC SDN digital currency addresses.",
            "external_references": [{"source_name": "ofac-naughtylist", "url": PROJECT_URL}],
            "object_marking_refs": marking,
        },
    ]

    for eid, e in sorted(_merged_entities(records).items()):
        designated = _stix_ts(e.get("entity_designation_date"), updated)
        description = f"OFAC SDN designated party. Programs: {', '.join(e.get('programs') or []) or 'n/a'}."
        objects.append({
            **common,
            "type": "identity",
            "id": _stix_id("identity", f"ofac-sdn:{eid}"),
            "created": designated,
            "modified": updated,
            "name": e["entity_name"],
            "identity_class": _IDENTITY_CLASS.get((e.get("party_type") or "").lower(), "unknown"),
            "description": description,
            "external_references": [{
                "source_name": "OFAC SDN",
                "external_id": eid,
                "url": f"https://sanctionssearch.ofac.treas.gov/Details.aspx?id={eid}",
            }],
            "x_ofac_entity_id": eid,
            "x_ofac_party_type": e.get("party_type"),
            "x_ofac_programs": e.get("programs") or [],
            "x_ofac_aliases": e.get("aliases") or [],
            "x_ofac_designation_date": e.get("entity_designation_date"),
        })

    for r in records:
        norm = r["address_normalized"]
        indicator_id = _stix_id("indicator", norm)
        objects.append({
            **common,
            "type": "indicator",
            "id": indicator_id,
            "created": _stix_ts(r.get("first_seen"), updated),
            "modified": updated,
            "name": r["address"],
            "description": f"OFAC-sanctioned {r['chain']} address ({', '.join(r['ofac_tickers'])}) "
                           f"attributed to {r['entity_name']}.",
            "indicator_types": ["attribution"],
            "pattern": f"[x-crypto-wallet:address = '{_stix_pattern_literal(r['address'])}']",
            "pattern_type": "stix",
            "valid_from": _stix_ts(r.get("entity_designation_date") or r.get("first_seen"), updated),
            "labels": ["ofac-sanctioned"],
            "x_ofac_address_normalized": norm,
            "x_ofac_chain": r["chain"],
            "x_ofac_chains": r["chains"],
            "x_ofac_tickers": r["ofac_tickers"],
            "x_ofac_evm_compatible": r["evm_compatible"],
            "x_ofac_programs": r["programs"],
        })
        for e in r["entities"]:
            objects.append({
                **common,
                "type": "relationship",
                "id": _stix_id("relationship", f"{norm}|{e['entity_id']}"),
                "created": _stix_ts(r.get("first_seen"), updated),
                "modified": updated,
                "relationship_type": "related-to",
                "description": "Sanctioned wallet listed on the OFAC SDN entry of this party.",
                "source_ref": indicator_id,
                "target_ref": _stix_id("identity", f"ofac-sdn:{e['entity_id']}"),
            })

    return {
        "type": "bundle",
        "id": _stix_id("bundle", metadata.get("dataset_sha256") or "empty"),
        "objects": objects,
    }


# --------------------------------------------------------------------------- #
# Static templates and provenance manifest
# --------------------------------------------------------------------------- #


def copy_static(static_dir: str | None, output_dir: str) -> bool:
    """Copy the site templates into ``output_dir``; only rewrite differing files.

    Returns True if any file was written.
    """
    if not static_dir or not os.path.isdir(static_dir):
        if static_dir:
            logger.debug("Static template dir %s not found; skipping copy", static_dir)
        return False
    changed = False
    for name in STATIC_FILES:
        src = os.path.join(static_dir, name)
        if not os.path.isfile(src):
            continue
        dst = os.path.join(output_dir, name)
        with open(src, "rb") as f:
            data = f.read()
        try:
            with open(dst, "rb") as f:
                if f.read() == data:
                    continue
        except FileNotFoundError:
            pass
        atomic_write_bytes(dst, data)
        changed = True
    return changed


def _published_files(output_dir: str) -> list[str]:
    paths = []
    for root, dirs, files in os.walk(output_dir):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for name in files:
            if name.startswith("."):
                continue
            rel = os.path.relpath(os.path.join(root, name), output_dir).replace(os.sep, "/")
            if rel not in MANIFEST_EXCLUDE:
                paths.append(rel)
    return sorted(paths)


def write_manifest(output_dir: str, metadata: dict) -> dict:
    """Write ``manifest.json`` and ``SHA256SUMS`` covering every published file."""
    files = []
    for rel in _published_files(output_dir):
        with open(os.path.join(output_dir, rel), "rb") as f:
            data = f.read()
        files.append({"path": rel, "sha256": _sha256_hex(data), "bytes": len(data)})
    manifest = {
        "schema_version": metadata.get("schema_version"),
        "generator_version": GENERATOR_VERSION,
        "ofac_date_of_issue": metadata.get("ofac_date_of_issue"),
        "source_xml_sha256": metadata.get("source_xml_sha256"),
        "dataset_sha256": metadata.get("dataset_sha256"),
        "last_updated": metadata.get("last_updated"),
        "file_count": len(files),
        "total_bytes": sum(f["bytes"] for f in files),
        "files": files,
    }
    write_json(os.path.join(output_dir, "manifest.json"), manifest)
    atomic_write_text(
        os.path.join(output_dir, "SHA256SUMS"),
        "".join(f"{f['sha256']}  {f['path']}\n" for f in files),
    )
    return manifest


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #


def generate_exports(
    output_dir: str,
    records: list[dict],
    metadata: dict,
    base_url: str | None = None,
) -> None:
    """Write every Tier 1/2 artifact (everything except the manifest)."""
    exports_dir = os.path.join(output_dir, "exports")
    os.makedirs(exports_dir, exist_ok=True)
    dataset_sha = metadata.get("dataset_sha256")

    write_feeds(output_dir, metadata, base_url)
    write_text_lists(exports_dir, records)
    write_tabular(exports_dir, records)
    write_sqlite(
        os.path.join(exports_dir, "naughtylist.sqlite"), records, metadata,
        _changelog_rows(output_dir),
    )
    filters_dir = os.path.join(exports_dir, "filters")
    write_bloom(os.path.join(filters_dir, "all.bloom"),
                (r["address_normalized"] for r in records), dataset_sha)
    write_bloom(os.path.join(filters_dir, "evm.bloom"),
                (r["address_normalized"] for r in records if r["evm_compatible"]), dataset_sha)
    write_merkle(os.path.join(exports_dir, "merkle"), records, metadata)
    write_json(os.path.join(exports_dir, "stix2.json"), build_stix_bundle(records, metadata))
    logger.info("Wrote exports to %s", exports_dir)


__all__ = [
    "GENERATOR_VERSION", "atomic_write_bytes", "atomic_write_text", "bloom_contains",
    "bloom_indexes", "bloom_parameters", "build_merkle_tree", "build_stix_bundle",
    "copy_static", "dump_json", "generate_exports", "load_json", "merkle_hash_pair",
    "merkle_leaf", "verify_merkle_proof", "write_json", "write_manifest",
]
