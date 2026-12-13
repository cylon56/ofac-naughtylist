"""Tests for src/categorize.py — address-to-chain mapping."""

import os

import pytest

from src.categorize import (
    CategorizedAddress,
    CategorizeResult,
    EntityInfo,
    categorize_addresses,
    categorize_addresses_detailed,
    get_unmapped_tickers,
    keccak256,
    load_chain_mapping,
    normalize_address,
    to_checksum_address,
)
from src.parse import RawAddress, parse_sdn_xml

FIXTURE_PATH = os.path.join(os.path.dirname(__file__), "fixtures", "sample_sdn_advanced.xml")
CONFIG_PATH = os.path.join(os.path.dirname(__file__), "..", "config", "chain_mapping.yaml")
RICH_FIXTURE_PATH = os.path.join(os.path.dirname(__file__), "fixtures", "rich_sdn_advanced.xml")


def raw(address, ticker, entity_id="1", feature_id=1, **kwargs):
    """Build a RawAddress with sensible defaults for unit tests."""
    defaults = dict(
        entity_name=f"ENTITY {entity_id}",
        programs=["CYBER2"],
        entity_designation_date="2022-01-01",
    )
    defaults.update(kwargs)
    return RawAddress(
        address=address,
        ofac_ticker=ticker,
        entity_id=entity_id,
        feature_id=feature_id,
        **defaults,
    )


@pytest.fixture
def chain_mapping():
    return load_chain_mapping(CONFIG_PATH)


@pytest.fixture
def raw_addresses():
    return parse_sdn_xml(FIXTURE_PATH)


@pytest.fixture
def categorized(raw_addresses, chain_mapping):
    return categorize_addresses(raw_addresses, chain_mapping)


class TestLoadChainMapping:
    def test_loads_config(self, chain_mapping):
        assert "direct_mappings" in chain_mapping
        assert "multi_chain_tickers" in chain_mapping
        assert "address_patterns" in chain_mapping

    def test_direct_mappings(self, chain_mapping):
        dm = chain_mapping["direct_mappings"]
        assert dm["ETH"] == "ethereum"
        assert dm["XBT"] == "bitcoin"
        assert dm["TRX"] == "tron"


class TestCategorizeAddresses:
    def test_returns_dict_of_chains(self, categorized):
        assert isinstance(categorized, dict)
        for chain, addrs in categorized.items():
            assert isinstance(chain, str)
            assert all(isinstance(a, CategorizedAddress) for a in addrs)

    def test_eth_direct_mapping(self, categorized):
        """ETH-tickered addresses should go to ethereum chain."""
        assert "ethereum" in categorized
        eth_addrs = categorized["ethereum"]
        assert any(a.address == "0x7F367cC41522cE07553e823bf3be79A889DEbe1B" for a in eth_addrs)

    def test_xbt_direct_mapping(self, categorized):
        """XBT-tickered addresses should go to bitcoin chain."""
        assert "bitcoin" in categorized
        btc_addrs = categorized["bitcoin"]
        assert any(a.address.startswith("bc1") for a in btc_addrs)
        assert any(a.address.startswith("1A1z") for a in btc_addrs)

    def test_multi_ticker_deduplication(self, categorized):
        """Address listed under both ETH and USDT should appear once with both tickers."""
        eth_addrs = categorized["ethereum"]
        dup_addr = [a for a in eth_addrs if a.address == "0xd882cFc20F52f2599D84b8e8D58C7FB62cfE344b"]
        assert len(dup_addr) == 1
        assert "ETH" in dup_addr[0].ofac_tickers
        assert "USDT" in dup_addr[0].ofac_tickers

    def test_tron_usdt_address(self, categorized):
        """USDT with T-prefix address should go to tron chain."""
        assert "tron" in categorized
        tron_addrs = categorized["tron"]
        assert any(a.address == "TN2YVFiBnEhM2DFoDqGGoenYbGe8uVJJEY" for a in tron_addrs)

    def test_unknown_bucket(self, categorized):
        """Unrecognized ticker with unrecognized address format goes to unknown."""
        assert "unknown" in categorized
        unknown_addrs = categorized["unknown"]
        assert any(a.address == "someunknownaddressformat12345" for a in unknown_addrs)

    def test_evm_compatible_flag(self, categorized):
        """0x addresses should have evm_compatible=True."""
        eth_addrs = categorized["ethereum"]
        for a in eth_addrs:
            if a.address.startswith("0x"):
                assert a.evm_compatible is True

    def test_non_evm_not_compatible(self, categorized):
        """Non-0x addresses should have evm_compatible=False."""
        btc_addrs = categorized["bitcoin"]
        for a in btc_addrs:
            assert a.evm_compatible is False

    def test_deterministic_sorting(self, categorized):
        """Addresses within each chain should be sorted alphabetically."""
        for chain, addrs in categorized.items():
            addresses = [a.address for a in addrs]
            assert addresses == sorted(addresses)

    def test_usdc_0x_to_ethereum(self, categorized):
        """USDC with 0x address should go to ethereum with evm_compatible=True."""
        eth_addrs = categorized["ethereum"]
        usdc = [a for a in eth_addrs if "USDC" in a.ofac_tickers]
        assert len(usdc) == 1
        assert usdc[0].evm_compatible is True

    def test_monero_address(self, categorized):
        assert "monero" in categorized
        assert len(categorized["monero"]) == 1

    def test_litecoin_address(self, categorized):
        assert "litecoin" in categorized
        assert len(categorized["litecoin"]) == 1

    def test_dash_address(self, categorized):
        assert "dash" in categorized
        assert len(categorized["dash"]) == 1

    def test_zcash_address(self, categorized):
        assert "zcash" in categorized
        assert len(categorized["zcash"]) == 1

    def test_ripple_address(self, categorized):
        assert "ripple" in categorized
        assert len(categorized["ripple"]) == 1

    def test_solana_address(self, categorized):
        assert "solana" in categorized
        assert len(categorized["solana"]) == 1
        assert categorized["solana"][0].address == "42RLPACwZPx3vYYmxSueqsogfynBDqXK298EDsNoyoHi"

    def test_source_feature_ids_merged(self, categorized):
        """Deduplicated address should have all feature IDs merged."""
        eth_addrs = categorized["ethereum"]
        dup = [a for a in eth_addrs if a.address == "0xd882cFc20F52f2599D84b8e8D58C7FB62cfE344b"]
        assert len(dup) == 1
        # Should have feature IDs from both ETH and USDT listings
        assert len(dup[0].source_feature_ids) >= 2


class TestDirectMappingsConfig:
    def test_doge_and_bnb_mapped(self, chain_mapping):
        dm = chain_mapping["direct_mappings"]
        assert dm["DOGE"] == "dogecoin"
        assert dm["BNB"] == "bnb_beacon"


class TestStrictTickerRule:
    def test_doge_not_solana(self, chain_mapping):
        """Regression: DOGE base58 addresses used to fall through to the solana regex."""
        result = categorize_addresses(
            [raw("DHzAVdEoL3PjGeLWNdEJwwMA1CeQ9J9Cpo", "DOGE")], chain_mapping
        )
        assert "solana" not in result
        assert [a.address for a in result["dogecoin"]] == ["DHzAVdEoL3PjGeLWNdEJwwMA1CeQ9J9Cpo"]

    def test_bnb_to_bnb_beacon(self, chain_mapping):
        result = categorize_addresses(
            [raw("bnb136ns6lfw4zs5hg4n85vdthaad7hq5m4gtkgf23", "BNB")], chain_mapping
        )
        assert list(result) == ["bnb_beacon"]
        assert result["bnb_beacon"][0].evm_compatible is False
        assert result["bnb_beacon"][0].address_checksum is None

    def test_unknown_ticker_never_regex_guessed(self, chain_mapping):
        """A Solana-shaped address under an unmapped ticker must go to unknown."""
        detailed = categorize_addresses_detailed(
            [raw("6wjqWWra8ombzaw6VHrG5xpQ972jCYF6bbHiFCbWmr4U", "NEWCOIN")], chain_mapping
        )
        assert list(detailed.chains) == ["unknown"]
        assert detailed.unmapped_tickers == ["NEWCOIN"]
        assert detailed.chains["unknown"][0].chains == ["unknown"]

    def test_unknown_ticker_with_evm_address_not_guessed(self, chain_mapping):
        detailed = categorize_addresses_detailed(
            [raw("0x1234567890abcdef1234567890abcdef12345678", "NEWCOIN")], chain_mapping
        )
        assert list(detailed.chains) == ["unknown"]
        assert detailed.chains["unknown"][0].evm_compatible is False

    def test_unknown_plus_multichain_ticker_goes_unknown(self, chain_mapping):
        """Regex inference requires ALL tickers to be multi-chain."""
        detailed = categorize_addresses_detailed(
            [
                raw("TN2YVFiBnEhM2DFoDqGGoenYbGe8uVJJEY", "USDT", feature_id=1),
                raw("TN2YVFiBnEhM2DFoDqGGoenYbGe8uVJJEY", "NEWCOIN", feature_id=2),
            ],
            chain_mapping,
        )
        assert list(detailed.chains) == ["unknown"]
        assert detailed.unmapped_tickers == ["NEWCOIN"]

    def test_unknown_plus_direct_ticker_uses_direct(self, chain_mapping):
        detailed = categorize_addresses_detailed(
            [
                raw("TN2YVFiBnEhM2DFoDqGGoenYbGe8uVJJEY", "TRX", feature_id=1),
                raw("TN2YVFiBnEhM2DFoDqGGoenYbGe8uVJJEY", "NEWCOIN", feature_id=2),
            ],
            chain_mapping,
        )
        assert list(detailed.chains) == ["tron"]
        # still reported so the mapping can be added
        assert detailed.unmapped_tickers == ["NEWCOIN"]

    def test_multichain_only_uses_regex(self, chain_mapping):
        result = categorize_addresses(
            [raw("TN2YVFiBnEhM2DFoDqGGoenYbGe8uVJJEY", "USDT")], chain_mapping
        )
        assert list(result) == ["tron"]

    def test_multichain_unmatched_pattern_goes_unknown(self, chain_mapping):
        detailed = categorize_addresses_detailed(
            [raw("not-an-address", "USDT")], chain_mapping
        )
        assert list(detailed.chains) == ["unknown"]
        assert detailed.unmapped_tickers == []

    def test_fixture_unmapped(self, raw_addresses, chain_mapping):
        detailed = categorize_addresses_detailed(raw_addresses, chain_mapping)
        assert isinstance(detailed, CategorizeResult)
        assert detailed.unmapped_tickers == ["NEWTICKER"]
        assert detailed.chains == categorize_addresses(raw_addresses, chain_mapping)


class TestGetUnmappedTickers:
    def test_from_raw_addresses(self, raw_addresses, chain_mapping):
        assert get_unmapped_tickers(raw_addresses, chain_mapping) == ["NEWTICKER"]

    def test_from_ticker_strings(self, chain_mapping):
        assert get_unmapped_tickers(["ETH", "USDT", "ZZZ", "AAA", "ZZZ"], chain_mapping) == [
            "AAA",
            "ZZZ",
        ]

    def test_none_unmapped(self, chain_mapping):
        assert get_unmapped_tickers(["ETH", "DOGE", "BNB", "USDC"], chain_mapping) == []


class TestNormalizeAddress:
    def test_evm_lowercased(self):
        assert (
            normalize_address("0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed")
            == "0x5aaeb6053f3e94c9b9a09f33669435e7ef1beaed"
        )

    def test_bech32_lowercased(self):
        assert (
            normalize_address("BC1QXY2KGDYGJRSQTZQ2N0YRF2493P83KKFJHX0WLH")
            == "bc1qxy2kgdygjrsqtzq2n0yrf2493p83kkfjhx0wlh"
        )

    def test_base58_unchanged(self):
        for addr in (
            "1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa",
            "TN2YVFiBnEhM2DFoDqGGoenYbGe8uVJJEY",
            "42RLPACwZPx3vYYmxSueqsogfynBDqXK298EDsNoyoHi",
        ):
            assert normalize_address(addr) == addr

    def test_strips_whitespace(self):
        assert normalize_address("  rHb9CJAWyB4rj91VRWn96DkukG4bwdtyTh ") == (
            "rHb9CJAWyB4rj91VRWn96DkukG4bwdtyTh"
        )

    def test_not_quite_evm_unchanged(self):
        assert normalize_address("0xABC") == "0xABC"


class TestKeccakChecksum:
    def test_keccak_empty(self):
        # Ethereum Keccak-256, NOT NIST SHA3-256 (a7ffc6f8...)
        assert keccak256(b"").hex() == (
            "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470"
        )

    def test_keccak_multi_block(self):
        assert keccak256(b"a" * 200).hex() == (
            "96ea54061def936c4be90b518992fdc6f12f535068a256229aca54267b4d084d"
        )

    @pytest.mark.parametrize("addr", [
        # Test vectors from EIP-55
        "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed",
        "0xfB6916095ca1df60bB79Ce92cE3Ea74c37c5d359",
        "0xdbF03B407c01E7cD3CBea99509d93f8DDDC8C6FB",
        "0xD1220A0cf47c7B9Be7A2E6BA89F429762e7b9aDb",
    ])
    def test_eip55_vectors(self, addr):
        assert to_checksum_address(addr.lower()) == addr
        assert to_checksum_address(addr.upper().replace("0X", "0x")) == addr

    def test_non_evm_none(self):
        assert to_checksum_address("TN2YVFiBnEhM2DFoDqGGoenYbGe8uVJJEY") is None


class TestEvmDedup:
    CHECKSUMMED = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"

    def test_case_variants_merge_prefer_checksum(self, chain_mapping):
        result = categorize_addresses(
            [
                raw(self.CHECKSUMMED.lower(), "ETH", entity_id="1", feature_id=1),
                raw(self.CHECKSUMMED, "USDT", entity_id="1", feature_id=2),
            ],
            chain_mapping,
        )
        [addr] = result["ethereum"]
        assert addr.address == self.CHECKSUMMED
        assert addr.address_normalized == self.CHECKSUMMED.lower()
        assert addr.address_checksum == self.CHECKSUMMED
        assert addr.ofac_tickers == ["ETH", "USDT"]
        assert addr.source_feature_ids == [1, 2]
        assert addr.evm_compatible is True

    def test_lowercase_only_kept_raw_with_checksum(self, chain_mapping):
        result = categorize_addresses(
            [raw(self.CHECKSUMMED.lower(), "ETH")], chain_mapping
        )
        [addr] = result["ethereum"]
        assert addr.address == self.CHECKSUMMED.lower()
        assert addr.address_checksum == self.CHECKSUMMED

    def test_base58_case_variants_not_merged(self, chain_mapping):
        result = categorize_addresses(
            [
                raw("1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa", "XBT", feature_id=1),
                raw("1a1zp1ep5qgefi2dmptftl5slmv7divfna", "XBT", feature_id=2),
            ],
            chain_mapping,
        )
        assert len(result["bitcoin"]) == 2


class TestMultiEntity:
    def test_co_owners_preserved(self, chain_mapping):
        addr_str = "0xd882cFc20F52f2599D84b8e8D58C7FB62cfE344b"
        result = categorize_addresses(
            [
                raw(addr_str, "ETH", entity_id="20", feature_id=1,
                    programs=["SDGT"], entity_designation_date="2023-05-05",
                    entity_name="LATER CO", party_type="Entity"),
                raw(addr_str, "ETH", entity_id="10", feature_id=2,
                    programs=["CYBER2", "DPRK3"], entity_designation_date="2021-01-01",
                    entity_name="EARLIER CO", party_type="Entity", aliases=["EC"]),
            ],
            chain_mapping,
        )
        [addr] = result["ethereum"]
        assert [e.entity_id for e in addr.entities] == ["10", "20"]
        assert all(isinstance(e, EntityInfo) for e in addr.entities)
        # Primary entity = earliest designation
        assert addr.entity_id == "10"
        assert addr.entity_name == "EARLIER CO"
        assert addr.date_listed == "2021-01-01"
        assert addr.entity_designation_date == "2021-01-01"
        assert addr.programs == ["CYBER2", "DPRK3", "SDGT"]
        assert addr.entities[0].aliases == ["EC"]
        assert addr.entities[1].programs == ["SDGT"]

    def test_same_entity_multiple_features_merged(self, chain_mapping):
        addr_str = "0xd882cFc20F52f2599D84b8e8D58C7FB62cfE344b"
        result = categorize_addresses(
            [
                raw(addr_str, "ETH", entity_id="10", feature_id=1, comments=["a"]),
                raw(addr_str, "USDT", entity_id="10", feature_id=2, comments=["b"]),
            ],
            chain_mapping,
        )
        [addr] = result["ethereum"]
        assert len(addr.entities) == 1
        assert addr.entities[0].comments == ["a", "b"]

    def test_fixture_shared_address_has_two_entities(self, categorized):
        [dup] = [a for a in categorized["ethereum"]
                 if a.address == "0xd882cFc20F52f2599D84b8e8D58C7FB62cfE344b"]
        assert {e.entity_id for e in dup.entities} == {"39498", "42001"}
        assert dup.programs == ["CYBER2", "DPRK3"]
        # GARANTEX (2022-04-05) was designated before LAZARUS (2022-04-14)
        assert dup.entity_id == "42001"
        assert dup.date_listed == "2022-04-05"


class TestChainsField:
    def test_conflicting_direct_chains(self, chain_mapping):
        addr_str = "0x4f47bc496083c727c5fbe3ce9cdf2b0f6496270c"
        result = categorize_addresses(
            [
                raw(addr_str, "ETH", feature_id=1),
                raw(addr_str, "ARB", feature_id=2),
                raw(addr_str, "BSC", feature_id=3),
            ],
            chain_mapping,
        )
        [addr] = result["ethereum"]  # first-seen direct mapping wins
        assert addr.chains == ["arbitrum", "bsc", "ethereum"]

    def test_single_chain(self, categorized):
        for chain, addrs in categorized.items():
            for a in addrs:
                assert chain in a.chains


class TestRichFixtureEndToEnd:
    @pytest.fixture(scope="class")
    def detailed(self):
        mapping = load_chain_mapping(CONFIG_PATH)
        return categorize_addresses_detailed(parse_sdn_xml(RICH_FIXTURE_PATH), mapping)

    def test_buckets(self, detailed):
        assert sorted(detailed.chains) == ["bnb_beacon", "dogecoin", "ethereum", "unknown"]
        assert detailed.unmapped_tickers == ["NEWCOIN"]

    def test_eth_co_owned_case_variants(self, detailed):
        [addr] = detailed.chains["ethereum"]
        assert addr.address == "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"
        assert [e.entity_id for e in addr.entities] == ["200", "100"]
        assert addr.entity_name == "ACME MIXER LLC"
        assert addr.date_listed == "2019-01-15"
        assert addr.programs == ["CYBER2", "SDGT"]
        individual = addr.entities[1]
        assert individual.party_type == "Individual"
        assert individual.aliases == ["CRYPTOJOHN"]
        assert individual.comments == ["Remark about individual 100."]
        assert {r["entity_id"] for r in individual.related_entities} == {"200", "300"}
