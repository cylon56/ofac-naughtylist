"""Tests for src/fetch.py — source URLs and hashing (no network)."""

import hashlib

import pytest

from src.fetch import SOURCES, URLS, download_sdn_xml, sha256_file


def test_sources_are_canonical_ofac_urls():
    assert SOURCES == {
        "SDN": "https://sanctionslistservice.ofac.treas.gov/api/publicationpreview/exports/sdn_advanced.xml",
        "CONSOLIDATED": "https://sanctionslistservice.ofac.treas.gov/api/publicationpreview/exports/cons_advanced.xml",
    }
    assert URLS is SOURCES


def test_sha256_file_matches_hashlib(tmp_path):
    data = b"<Sanctions/>" * 300_000  # > 1 chunk
    path = tmp_path / "x.xml"
    path.write_bytes(data)
    assert sha256_file(str(path)) == hashlib.sha256(data).hexdigest()


def test_sha256_empty_file(tmp_path):
    path = tmp_path / "empty.xml"
    path.write_bytes(b"")
    assert sha256_file(str(path)) == hashlib.sha256(b"").hexdigest()


def test_unknown_source_rejected():
    with pytest.raises(ValueError):
        download_sdn_xml(source="NOPE")
