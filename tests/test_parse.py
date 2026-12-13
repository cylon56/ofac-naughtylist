"""Tests for src/parse.py — XML parsing and address extraction."""

import os

import pytest

from src.parse import (
    ParseResult,
    RawAddress,
    SanctionedAddress,
    get_namespace,
    parse_sdn_xml,
    parse_sdn_xml_detailed,
)

FIXTURE_PATH = os.path.join(os.path.dirname(__file__), "fixtures", "sample_sdn_advanced.xml")
RICH_FIXTURE_PATH = os.path.join(os.path.dirname(__file__), "fixtures", "rich_sdn_advanced.xml")


class TestGetNamespace:
    def test_extracts_namespace(self):
        import xml.etree.ElementTree as ET
        tree = ET.parse(FIXTURE_PATH)
        root = tree.getroot()
        ns = get_namespace(root)
        assert "ns" in ns
        assert "sanctionslistservice.ofac.treas.gov" in ns["ns"]

    def test_no_namespace(self):
        import xml.etree.ElementTree as ET
        root = ET.fromstring("<Root><Child/></Root>")
        ns = get_namespace(root)
        assert ns == {}


class TestParseSdnXml:
    @pytest.fixture
    def addresses(self):
        return parse_sdn_xml(FIXTURE_PATH)

    def test_returns_list_of_sanctioned_addresses(self, addresses):
        assert isinstance(addresses, list)
        assert all(isinstance(a, RawAddress) for a in addresses)
        assert SanctionedAddress is RawAddress  # backward-compatible alias

    def test_extracts_correct_count(self, addresses):
        # 3 from entity 1 + 4 from entity 2 + 5 from entity 3 + 1 from entity 4 + 1 from entity 5 + 1 from entity 6 = 15
        assert len(addresses) == 15

    def test_extracts_eth_addresses(self, addresses):
        eth_addrs = [a for a in addresses if a.ofac_ticker == "ETH"]
        assert len(eth_addrs) == 3  # 2 from LAZARUS + 1 from GARANTEX
        assert any(a.address == "0x7F367cC41522cE07553e823bf3be79A889DEbe1B" for a in eth_addrs)

    def test_entity_metadata_linked(self, addresses):
        lazarus_addrs = [a for a in addresses if a.entity_id == "39498"]
        assert len(lazarus_addrs) == 3
        for a in lazarus_addrs:
            assert a.entity_name == "LAZARUS GROUP"
            assert "CYBER2" in a.programs
            assert "DPRK3" in a.programs
            assert a.date_listed == "2022-04-14"

    def test_xbt_addresses(self, addresses):
        xbt_addrs = [a for a in addresses if a.ofac_ticker == "XBT"]
        assert len(xbt_addrs) == 2
        assert any(a.address.startswith("bc1") for a in xbt_addrs)
        assert any(a.address.startswith("1A1z") for a in xbt_addrs)

    def test_multi_ticker_address(self, addresses):
        """Same address listed under ETH and USDT should produce separate records."""
        dup_addr = "0xd882cFc20F52f2599D84b8e8D58C7FB62cfE344b"
        dup_records = [a for a in addresses if a.address == dup_addr]
        assert len(dup_records) == 3  # ETH from entity 1, ETH + USDT from entity 2
        tickers = {a.ofac_ticker for a in dup_records}
        assert "ETH" in tickers
        assert "USDT" in tickers

    def test_tron_address(self, addresses):
        usdt_addrs = [a for a in addresses if a.ofac_ticker == "USDT"]
        tron_addrs = [a for a in usdt_addrs if a.address.startswith("T")]
        assert len(tron_addrs) == 1
        assert tron_addrs[0].address == "TN2YVFiBnEhM2DFoDqGGoenYbGe8uVJJEY"

    def test_unknown_ticker(self, addresses):
        unknown = [a for a in addresses if a.ofac_ticker == "NEWTICKER"]
        assert len(unknown) == 1
        assert unknown[0].entity_name == "UNKNOWN TICKER ENTITY"

    def test_feature_ids_extracted(self, addresses):
        lazarus_eth = [a for a in addresses if a.entity_id == "39498" and a.ofac_ticker == "ETH"]
        feature_ids = {a.feature_id for a in lazarus_eth}
        assert 52341 in feature_ids
        assert 52342 in feature_ids

    def test_addresses_stripped(self, addresses):
        """All addresses should have no leading/trailing whitespace."""
        for a in addresses:
            assert a.address == a.address.strip()

    def test_various_chains(self, addresses):
        """Entity 3 has XMR, LTC, DASH, ZEC, XRP addresses."""
        entity3 = [a for a in addresses if a.entity_id == "50001"]
        assert len(entity3) == 5
        tickers = {a.ofac_ticker for a in entity3}
        assert tickers == {"XMR", "LTC", "DASH", "ZEC", "XRP"}


class TestParseSdnXmlDetailed:
    def test_sample_fixture_metadata(self):
        result = parse_sdn_xml_detailed(FIXTURE_PATH)
        assert isinstance(result, ParseResult)
        # Attribute-style <DateOfIssue Day= Month= Year=/>
        assert result.ofac_date_of_issue == "2026-03-23"
        assert result.digital_currency_feature_type_count == 11
        assert result.source_xml_sha256 is None
        assert len(result.addresses) == 15

    def test_wrapper_matches_detailed(self):
        plain = parse_sdn_xml(FIXTURE_PATH)
        detailed = parse_sdn_xml_detailed(FIXTURE_PATH).addresses
        assert plain == detailed

    def test_entity_id_is_string(self):
        for a in parse_sdn_xml(FIXTURE_PATH):
            assert isinstance(a.entity_id, str)
            assert isinstance(a.feature_id, int)

    def test_date_listed_alias(self):
        for a in parse_sdn_xml(FIXTURE_PATH):
            assert a.date_listed == a.entity_designation_date


class TestRichFixture:
    @pytest.fixture(scope="class")
    def result(self):
        return parse_sdn_xml_detailed(RICH_FIXTURE_PATH)

    @pytest.fixture(scope="class")
    def by_feature(self, result):
        return {a.feature_id: a for a in result.addresses}

    def test_date_of_issue_child_elements(self, result):
        assert result.ofac_date_of_issue == "2026-12-10"

    def test_feature_type_count(self, result):
        # ETH, USDT, DOGE, BNB, NEWCOIN (Email Address is not a digital currency type)
        assert result.digital_currency_feature_type_count == 5

    def test_only_digital_currency_features(self, result):
        assert {a.feature_id for a in result.addresses} == {5001, 5002, 6001, 6002, 7001}
        assert all("@" not in a.address for a in result.addresses)

    def test_party_without_addresses_skipped(self, result):
        assert "300" not in {a.entity_id for a in result.addresses}

    def test_party_type_individual(self, by_feature):
        assert by_feature[5001].party_type == "Individual"

    def test_party_type_entity(self, by_feature):
        assert by_feature[6001].party_type == "Entity"

    def test_primary_name_joins_parts(self, by_feature):
        assert by_feature[5001].entity_name == "DOE John"

    def test_aliases_exclude_primary(self, by_feature):
        assert by_feature[5001].aliases == ["CRYPTOJOHN"]
        assert by_feature[6001].aliases == []

    def test_comments_party_and_feature_version(self, by_feature):
        assert by_feature[5001].comments == [
            "Remark about individual 100.",
            "No associated forks.",
        ]
        # Feature-version comments stay with their own address
        assert by_feature[5002].comments == ["Remark about individual 100."]
        assert by_feature[6001].comments == []

    def test_programs_only_from_program_measures(self, by_feature):
        assert by_feature[5001].programs == ["CYBER2"]
        assert by_feature[6001].programs == ["SDGT"]

    def test_designation_date_earliest_entry_event(self, by_feature):
        assert by_feature[5001].entity_designation_date == "2020-05-01"
        assert by_feature[6001].entity_designation_date == "2019-01-15"
        assert by_feature[6001].date_listed == "2019-01-15"

    def test_related_entities_outgoing_and_incoming(self, by_feature):
        rel = by_feature[5001].related_entities
        assert rel == [
            {
                "entity_id": "200",
                "entity_name": "ACME MIXER LLC",
                "relation_type": "Associate Of",
                "direction": "incoming",
                "former": True,
            },
            {
                "entity_id": "300",
                "entity_name": "SHELL HOLDINGS LTD",
                "relation_type": "Owned or Controlled By",
                "direction": "outgoing",
                "former": False,
            },
        ]

    def test_related_entities_reverse_side(self, by_feature):
        rel = by_feature[6001].related_entities
        assert rel == [{
            "entity_id": "100",
            "entity_name": "DOE John",
            "relation_type": "Associate Of",
            "direction": "outgoing",
            "former": True,
        }]

    def test_no_relationships(self, by_feature):
        assert by_feature[7001].related_entities == []

    def test_related_entities_not_shared_between_records(self, by_feature):
        by_feature[5001].related_entities[0]["entity_name"] = "MUTATED"
        assert by_feature[5002].related_entities[0]["entity_name"] == "ACME MIXER LLC"
        by_feature[5001].related_entities[0]["entity_name"] = "ACME MIXER LLC"


class TestMissingMetadata:
    def test_minimal_document(self, tmp_path):
        xml = tmp_path / "min.xml"
        xml.write_text(
            "<Sanctions><ReferenceValueSets><FeatureTypeValues>"
            '<FeatureType ID="1">Digital Currency Address - XBT</FeatureType>'
            "</FeatureTypeValues></ReferenceValueSets><DistinctParties>"
            '<DistinctParty FixedRef="9"><Profile ID="9"><Feature ID="2" FeatureTypeID="1">'
            "<FeatureVersion><VersionDetail> 1BoatSLRHtKNngkdXEeobR76b53LETtpyT </VersionDetail>"
            "</FeatureVersion></Feature></Profile></DistinctParty></DistinctParties></Sanctions>"
        )
        result = parse_sdn_xml_detailed(str(xml))
        assert result.ofac_date_of_issue is None
        assert result.digital_currency_feature_type_count == 1
        [addr] = result.addresses
        assert addr.address == "1BoatSLRHtKNngkdXEeobR76b53LETtpyT"
        assert addr.entity_id == "9"
        assert addr.entity_name == "UNKNOWN"
        assert addr.party_type is None
        assert addr.programs == []
        assert addr.entity_designation_date is None
        assert addr.date_listed == ""

    def test_rejects_entity_expansion(self, tmp_path):
        """defusedxml must refuse entity declarations (billion laughs / XXE)."""
        from defusedxml import EntitiesForbidden
        xml = tmp_path / "evil.xml"
        xml.write_text(
            '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]>'
            "<Sanctions>&a;</Sanctions>"
        )
        with pytest.raises(EntitiesForbidden):
            parse_sdn_xml(str(xml))
