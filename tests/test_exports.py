"""Tests for src/exports.py — feeds, flat/tabular exports, SQLite, Bloom, Merkle, STIX, manifest."""

import copy
import csv
import hashlib
import json
import os
import re
import sqlite3
import uuid
from datetime import datetime, timezone

import defusedxml.ElementTree as ET
import pytest

import src.output as output_mod
from src import exports
from src.categorize import categorize_addresses_detailed, keccak256, load_chain_mapping
from src.output import generate_output
from src.parse import parse_sdn_xml_detailed

HERE = os.path.dirname(__file__)
FIXTURE_PATH = os.path.join(HERE, "fixtures", "sample_sdn_advanced.xml")
CONFIG_PATH = os.path.join(HERE, "..", "config", "chain_mapping.yaml")
STATIC_DIR = os.path.join(HERE, "..", "static")
REMOVED = "TN2YVFiBnEhM2DFoDqGGoenYbGe8uVJJEY"
ATOM = "{http://www.w3.org/2005/Atom}"


def _load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _freeze(monkeypatch, iso):
    dt = datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    monkeypatch.setattr(output_mod, "_utcnow", lambda: dt)


@pytest.fixture(scope="module")
def categorized():
    parsed = parse_sdn_xml_detailed(FIXTURE_PATH)
    return categorize_addresses_detailed(parsed.addresses, load_chain_mapping(CONFIG_PATH)).chains


@pytest.fixture
def out(tmp_path, categorized, monkeypatch):
    """Two runs: a baseline, then a run in which one Tron address is delisted."""
    cats = copy.deepcopy(categorized)
    _freeze(monkeypatch, "2026-03-24T06:17:00Z")
    generate_output(cats, output_dir=str(tmp_path), ofac_date_of_issue="2026-03-23",
                    source_xml_sha256="ab" * 32, static_dir=STATIC_DIR)
    reduced = {c: [a for a in addrs if a.address != REMOVED] for c, addrs in cats.items()}
    reduced = {c: v for c, v in reduced.items() if v}
    _freeze(monkeypatch, "2026-04-01T06:17:00Z")
    generate_output(reduced, output_dir=str(tmp_path), ofac_date_of_issue="2026-04-01",
                    source_xml_sha256="cd" * 32, static_dir=STATIC_DIR)
    return tmp_path


@pytest.fixture
def by_address(out):
    return _load(out / "by-address.json")


class TestFeeds:
    def test_atom_feed(self, out):
        root = ET.parse(str(out / "feed.xml")).getroot()
        assert root.tag == f"{ATOM}feed"
        for tag in ("id", "title", "updated", "author"):
            assert root.find(f"{ATOM}{tag}") is not None
        assert root.find(f"{ATOM}link[@rel='self']").get("href").endswith("/feed.xml")
        entries = root.findall(f"{ATOM}entry")
        assert len(entries) == 1
        entry = entries[0]
        assert entry.find(f"{ATOM}id").text.startswith("urn:uuid:")
        assert entry.find(f"{ATOM}updated").text == "2026-04-01T06:17:00Z"
        assert "-1 removed" in entry.find(f"{ATOM}title").text
        assert REMOVED in entry.find(f"{ATOM}content").text
        assert entry.find(f"{ATOM}link").get("href").endswith("/changelog/2026-04-01.json")

    def test_json_feed(self, out):
        feed = _load(out / "feed.json")
        assert feed["version"] == "https://jsonfeed.org/version/1.1"
        assert feed["title"] and feed["feed_url"].endswith("/feed.json")
        assert len(feed["items"]) == 1
        item = feed["items"][0]
        assert item["id"] and item["content_text"]
        assert item["date_modified"] == "2026-04-01T06:17:00Z"
        assert item["tags"] == ["removed"]

    def test_base_url_override(self, out, monkeypatch):
        monkeypatch.setenv(exports.BASE_URL_ENV, "https://ofac.example.com/")
        exports.write_feeds(str(out), _load(out / "metadata.json"))
        assert _load(out / "feed.json")["feed_url"] == "https://ofac.example.com/feed.json"


class TestFlatAndTabular:
    def test_txt_lists(self, out, by_address):
        def lines(name):
            return (out / "exports" / name).read_text().splitlines()

        assert lines("all.txt") == sorted(by_address)
        assert lines("evm.txt") == sorted(k for k, r in by_address.items() if r["evm_compatible"])
        assert lines("bitcoin.txt") == sorted(k for k, r in by_address.items() if r["chain"] == "bitcoin")
        assert not (out / "exports" / "tron.txt").exists()  # chain disappeared in run 2
        assert REMOVED not in lines("all.txt")

    def test_csv(self, out, by_address):
        with open(out / "exports" / "all.csv", newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        assert list(rows[0]) == exports.CSV_COLUMNS
        assert {r["address_normalized"] for r in rows} == set(by_address)
        multi = next(r for r in rows if r["address"].startswith("0xd882"))
        assert len(multi["entity_ids"].split(";")) == 2
        assert multi["evm_compatible"] == "true"

    def test_ndjson(self, out, by_address):
        lines = (out / "exports" / "all.ndjson").read_text().splitlines()
        records = [json.loads(line) for line in lines]
        # NDJSON carries the full entity details; by-address.json the summaries.
        assert {r["address_normalized"]: output_mod.lean_record(r) for r in records} == by_address
        for r in records:
            for e in r["entities"]:
                assert {"aliases", "comments", "related_entities"} <= set(e)


class TestSqlite:
    def test_tables_and_queries(self, out, by_address):
        conn = sqlite3.connect(out / "exports" / "naughtylist.sqlite")
        try:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            assert {"metadata", "entities", "addresses", "address_entities", "aliases",
                    "programs", "changelog"} <= tables
            assert conn.execute("SELECT COUNT(*) FROM addresses").fetchone()[0] == len(by_address)
            meta = dict(conn.execute("SELECT key, value FROM metadata"))
            assert meta["schema_version"] == "2.0.0"
            assert meta["dataset_sha256"] == _load(out / "metadata.json")["dataset_sha256"]

            names = {r[0] for r in conn.execute(
                "SELECT e.entity_name FROM address_entities ae JOIN entities e USING (entity_id) "
                "WHERE ae.address_normalized = ?", ("0xd882cfc20f52f2599d84b8e8d58c7fb62cfe344b",))}
            assert len(names) == 2

            evm = conn.execute("SELECT COUNT(*) FROM addresses WHERE evm_compatible = 1").fetchone()[0]
            assert evm == sum(r["evm_compatible"] for r in by_address.values())

            program_entities = {r[0] for r in conn.execute(
                "SELECT entity_id FROM programs WHERE program = 'DPRK3'")}
            assert "39498" in program_entities

            changes = conn.execute(
                "SELECT date, change, address FROM changelog").fetchall()
            assert changes == [("2026-04-01", "removed", REMOVED)]
        finally:
            conn.close()
        assert not [n for n in os.listdir(out / "exports") if n.startswith(".tmp-")]


class TestBloom:
    @pytest.mark.parametrize("name", ["all", "evm"])
    def test_no_false_negatives(self, out, by_address, name):
        params = _load(out / "exports" / "filters" / f"{name}.bloom.json")
        bits = (out / "exports" / "filters" / f"{name}.bloom").read_bytes()
        assert params["byte_length"] == len(bits) == params["bit_count"] // 8
        assert params["file_sha256"] == hashlib.sha256(bits).hexdigest()
        members = [k for k, r in by_address.items() if name == "all" or r["evm_compatible"]]
        assert params["item_count"] == len(members)
        for m in members:
            assert exports.bloom_contains(bits, params["bit_count"], params["hash_count"], m)

    def test_false_positive_rate_near_target(self):
        items = [f"member-{i}" for i in range(2000)]
        m, k = exports.bloom_parameters(len(items))
        bits = bytearray(m // 8)
        for it in items:
            for j in exports.bloom_indexes(it, m, k):
                bits[j >> 3] |= 1 << (j & 7)
        assert all(exports.bloom_contains(bytes(bits), m, k, it) for it in items)
        trials = 20000
        fp = sum(exports.bloom_contains(bytes(bits), m, k, f"other-{i}") for i in range(trials))
        assert fp / trials < 0.001

    def test_parameters(self):
        m, k = exports.bloom_parameters(1000)
        assert m % 8 == 0 and m >= 19170 and k == 13


class TestMerkle:
    def test_keccak_vector(self):
        assert keccak256(b"").hex() == (
            "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470")

    def test_matches_openzeppelin_reference_roots(self):
        # Roots computed with @openzeppelin/merkle-tree StandardMerkleTree.of(values, ["address"]).
        values = ["0x1111111111111111111111111111111111111111",
                  "0x2222222222222222222222222222222222222222",
                  "0x3333333333333333333333333333333333333333"]
        assert exports.build_merkle_tree(values)["root"] == (
            "0xae6afff7b7c4d883d5efd44afa0b98e80317697e8984b4c2de7c54b49c1c4dd4")
        assert exports.build_merkle_tree(values[:1])["root"] == (
            "0xa7409058568815d08a7ad3c7d4fd44cf1dec90c620cb31e55ad24c654f7ba34f")

    def test_evm_tree_and_proofs(self, out, by_address):
        tree = _load(out / "exports" / "merkle" / "evm.json")
        root_txt = (out / "exports" / "merkle" / "evm_root.txt").read_text().strip()
        evm = sorted(k for k, r in by_address.items() if r["evm_compatible"])
        assert tree["format"] == "standard-v1" and tree["leafEncoding"] == ["address"]
        assert tree["root"] == root_txt == tree["tree"][0]
        assert tree["leaf_count"] == len(evm) == len(tree["proofs"])
        assert sorted(tree["proofs"]) == evm
        for addr, p in tree["proofs"].items():
            assert p["leaf"] == "0x" + exports.merkle_leaf(addr).hex()
            assert tree["tree"][p["tree_index"]] == p["leaf"]
            assert exports.verify_merkle_proof(tree["root"], p["leaf"], p["proof"])
        # A non-member leaf / tampered proof does not verify.
        bogus = "0x" + exports.merkle_leaf("0x" + "00" * 20).hex()
        any_proof = next(iter(tree["proofs"].values()))["proof"]
        assert not exports.verify_merkle_proof(tree["root"], bogus, any_proof)

    def test_empty_tree(self):
        tree = exports.build_merkle_tree([])
        assert tree["leaf_count"] == 0 and tree["root"] == "0x" + "00" * 32


class TestStix:
    ID_RE = re.compile(r"^[a-z0-9-]+--[0-9a-f]{8}-[0-9a-f]{4}-5[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
    TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")

    def test_bundle_structure(self, out, by_address):
        bundle = _load(out / "exports" / "stix2.json")
        assert bundle["type"] == "bundle" and "spec_version" not in bundle
        assert self.ID_RE.match(bundle["id"])
        objects = bundle["objects"]
        ids = {o["id"] for o in objects}
        assert len(ids) == len(objects)
        for o in objects:
            assert o["spec_version"] == "2.1"
            assert o["id"].split("--")[0] == o["type"]
            assert self.TS_RE.match(o["created"])
            if o["type"] != "marking-definition":  # predefined TLP markings have no modified
                assert self.TS_RE.match(o["modified"])
                assert self.ID_RE.match(o["id"])
            for ref in [o.get("created_by_ref")] + o.get("object_marking_refs", []):
                assert ref is None or ref in ids

        indicators = [o for o in objects if o["type"] == "indicator"]
        assert {o["x_ofac_address_normalized"] for o in indicators} == set(by_address)
        for ind in indicators:
            assert ind["pattern_type"] == "stix"
            assert ind["pattern"].startswith("[x-crypto-wallet:address = '")
            assert self.TS_RE.match(ind["valid_from"])

        rels = [o for o in objects if o["type"] == "relationship"]
        assert rels and all(r["source_ref"] in ids and r["target_ref"] in ids for r in rels)
        parties = [o for o in objects if o["type"] == "identity" and "x_ofac_entity_id" in o]
        assert {p["x_ofac_entity_id"] for p in parties} == {
            e["entity_id"] for r in by_address.values() for e in r["entities"]}

    def test_deterministic_ids(self, by_address):
        records = list(by_address.values())
        meta = {"dataset_sha256": "f" * 64, "last_updated": "2026-04-01T06:17:00Z"}
        assert exports.build_stix_bundle(records, meta) == exports.build_stix_bundle(records, meta)
        expected = f"indicator--{uuid.uuid5(exports._NAMESPACE, 'indicator:' + records[0]['address_normalized'])}"
        assert any(o["id"] == expected for o in exports.build_stix_bundle(records, meta)["objects"])


class TestManifestAndStatic:
    def test_static_templates_copied(self, out):
        for name in exports.STATIC_FILES:
            with open(os.path.join(STATIC_DIR, name), "rb") as f:
                assert (out / name).read_bytes() == f.read()

    def test_manifest_covers_every_file(self, out):
        manifest = _load(out / "manifest.json")
        meta = _load(out / "metadata.json")
        for key in ("ofac_date_of_issue", "source_xml_sha256", "dataset_sha256"):
            assert manifest[key] == meta[key]
        on_disk = sorted(
            os.path.relpath(os.path.join(d, n), out).replace(os.sep, "/")
            for d, _, files in os.walk(out) for n in files
        )
        expected = [p for p in on_disk if p not in ("manifest.json", "SHA256SUMS")]
        assert [f["path"] for f in manifest["files"]] == expected
        assert manifest["file_count"] == len(expected)
        for f in manifest["files"]:
            data = (out / f["path"]).read_bytes()
            assert f["sha256"] == hashlib.sha256(data).hexdigest() and f["bytes"] == len(data)
        for rel in ("chains/evm.json", "exports/naughtylist.sqlite", "exports/stix2.json",
                    "exports/filters/all.bloom", "exports/merkle/evm_root.txt", "feed.xml",
                    "feed.json", "delisted.json", "changelog/latest.json", "index.html"):
            assert rel in expected

    def test_sha256sums_format(self, out):
        manifest = _load(out / "manifest.json")
        lines = (out / "SHA256SUMS").read_text().splitlines()
        assert lines == [f"{f['sha256']}  {f['path']}" for f in manifest["files"]]

    def test_static_change_on_noop_run_refreshes_manifest(self, tmp_path, categorized, monkeypatch):
        static = tmp_path / "static"
        static.mkdir()
        (static / "index.html").write_text("<p>v1</p>")
        data = tmp_path / "data"
        _freeze(monkeypatch, "2026-03-24T06:17:00Z")
        generate_output(copy.deepcopy(categorized), output_dir=str(data),
                        ofac_date_of_issue="2026-03-23", static_dir=str(static))
        meta_before = (data / "metadata.json").read_bytes()
        (static / "index.html").write_text("<p>v2</p>")
        _freeze(monkeypatch, "2026-03-24T12:17:00Z")
        result = generate_output(copy.deepcopy(categorized), output_dir=str(data),
                                 ofac_date_of_issue="2026-03-23", static_dir=str(static))
        assert result.skipped is True
        assert (data / "index.html").read_text() == "<p>v2</p>"
        assert (data / "metadata.json").read_bytes() == meta_before
        entry = next(f for f in _load(data / "manifest.json")["files"] if f["path"] == "index.html")
        assert entry["sha256"] == hashlib.sha256(b"<p>v2</p>").hexdigest()

    def test_missing_static_dir_is_skipped(self, tmp_path):
        assert exports.copy_static(str(tmp_path / "nope"), str(tmp_path)) is False
        assert exports.copy_static(None, str(tmp_path)) is False
