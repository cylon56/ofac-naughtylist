"""Tests for src/output.py (schema v2.0.0) and the src/main.py circuit breaker."""

import copy
import json
import os
import sys
from datetime import datetime, timezone

import pytest

import src.output as output_mod
from src.categorize import categorize_addresses_detailed, load_chain_mapping, normalize_address
from src.main import check_circuit_breaker, main
from src.output import (
    ENTITY_SUMMARY_FIELDS, SCHEMA_VERSION, build_address_record, compute_dataset_sha256,
    generate_output, lean_record,
)
from src.parse import parse_sdn_xml_detailed

HERE = os.path.dirname(__file__)
FIXTURE_PATH = os.path.join(HERE, "fixtures", "sample_sdn_advanced.xml")
RICH_FIXTURE_PATH = os.path.join(HERE, "fixtures", "rich_sdn_advanced.xml")
CONFIG_PATH = os.path.join(HERE, "..", "config", "chain_mapping.yaml")
STATIC_DIR = os.path.join(HERE, "..", "static")
ISSUE = "2026-03-23"
XML_SHA = "ab" * 32


def _load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _snapshot(root):
    """relative path -> bytes for every file under root."""
    out = {}
    for d, _, files in os.walk(root):
        for name in files:
            p = os.path.join(d, name)
            with open(p, "rb") as f:
                out[os.path.relpath(p, root)] = f.read()
    return out


def _freeze(monkeypatch, iso):
    dt = datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    monkeypatch.setattr(output_mod, "_utcnow", lambda: dt)


@pytest.fixture(scope="module")
def categorized_result():
    parsed = parse_sdn_xml_detailed(FIXTURE_PATH)
    return categorize_addresses_detailed(parsed.addresses, load_chain_mapping(CONFIG_PATH))


@pytest.fixture
def categorized(categorized_result):
    return copy.deepcopy(categorized_result.chains)


def _generate(categorized, out, **kw):
    params = dict(ofac_date_of_issue=ISSUE, source_xml_sha256=XML_SHA,
                  unmapped_tickers=["NEWTICKER"], static_dir=STATIC_DIR)
    params.update(kw)
    return generate_output(categorized, output_dir=str(out), **params)


@pytest.fixture
def output_dir(tmp_path, categorized, monkeypatch):
    _freeze(monkeypatch, "2026-03-24T06:17:00Z")
    _generate(categorized, tmp_path)
    return str(tmp_path)


def _without(categorized, address):
    out = {}
    for chain, addrs in categorized.items():
        kept = [a for a in addrs if a.address != address]
        if kept:
            out[chain] = kept
    return out


ADDRESS_FIELDS = {
    "address", "address_normalized", "address_checksum", "chain", "chains", "ofac_tickers",
    "evm_compatible", "entity_id", "entity_name", "programs", "date_listed",
    "entity_designation_date", "first_seen", "source_feature_ids", "entities",
}


class TestChainFiles:
    def test_chain_files_created(self, output_dir):
        files = os.listdir(os.path.join(output_dir, "chains"))
        for name in ("ethereum.json", "bitcoin.json", "tron.json", "unknown.json", "evm.json"):
            assert name in files

    def test_chain_file_schema(self, output_dir):
        data = _load(os.path.join(output_dir, "chains", "ethereum.json"))
        assert data["chain"] == "ethereum"
        assert data["source_list"] == "SDN"
        assert data["source_xml_url"].startswith("https://sanctionslistservice.ofac.treas.gov/")
        assert "last_updated" not in data
        assert data["address_count"] == len(data["addresses"]) > 0
        for addr in data["addresses"]:
            assert ADDRESS_FIELDS <= set(addr)

    def test_address_field_types(self, output_dir):
        for addr in _load(os.path.join(output_dir, "chains", "bitcoin.json"))["addresses"]:
            assert isinstance(addr["entity_id"], str)
            assert isinstance(addr["evm_compatible"], bool)
            assert isinstance(addr["source_feature_ids"], list)
            assert addr["first_seen"] == ISSUE
            assert addr["address_checksum"] is None
            for e in addr["entities"]:
                assert isinstance(e["entity_id"], str)
                assert set(e) == set(ENTITY_SUMMARY_FIELDS)

    def test_evm_checksum(self, output_dir):
        for addr in _load(os.path.join(output_dir, "chains", "ethereum.json"))["addresses"]:
            assert addr["address_normalized"] == addr["address"].lower()
            assert addr["address_checksum"].lower() == addr["address_normalized"]

    def test_evm_view_is_union_of_evm_compatible(self, output_dir):
        evm = _load(os.path.join(output_dir, "chains", "evm.json"))
        all_addrs = _load(os.path.join(output_dir, "all_addresses.json"))["addresses"]
        expected = sorted(a["address_normalized"] for a in all_addrs if a["evm_compatible"])
        got = [a["address_normalized"] for a in evm["addresses"]]
        assert evm["chain"] == "evm"
        assert got == expected and len(set(got)) == len(got)
        assert evm["address_count"] == len(expected) == 3

    def test_evm_view_not_counted_as_chain(self, output_dir):
        assert "evm" not in _load(os.path.join(output_dir, "metadata.json"))["chains"]

    def test_stale_chain_files_removed(self, tmp_path, categorized):
        (tmp_path / "chains").mkdir()
        (tmp_path / "chains" / "dogecoin.json").write_text("{}")
        _generate(categorized, tmp_path)
        assert not (tmp_path / "chains" / "dogecoin.json").exists()
        assert (tmp_path / "chains" / "evm.json").exists()


class TestCoreDocuments:
    def test_all_addresses(self, output_dir):
        data = _load(os.path.join(output_dir, "all_addresses.json"))
        assert data["source_list"] == "SDN"
        assert data["total_address_count"] == len(data["addresses"])
        assert all(ADDRESS_FIELDS <= set(a) for a in data["addresses"])
        total_from_chains = sum(
            _load(os.path.join(output_dir, "chains", f))["address_count"]
            for f in os.listdir(os.path.join(output_dir, "chains")) if f != "evm.json"
        )
        assert data["total_address_count"] == total_from_chains

    def test_by_address_contract(self, output_dir):
        by_addr = _load(os.path.join(output_dir, "by-address.json"))
        all_addrs = _load(os.path.join(output_dir, "all_addresses.json"))["addresses"]
        assert set(by_addr) == {a["address_normalized"] for a in all_addrs}
        for key, rec in by_addr.items():
            assert key == rec["address_normalized"] == normalize_address(rec["address"])
            assert ADDRESS_FIELDS <= set(rec)
        # Case-insensitive EVM / bech32 keys are lowercase.
        assert "0x7f367cc41522ce07553e823bf3be79a889debe1b" in by_addr
        assert "bc1qxy2kgdygjrsqtzq2n0yrf2493p83kkfjhx0wlh" in by_addr

    def test_entities_contract(self, output_dir):
        doc = _load(os.path.join(output_dir, "entities.json"))
        assert doc["total_entities"] == len(doc["entities"])
        ids = [e["entity_id"] for e in doc["entities"]]
        assert all(isinstance(i, str) for i in ids)
        assert ids == sorted(ids, key=int)
        lazarus = next(e for e in doc["entities"] if e["entity_id"] == "39498")
        # 0xd882... is listed under two entities, so it counts for both.
        assert lazarus["address_count"] == len(lazarus["addresses"]) == 3
        assert "0xd882cFc20F52f2599D84b8e8D58C7FB62cfE344b" in lazarus["addresses"]
        assert set(lazarus["chains"]) == {"bitcoin", "ethereum"}
        for key in ("entity_name", "aliases", "programs", "comments", "related_entities", "party_type"):
            assert key in lazarus

    def test_programs_contract(self, output_dir):
        doc = _load(os.path.join(output_dir, "programs.json"))
        assert doc["total_programs"] == len(doc["programs"])
        sdgt = doc["programs"]["SDGT"]
        assert sdgt["entity_count"] == 2
        assert sdgt["address_count"] == len(sdgt["addresses"])
        assert "rHb9CJAWyB4rj91VRWn96DkukG4bwdtyTh" in sdgt["addresses"]

    def test_metadata_v2(self, output_dir):
        meta = _load(os.path.join(output_dir, "metadata.json"))
        assert meta["schema_version"] == SCHEMA_VERSION == "2.0.0"
        assert meta["ofac_date_of_issue"] == ISSUE
        assert meta["source_xml_sha256"] == XML_SHA
        assert len(meta["dataset_sha256"]) == 64
        assert meta["last_updated"] == meta["last_checked"] == "2026-03-24T06:17:00Z"
        assert meta["unmapped_tickers"] == ["NEWTICKER"]
        assert meta["total_addresses"] == sum(meta["chains"].values())
        assert meta["total_unique_entities"] == _load(
            os.path.join(output_dir, "entities.json"))["total_entities"]
        assert "NEWTICKER" in meta["ofac_tickers_found"]
        for chain, count in meta["chains"].items():
            assert _load(os.path.join(output_dir, "chains", f"{chain}.json"))["address_count"] == count

    def test_initial_changelog_files_are_valid_and_empty(self, output_dir):
        latest = _load(os.path.join(output_dir, "changelog", "latest.json"))
        assert latest["added"] == [] and latest["removed"] == []
        assert latest["added_count"] == latest["removed_count"] == 0
        index = _load(os.path.join(output_dir, "changelog", "index.json"))
        assert index == {"entries": [], "total_entries": 0}
        assert _load(os.path.join(output_dir, "delisted.json")) == {
            "addresses": [], "total_delisted": 0}


# Snapshot paths of tracked (committed) dataset files; everything else is a
# gitignored build artifact regenerated for Cloudflare.
def _tracked(snapshot):
    derived = ("by-address.json", "programs.json", "feed.xml", "feed.json", "manifest.json",
               "SHA256SUMS", "_headers", "index.html", "llms.txt", "openapi.json")
    return {k: v for k, v in snapshot.items()
            if k not in derived and not k.startswith("exports" + os.sep)}


class TestLeanEntities:
    @pytest.fixture
    def rich_out(self, tmp_path, monkeypatch):
        parsed = parse_sdn_xml_detailed(RICH_FIXTURE_PATH)
        cats = categorize_addresses_detailed(parsed.addresses, load_chain_mapping(CONFIG_PATH)).chains
        _freeze(monkeypatch, "2026-03-24T06:17:00Z")
        _generate(cats, tmp_path)
        return tmp_path

    def test_address_files_hold_entity_summaries_only(self, rich_out):
        docs = [_load(rich_out / "all_addresses.json")["addresses"],
                list(_load(rich_out / "by-address.json").values())]
        docs += [_load(rich_out / "chains" / f)["addresses"] for f in os.listdir(rich_out / "chains")]
        for records in docs:
            for r in records:
                for e in r["entities"]:
                    assert set(e) == set(ENTITY_SUMMARY_FIELDS)
        raw = (rich_out / "all_addresses.json").read_text()
        assert "CRYPTOJOHN" not in raw and "Remark about individual" not in raw

    def test_entities_json_keeps_full_details(self, rich_out):
        ents = {e["entity_id"]: e for e in _load(rich_out / "entities.json")["entities"]}
        john = ents["100"]
        assert john["aliases"] == ["CRYPTOJOHN"]
        assert set(john["comments"]) == {"Remark about individual 100.", "No associated forks."}
        assert {r["entity_id"] for r in john["related_entities"]} == {"200", "300"}
        assert john["address_count"] == 2 and john["chains"] == ["dogecoin", "ethereum"]
        assert ents["200"]["related_entities"][0]["entity_name"] == "DOE John"

    def test_exports_keep_full_details(self, rich_out):
        import sqlite3
        conn = sqlite3.connect(rich_out / "exports" / "naughtylist.sqlite")
        try:
            assert conn.execute("SELECT alias FROM aliases WHERE entity_id = '100'").fetchall() == [
                ("CRYPTOJOHN",)]
            comments, related = conn.execute(
                "SELECT comments, related_entities FROM entities WHERE entity_id = '100'").fetchone()
        finally:
            conn.close()
        assert "Remark about individual 100." in json.loads(comments)
        assert len(json.loads(related)) == 2
        stix = _load(rich_out / "exports" / "stix2.json")
        john = next(o for o in stix["objects"] if o.get("x_ofac_entity_id") == "100")
        assert john["x_ofac_aliases"] == ["CRYPTOJOHN"]
        ndjson = (rich_out / "exports" / "all.ndjson").read_text()
        assert "CRYPTOJOHN" in ndjson

    def test_lean_record(self, categorized):
        addr = next(a for addrs in categorized.values() for a in addrs)
        full = build_address_record(addr)
        lean = lean_record(full)
        assert set(lean) == set(full)
        assert all(set(e) == set(ENTITY_SUMMARY_FIELDS) for e in lean["entities"])
        assert full["entities"][0].keys() >= {"aliases", "comments", "related_entities"}


class TestDatasetHash:
    def test_hash_is_order_independent_and_ignores_first_seen(self, categorized):
        records = [build_address_record(a) for addrs in categorized.values() for a in addrs]
        h = compute_dataset_sha256(records)
        shuffled = list(reversed(copy.deepcopy(records)))
        for r in shuffled:
            r["first_seen"] = "1999-01-01"
        assert compute_dataset_sha256(shuffled) == h
        shuffled[0]["entity_name"] = "CHANGED"
        assert compute_dataset_sha256(shuffled) != h


class TestContentAddressedUpdates:
    def test_unchanged_rerun_is_noop(self, tmp_path, categorized, monkeypatch):
        _freeze(monkeypatch, "2026-03-24T06:17:00Z")
        first = _generate(categorized, tmp_path)
        before = _snapshot(tmp_path)
        _freeze(monkeypatch, "2026-03-24T12:17:00Z")
        second = _generate(categorized, tmp_path)
        assert first.skipped is False and second.skipped is True
        assert second.dataset_sha256 == first.dataset_sha256
        assert _snapshot(tmp_path) == before  # not even last_checked moves

    def test_new_issue_date_rewrites_but_keeps_last_updated(self, tmp_path, categorized, monkeypatch):
        _freeze(monkeypatch, "2026-03-24T06:17:00Z")
        _generate(categorized, tmp_path)
        _freeze(monkeypatch, "2026-03-25T06:17:00Z")
        result = _generate(categorized, tmp_path, ofac_date_of_issue="2026-03-25")
        meta = _load(tmp_path / "metadata.json")
        assert result.skipped is False
        assert meta["ofac_date_of_issue"] == "2026-03-25"
        assert meta["last_checked"] == "2026-03-25T06:17:00Z"
        assert meta["last_updated"] == "2026-03-24T06:17:00Z"
        assert not any(n.startswith("2026") for n in os.listdir(tmp_path / "changelog"))

    def test_fresh_checkout_rebuilds_derived_only(self, tmp_path, categorized, monkeypatch):
        """CI checkout: gitignored artifacts are absent; tracked files must not change."""
        _freeze(monkeypatch, "2026-03-24T06:17:00Z")
        _generate(categorized, tmp_path)
        full = _snapshot(tmp_path)
        tracked = _tracked(full)
        for rel in set(full) - set(tracked):
            os.remove(tmp_path / rel)
        _freeze(monkeypatch, "2026-03-24T12:17:00Z")
        assert _generate(categorized, tmp_path).skipped is True
        assert _snapshot(tmp_path) == full  # derived rebuilt byte-for-byte, tracked untouched

    def test_schema_migration_rewrites_address_files_only(self, tmp_path, categorized, monkeypatch):
        """Unchanged dataset with stale address files: rewrite them, keep metadata/changelog."""
        _freeze(monkeypatch, "2026-03-24T06:17:00Z")
        _generate(categorized, tmp_path)
        before = _snapshot(tmp_path)
        all_path = tmp_path / "all_addresses.json"
        doc = _load(all_path)
        for r in doc["addresses"]:
            for e in r["entities"]:
                e["aliases"] = []
        all_path.write_text(json.dumps(doc))
        _freeze(monkeypatch, "2026-03-24T12:17:00Z")
        assert _generate(categorized, tmp_path).skipped is True
        assert _snapshot(tmp_path) == before

    def test_removal_and_relisting_changelog(self, tmp_path, categorized, monkeypatch):
        target = "TN2YVFiBnEhM2DFoDqGGoenYbGe8uVJJEY"
        _freeze(monkeypatch, "2026-03-24T06:17:00Z")
        _generate(categorized, tmp_path)

        # Day 2: one address delisted.
        _freeze(monkeypatch, "2026-04-01T06:17:00Z")
        result = _generate(_without(categorized, target), tmp_path, ofac_date_of_issue="2026-04-01")
        assert (result.added, result.removed) == (0, 1)
        meta = _load(tmp_path / "metadata.json")
        assert meta["last_updated"] == "2026-04-01T06:17:00Z"
        day = _load(tmp_path / "changelog" / "2026-04-01.json")
        assert day["removed_count"] == 1 and day["added_count"] == 0
        assert day["removed"][0]["address"] == target
        assert day["removed"][0]["removed_at"] == "2026-04-01"
        assert day["removed"][0]["first_seen"] == ISSUE
        assert _load(tmp_path / "changelog" / "latest.json") == day
        index = _load(tmp_path / "changelog" / "index.json")
        assert index["total_entries"] == 1
        assert index["entries"][0]["path"] == "changelog/2026-04-01.json"
        delisted = _load(tmp_path / "delisted.json")
        assert delisted["total_delisted"] == 1
        assert delisted["addresses"][0]["address_normalized"] == target
        assert target not in _load(tmp_path / "by-address.json")

        # Day 3: it comes back; first_seen restarts, others keep theirs.
        _freeze(monkeypatch, "2026-04-05T06:17:00Z")
        result = _generate(categorized, tmp_path, ofac_date_of_issue="2026-04-05")
        assert (result.added, result.removed) == (1, 0)
        by_addr = _load(tmp_path / "by-address.json")
        assert by_addr[target]["first_seen"] == "2026-04-05"
        assert by_addr["0x7f367cc41522ce07553e823bf3be79a889debe1b"]["first_seen"] == ISSUE
        latest = _load(tmp_path / "changelog" / "latest.json")
        assert latest["date"] == "2026-04-05" and latest["added"][0]["address"] == target
        index = _load(tmp_path / "changelog" / "index.json")
        assert [e["date"] for e in index["entries"]] == ["2026-04-05", "2026-04-01"]
        assert _load(tmp_path / "delisted.json")["total_delisted"] == 0

    def test_same_day_flip_cancels(self, tmp_path, categorized, monkeypatch):
        target = "TN2YVFiBnEhM2DFoDqGGoenYbGe8uVJJEY"
        _freeze(monkeypatch, "2026-03-24T06:17:00Z")
        _generate(categorized, tmp_path)
        _freeze(monkeypatch, "2026-04-01T06:17:00Z")
        _generate(_without(categorized, target), tmp_path, ofac_date_of_issue="2026-04-01")
        _freeze(monkeypatch, "2026-04-01T12:17:00Z")
        _generate(categorized, tmp_path, ofac_date_of_issue="2026-04-01")
        assert not (tmp_path / "changelog" / "2026-04-01.json").exists()
        assert _load(tmp_path / "changelog" / "index.json")["entries"] == []

    def test_v1_migration_preserves_last_updated(self, tmp_path, categorized, monkeypatch):
        records = [a for addrs in categorized.values() for a in addrs]
        (tmp_path / "all_addresses.json").write_text(json.dumps({
            "source_list": "SDN",
            "total_address_count": len(records),
            "addresses": [{"address": a.address, "chain": a.chain, "entity_id": int(a.entity_id)}
                          for a in records],
        }))
        (tmp_path / "metadata.json").write_text(json.dumps({
            "schema_version": "1.0.0", "last_updated": "2025-01-01T00:00:00Z",
            "total_addresses": len(records)}))
        _freeze(monkeypatch, "2026-03-24T06:17:00Z")
        result = _generate(categorized, tmp_path)
        meta = _load(tmp_path / "metadata.json")
        assert result.skipped is False and (result.added, result.removed) == (0, 0)
        assert meta["schema_version"] == "2.0.0"
        assert meta["last_updated"] == "2025-01-01T00:00:00Z"
        assert _load(tmp_path / "changelog" / "index.json")["entries"] == []


class TestEmptyChain:
    def test_empty_chain_produces_empty_array(self, tmp_path):
        generate_output({"ethereum": []}, output_dir=str(tmp_path), static_dir=None)
        data = _load(tmp_path / "chains" / "ethereum.json")
        assert data["addresses"] == [] and data["address_count"] == 0
        assert _load(tmp_path / "chains" / "evm.json")["address_count"] == 0
        assert _load(tmp_path / "metadata.json")["total_addresses"] == 0


class TestCircuitBreaker:
    def test_unit_rules(self):
        assert check_circuit_breaker(11, 100, None) is None
        assert check_circuit_breaker(11, 100, 100) is None
        assert check_circuit_breaker(11, 95, 100) is None  # exactly 5% is allowed
        assert "dropped" in check_circuit_breaker(11, 94, 100)
        assert check_circuit_breaker(11, 94, 100, force=True) is None
        assert "feature types" in check_circuit_breaker(0, 100, 100, force=True)
        assert "no digital currency" in check_circuit_breaker(11, 0, None, force=True)

    def _run_main(self, monkeypatch, out, *extra):
        monkeypatch.setattr(sys, "argv", [
            "src.main", "--xml", FIXTURE_PATH, "--config", CONFIG_PATH,
            "--output-dir", str(out), "--static-dir", STATIC_DIR, *extra,
        ])
        return main()

    def test_main_writes_v2_output(self, tmp_path, monkeypatch):
        out = tmp_path / "data"
        assert self._run_main(monkeypatch, out) == 0
        meta = _load(out / "metadata.json")
        assert meta["schema_version"] == "2.0.0"
        assert meta["ofac_date_of_issue"] == ISSUE
        assert len(meta["source_xml_sha256"]) == 64
        assert meta["unmapped_tickers"] == ["NEWTICKER"]
        assert (out / "manifest.json").exists()

    def test_main_aborts_on_large_drop_without_writing(self, tmp_path, monkeypatch):
        out = tmp_path / "data"
        out.mkdir()
        (out / "metadata.json").write_text(json.dumps({"total_addresses": 1000}))
        assert self._run_main(monkeypatch, out) == 1
        assert sorted(os.listdir(out)) == ["metadata.json"]
        assert self._run_main(monkeypatch, out, "--force") == 0
        assert _load(out / "metadata.json")["total_addresses"] == 13

    def test_main_aborts_when_no_feature_types(self, tmp_path, monkeypatch):
        xml = tmp_path / "empty.xml"
        xml.write_text('<?xml version="1.0"?><Sanctions><DateOfIssue><Year>2026</Year>'
                       '<Month>1</Month><Day>1</Day></DateOfIssue></Sanctions>')
        out = tmp_path / "data"
        monkeypatch.setattr(sys, "argv", ["src.main", "--xml", str(xml), "--config", CONFIG_PATH,
                                          "--output-dir", str(out), "--force"])
        assert main() == 1
        assert not out.exists()

    def test_main_logs_exception(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setattr(sys, "argv", ["src.main", "--xml", str(tmp_path / "missing.xml"),
                                          "--output-dir", str(tmp_path / "data")])
        assert main() == 1
        failure = [r for r in caplog.records if r.getMessage() == "Pipeline failed"]
        assert failure and failure[0].exc_info is not None
