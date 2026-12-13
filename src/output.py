"""Generate the schema v2 JSON dataset (and derived exports) from categorized addresses.

Address records are published lean: each address's ``entities`` list holds
compact summaries (``ENTITY_SUMMARY_FIELDS``), and full entity details
(``aliases``, ``comments``, ``related_entities``) live only in
``entities.json``. Derived exports are built from the full in-memory records.

Writes are content-addressed: ``dataset_sha256`` is a SHA-256 over a canonical
JSON encoding of every full address record (excluding history fields such as
``first_seen``). When it and ``ofac_date_of_issue`` match the published
``metadata.json``, the tracked dataset files (metadata, changelog, delisted)
are left alone and the address/entity files are only rewritten if their bytes
differ, so the scheduled run produces no commit. Untracked derived artifacts
(``by-address.json``, ``programs.json``, exports, site, manifest) are rebuilt
whenever the manifest is missing or stale, e.g. on a fresh CI checkout.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timezone

from src import exports
from src.categorize import CategorizedAddress, normalize_address
from src.exports import load_json, write_json
from src.fetch import SOURCES

logger = logging.getLogger(__name__)

SCHEMA_VERSION = "2.0.0"
EVM_VIEW = "evm"  # chains/evm.json: union of all evm_compatible addresses

# Fields of a published address record that come from history, not from the
# OFAC source; excluded from dataset_sha256 so the hash is reproducible.
_HISTORY_FIELDS = ("first_seen",)

# Per-address entity summary; the remaining entity fields live in entities.json.
ENTITY_SUMMARY_FIELDS = (
    "entity_id", "entity_name", "party_type", "programs", "entity_designation_date",
)

# Fields kept for each address in changelog / delisted entries.
_CHANGE_FIELDS = (
    "address", "address_normalized", "chain", "chains", "ofac_tickers", "evm_compatible",
    "entity_id", "entity_name", "programs", "date_listed", "first_seen",
)


@dataclass
class OutputResult:
    skipped: bool
    dataset_sha256: str
    last_updated: str | None
    added: int = 0
    removed: int = 0


def _utcnow() -> datetime:
    """Current UTC time (patched in tests)."""
    return datetime.now(timezone.utc)


def _entity_sort_key(entity_id: str) -> tuple:
    return (0, int(entity_id), "") if entity_id.isdigit() else (1, 0, entity_id)


def _entity_dict(entity) -> dict:
    d = dataclasses.asdict(entity)
    d["entity_id"] = str(d["entity_id"])
    return d


def build_address_record(addr: CategorizedAddress) -> dict:
    """The full v2 record for one address (without history fields).

    Entities carry every detail; ``lean_record`` gives the published form.
    """
    return {
        "address": addr.address,
        "address_normalized": addr.address_normalized or normalize_address(addr.address),
        "address_checksum": addr.address_checksum,
        "chain": addr.chain,
        "chains": list(addr.chains) or [addr.chain],
        "ofac_tickers": list(addr.ofac_tickers),
        "evm_compatible": bool(addr.evm_compatible),
        "entity_id": str(addr.entity_id),
        "entity_name": addr.entity_name,
        "programs": list(addr.programs),
        "date_listed": addr.date_listed or None,
        "entity_designation_date": addr.entity_designation_date or addr.date_listed or None,
        "source_feature_ids": list(addr.source_feature_ids),
        "entities": [_entity_dict(e) for e in addr.entities] or [{
            "entity_id": str(addr.entity_id),
            "entity_name": addr.entity_name,
            "party_type": None,
            "programs": list(addr.programs),
            "entity_designation_date": addr.entity_designation_date or addr.date_listed or None,
            "aliases": [],
            "comments": [],
            "related_entities": [],
        }],
    }


def lean_record(record: dict) -> dict:
    """The published address record: entities reduced to ENTITY_SUMMARY_FIELDS."""
    return {**record, "entities": [
        {k: e.get(k) for k in ENTITY_SUMMARY_FIELDS} for e in record["entities"]
    ]}


def _write_if_changed(path: str, obj) -> bool:
    """write_json only when the serialized bytes differ; True if written."""
    data = exports.dump_json(obj).encode("utf-8")
    try:
        with open(path, "rb") as f:
            if f.read() == data:
                return False
    except FileNotFoundError:
        pass
    exports.atomic_write_bytes(path, data)
    return True


def compute_dataset_sha256(records: list[dict]) -> str:
    """SHA-256 over the canonical JSON of records sorted by ``address_normalized``."""
    canonical = sorted(
        ({k: v for k, v in r.items() if k not in _HISTORY_FIELDS} for r in records),
        key=lambda r: r["address_normalized"],
    )
    payload = json.dumps(canonical, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _previous_records(prev_all: dict | None) -> dict[str, dict]:
    """address_normalized -> record from a v1 or v2 all_addresses.json."""
    out: dict[str, dict] = {}
    for a in (prev_all or {}).get("addresses", []) or []:
        address = a.get("address")
        if not isinstance(address, str):
            continue
        norm = a.get("address_normalized") or normalize_address(address)
        out[norm] = a
    return out


def _manifest_intact(output_dir: str) -> bool:
    manifest = load_json(os.path.join(output_dir, "manifest.json"))
    if not isinstance(manifest, dict) or manifest.get("generator_version") != exports.GENERATOR_VERSION:
        return False
    return all(
        os.path.isfile(os.path.join(output_dir, f["path"])) for f in manifest.get("files", [])
    )


def _dataset_unchanged(prev_meta: dict | None, dataset_sha: str,
                       ofac_date_of_issue: str | None) -> bool:
    return (
        isinstance(prev_meta, dict)
        and prev_meta.get("schema_version") == SCHEMA_VERSION
        and prev_meta.get("dataset_sha256") == dataset_sha
        and prev_meta.get("ofac_date_of_issue") == ofac_date_of_issue
    )


def _change_item(record: dict, **extra) -> dict:
    item = {k: record.get(k) for k in _CHANGE_FIELDS}
    if not item.get("address_normalized") and isinstance(item.get("address"), str):
        item["address_normalized"] = normalize_address(item["address"])
    item["entity_id"] = None if item.get("entity_id") is None else str(item["entity_id"])
    item.update(extra)
    return item


def _empty_changelog(ofac_date_of_issue: str | None) -> dict:
    return {
        "date": None,
        "ofac_date_of_issue": ofac_date_of_issue,
        "added_count": 0,
        "removed_count": 0,
        "added": [],
        "removed": [],
    }


def _update_changelog(
    output_dir: str,
    added: list[dict],
    removed: list[dict],
    today: str,
    now_iso: str,
    ofac_date_of_issue: str | None,
    dataset_sha: str,
) -> None:
    """Record today's additions/removals and keep index/latest/delisted valid."""
    changelog_dir = os.path.join(output_dir, "changelog")
    os.makedirs(changelog_dir, exist_ok=True)
    index_path = os.path.join(changelog_dir, "index.json")
    latest_path = os.path.join(changelog_dir, "latest.json")
    delisted_path = os.path.join(output_dir, "delisted.json")

    index = load_json(index_path)
    if not isinstance(index, dict) or not isinstance(index.get("entries"), list):
        index = {"entries": []}
    delisted = load_json(delisted_path)
    if not isinstance(delisted, dict) or not isinstance(delisted.get("addresses"), list):
        delisted = {"addresses": []}

    if added or removed:
        day_rel = f"changelog/{today}.json"
        day_path = os.path.join(output_dir, day_rel)
        day = load_json(day_path) or {}
        # Merge with an earlier run on the same day; an address that flips back
        # within the day cancels out.
        day_added = {i["address_normalized"]: i for i in day.get("added", [])}
        day_removed = {i["address_normalized"]: i for i in day.get("removed", [])}
        for item in added:
            key = item["address_normalized"]
            if day_removed.pop(key, None) is None:
                day_added[key] = item
        for item in removed:
            key = item["address_normalized"]
            if day_added.pop(key, None) is None:
                day_removed[key] = item

        day_doc = {
            "date": today,
            "updated_at": now_iso,
            "ofac_date_of_issue": ofac_date_of_issue,
            "dataset_sha256": dataset_sha,
            "added_count": len(day_added),
            "removed_count": len(day_removed),
            "added": [day_added[k] for k in sorted(day_added)],
            "removed": [day_removed[k] for k in sorted(day_removed)],
        }
        entries = [e for e in index["entries"] if e.get("date") != today]
        if day_added or day_removed:
            write_json(day_path, day_doc)
            entries.append({k: day_doc[k] for k in (
                "date", "updated_at", "ofac_date_of_issue", "dataset_sha256",
                "added_count", "removed_count")} | {"path": day_rel})
        elif os.path.exists(day_path):
            os.remove(day_path)
        index["entries"] = sorted(entries, key=lambda e: e["date"], reverse=True)

        # delisted.json: append removals, drop anything that has been relisted.
        relisted = {i["address_normalized"] for i in added}
        kept = [d for d in delisted["addresses"] if d.get("address_normalized") not in relisted]
        kept.extend(removed)
        delisted["addresses"] = sorted(
            kept, key=lambda d: (d.get("removed_at") or "", d.get("address_normalized") or "")
        )

    index["total_entries"] = len(index["entries"])
    delisted["total_delisted"] = len(delisted["addresses"])
    write_json(index_path, index)
    write_json(delisted_path, delisted)

    latest = None
    if index["entries"]:
        latest = load_json(os.path.join(output_dir, index["entries"][0]["path"]))
    write_json(latest_path, latest or _empty_changelog(ofac_date_of_issue))


def _chain_file(chain: str, source_list: str, source_xml_url: str, records: list[dict]) -> dict:
    return {
        "chain": chain,
        "source_list": source_list,
        "source_xml_url": source_xml_url,
        "address_count": len(records),
        "addresses": records,
    }


def _entities_doc(records: list[dict]) -> dict:
    entities: dict[str, dict] = {}
    for r in records:
        for e in r["entities"]:
            ent = entities.get(e["entity_id"])
            if ent is None:
                ent = entities[e["entity_id"]] = json.loads(json.dumps(e))
                ent.update({"chains": [], "addresses": []})
            else:
                for key in ("programs", "aliases", "comments", "related_entities"):
                    for item in e.get(key) or []:
                        if item not in ent[key]:
                            ent[key].append(item)
            if r["address"] not in ent["addresses"]:
                ent["addresses"].append(r["address"])
            for c in r["chains"]:
                if c not in ent["chains"]:
                    ent["chains"].append(c)
    out = []
    for eid in sorted(entities, key=_entity_sort_key):
        ent = entities[eid]
        ent["addresses"].sort()
        ent["chains"].sort()
        ent["address_count"] = len(ent["addresses"])
        out.append(ent)
    return {"total_entities": len(out), "entities": out}


def _programs_doc(records: list[dict]) -> dict:
    programs: dict[str, dict] = {}
    for r in records:
        for e in r["entities"]:
            for p in e.get("programs") or []:
                prog = programs.setdefault(p, {"entities": set(), "addresses": set()})
                prog["entities"].add(e["entity_id"])
                prog["addresses"].add(r["address"])
    return {
        "total_programs": len(programs),
        "programs": {
            p: {
                "address_count": len(v["addresses"]),
                "entity_count": len(v["entities"]),
                "addresses": sorted(v["addresses"]),
            }
            for p, v in sorted(programs.items())
        },
    }


def generate_output(
    categorized: dict[str, list[CategorizedAddress]],
    output_dir: str = "data",
    source_list: str = "SDN",
    source_xml_url: str = SOURCES["SDN"],
    ofac_date_of_issue: str | None = None,
    source_xml_sha256: str | None = None,
    unmapped_tickers: list[str] | None = None,
    static_dir: str | None = "static",
) -> OutputResult:
    """
    Write the v2 dataset, changelog, exports, static site, and manifest.

    Args:
        categorized: chain -> addresses, from ``src.categorize``.
        output_dir: Root output directory (served as Cloudflare static assets).
        source_list: "SDN" or "CONSOLIDATED".
        source_xml_url: URL the source XML was downloaded from.
        ofac_date_of_issue: ``DateOfIssue`` of the source XML (YYYY-MM-DD).
        source_xml_sha256: SHA-256 of the source XML file.
        unmapped_tickers: Tickers missing from config/chain_mapping.yaml.
        static_dir: Directory of site templates to copy in (None to skip).

    Returns:
        OutputResult; ``skipped`` is True when the dataset was unchanged, so
        metadata, changelog, and delisted were left untouched.
    """
    now = _utcnow()
    now_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    today = now.strftime("%Y-%m-%d")

    records = [build_address_record(a) for addrs in categorized.values() for a in addrs]
    dataset_sha = compute_dataset_sha256(records)

    os.makedirs(output_dir, exist_ok=True)
    metadata_path = os.path.join(output_dir, "metadata.json")
    all_path = os.path.join(output_dir, "all_addresses.json")
    prev_meta = load_json(metadata_path)
    unchanged = _dataset_unchanged(prev_meta, dataset_sha, ofac_date_of_issue)

    prev_all = load_json(all_path)
    prev = _previous_records(prev_all)

    # first_seen: carried over for known addresses, otherwise this issue's date.
    seed = ofac_date_of_issue or today
    for r in records:
        r["first_seen"] = (prev.get(r["address_normalized"]) or {}).get("first_seen") or seed

    added: list[dict] = []
    removed: list[dict] = []
    if unchanged:
        logger.info("Dataset unchanged (sha256 %s)", dataset_sha[:12])
        last_updated = prev_meta.get("last_updated")
    else:
        new_keys = {r["address_normalized"] for r in records}
        if prev_all is not None:
            added = [_change_item(r) for r in records if r["address_normalized"] not in prev]
            removed = [
                _change_item(prev[k], first_seen=prev[k].get("first_seen") or None, removed_at=today)
                for k in sorted(prev) if k not in new_keys
            ]
        prev_meta = prev_meta if isinstance(prev_meta, dict) else {}
        # last_updated only moves when the dataset itself changes. For a v1 → v2
        # migration (no previous hash) fall back to comparing the address sets.
        prev_sha = prev_meta.get("dataset_sha256")
        changed = (prev_sha != dataset_sha) if prev_sha else (set(prev) != new_keys)
        last_updated = prev_meta.get("last_updated") if not changed and prev_meta.get("last_updated") else now_iso

    # Tracked address/entity files: rewritten only when their bytes change.
    wrote = False
    chains_dir = os.path.join(output_dir, "chains")
    os.makedirs(chains_dir, exist_ok=True)
    by_chain: dict[str, list[dict]] = {chain: [] for chain in categorized}
    for r in records:
        by_chain.setdefault(r["chain"], []).append(r)
    for chain, chain_records in sorted(by_chain.items()):
        chain_records.sort(key=lambda r: r["address"])
        wrote |= _write_if_changed(
            os.path.join(chains_dir, f"{chain}.json"),
            _chain_file(chain, source_list, source_xml_url, [lean_record(r) for r in chain_records]))
    evm_records = sorted((r for r in records if r["evm_compatible"]),
                         key=lambda r: r["address_normalized"])
    wrote |= _write_if_changed(
        os.path.join(chains_dir, f"{EVM_VIEW}.json"),
        _chain_file(EVM_VIEW, source_list, source_xml_url, [lean_record(r) for r in evm_records]))
    current = {f"{c}.json" for c in by_chain} | {f"{EVM_VIEW}.json"}
    for filename in os.listdir(chains_dir):
        if filename.endswith(".json") and filename not in current:
            logger.info("Removing stale chain file: %s", filename)
            os.remove(os.path.join(chains_dir, filename))
            wrote = True

    records.sort(key=lambda r: (r["chain"], r["address"]))
    lean = [lean_record(r) for r in records]
    wrote |= _write_if_changed(all_path, {
        "source_list": source_list,
        "total_address_count": len(lean),
        "addresses": lean,
    })
    entities_doc = _entities_doc(records)
    wrote |= _write_if_changed(os.path.join(output_dir, "entities.json"), entities_doc)

    if unchanged:
        metadata = prev_meta
    else:
        _update_changelog(output_dir, added, removed, today, now_iso, ofac_date_of_issue, dataset_sha)
        metadata = {
            "schema_version": SCHEMA_VERSION,
            "ofac_date_of_issue": ofac_date_of_issue,
            "source_xml_sha256": source_xml_sha256,
            "dataset_sha256": dataset_sha,
            "last_updated": last_updated,
            "last_checked": now_iso,
            "source_list": source_list,
            "source_xml_url": source_xml_url,
            "total_addresses": len(records),
            "total_unique_entities": entities_doc["total_entities"],
            "chains": {chain: len(rs) for chain, rs in sorted(by_chain.items())},
            "ofac_tickers_found": sorted({t for r in records for t in r["ofac_tickers"]}),
            "unmapped_tickers": sorted(unmapped_tickers or []),
        }
        write_json(metadata_path, metadata)

    # Untracked derived artifacts (gitignored, deployed to Cloudflare).
    if not unchanged or wrote or not _manifest_intact(output_dir):
        write_json(os.path.join(output_dir, "by-address.json"),
                   {r["address_normalized"]: r for r in sorted(lean, key=lambda r: r["address_normalized"])})
        write_json(os.path.join(output_dir, "programs.json"), _programs_doc(records))
        exports.generate_exports(output_dir, records, metadata)
        exports.copy_static(static_dir, output_dir)
        exports.write_manifest(output_dir, metadata)
    elif exports.copy_static(static_dir, output_dir):
        exports.write_manifest(output_dir, metadata)

    if added or removed:
        logger.info("Dataset change: +%d added, -%d removed", len(added), len(removed))
    return OutputResult(skipped=unchanged, dataset_sha256=dataset_sha, last_updated=last_updated,
                        added=len(added), removed=len(removed))


__all__ = ["ENTITY_SUMMARY_FIELDS", "SCHEMA_VERSION", "OutputResult", "build_address_record",
           "compute_dataset_sha256", "generate_output", "lean_record"]
