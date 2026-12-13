"""Map parsed addresses to chains using ticker mapping and address format inference.

Rules:
1. Addresses are deduplicated by their normalized form (see ``normalize_address``).
2. If any ticker on an address has a ``direct_mappings`` entry, the address goes to
   that chain (the first one seen if they conflict; all are listed in ``chains``).
3. Address-format (regex) inference runs ONLY when every ticker on the address is
   listed in ``multi_chain_tickers``.
4. Otherwise (an unrecognized ticker and no direct mapping) the address goes to
   ``unknown`` and the ticker is reported as unmapped. Unknown tickers never fall
   through to regex guessing.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Iterable

import yaml

from src.parse import RawAddress

logger = logging.getLogger(__name__)

EVM_CHAINS = frozenset({"ethereum", "arbitrum", "bsc", "ethereum_classic"})

_EVM_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
# Bech32 / bech32m segwit addresses are case-insensitive (BIP-173); canonical is lowercase.
_BECH32_RE = re.compile(r"^(bc1|tb1|ltc1)[0-9a-z]+$", re.IGNORECASE)


# --------------------------------------------------------------------------- #
# Keccak-256 (Ethereum's pre-standard Keccak, NOT hashlib.sha3_256) for EIP-55.
# --------------------------------------------------------------------------- #

_KECCAK_RC = [
    0x0000000000000001, 0x0000000000008082, 0x800000000000808A, 0x8000000080008000,
    0x000000000000808B, 0x0000000080000001, 0x8000000080008081, 0x8000000000008009,
    0x000000000000008A, 0x0000000000000088, 0x0000000080008009, 0x000000008000000A,
    0x000000008000808B, 0x800000000000008B, 0x8000000000008089, 0x8000000000008003,
    0x8000000000008002, 0x8000000000000080, 0x000000000000800A, 0x800000008000000A,
    0x8000000080008081, 0x8000000000008080, 0x0000000080000001, 0x8000000080008008,
]
# Rotation offsets r[x][y] for lane (x, y).
_KECCAK_ROT = [
    [0, 36, 3, 41, 18],
    [1, 44, 10, 45, 2],
    [62, 6, 43, 15, 61],
    [28, 55, 25, 21, 56],
    [27, 20, 39, 8, 14],
]
_MASK64 = (1 << 64) - 1


def _rotl64(x: int, n: int) -> int:
    n %= 64
    return ((x << n) | (x >> (64 - n))) & _MASK64 if n else x


def _keccak_f1600(lanes: list[list[int]]) -> None:
    """In-place Keccak-f[1600] permutation on a 5x5 lane state indexed [x][y]."""
    for rc in _KECCAK_RC:
        # theta
        c = [lanes[x][0] ^ lanes[x][1] ^ lanes[x][2] ^ lanes[x][3] ^ lanes[x][4]
             for x in range(5)]
        d = [c[(x - 1) % 5] ^ _rotl64(c[(x + 1) % 5], 1) for x in range(5)]
        for x in range(5):
            for y in range(5):
                lanes[x][y] ^= d[x]
        # rho + pi
        b = [[0] * 5 for _ in range(5)]
        for x in range(5):
            for y in range(5):
                b[y][(2 * x + 3 * y) % 5] = _rotl64(lanes[x][y], _KECCAK_ROT[x][y])
        # chi
        for x in range(5):
            for y in range(5):
                lanes[x][y] = b[x][y] ^ ((~b[(x + 1) % 5][y]) & b[(x + 2) % 5][y])
        # iota
        lanes[0][0] ^= rc


def keccak256(data: bytes) -> bytes:
    """Ethereum Keccak-256 (rate 1088 bits, original 0x01 padding)."""
    rate = 136
    padded = bytearray(data)
    padded.append(0x01)
    while len(padded) % rate:
        padded.append(0x00)
    padded[-1] |= 0x80

    lanes = [[0] * 5 for _ in range(5)]
    for offset in range(0, len(padded), rate):
        block = padded[offset:offset + rate]
        for i in range(rate // 8):
            x, y = i % 5, i // 5
            lanes[x][y] ^= int.from_bytes(block[8 * i:8 * i + 8], "little")
        _keccak_f1600(lanes)

    out = b"".join(lanes[i % 5][i // 5].to_bytes(8, "little") for i in range(4))
    return out


def to_checksum_address(address: str) -> str | None:
    """Return the EIP-55 mixed-case checksum form of an EVM address, or None."""
    if not _EVM_RE.match(address):
        return None
    lower = address[2:].lower()
    digest = keccak256(lower.encode("ascii")).hex()
    return "0x" + "".join(
        ch.upper() if ch.isalpha() and int(digest[i], 16) >= 8 else ch
        for i, ch in enumerate(lower)
    )


def is_evm_address(address: str) -> bool:
    return bool(_EVM_RE.match(address))


def normalize_address(address: str) -> str:
    """
    Normalize an address for deduplication and matching.

    EVM (``0x`` + 40 hex) and bech32 (``bc1``/``ltc1``/``tb1``) addresses are
    case-insensitive and are lowercased. Everything else (base58, Monero, XRP,
    ...) is case-sensitive and returned unchanged (whitespace stripped).
    """
    address = address.strip()
    if _EVM_RE.match(address) or _BECH32_RE.match(address):
        return address.lower()
    return address


# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #


@dataclass
class EntityInfo:
    entity_id: str
    entity_name: str
    party_type: str | None = None
    programs: list[str] = field(default_factory=list)
    entity_designation_date: str | None = None
    aliases: list[str] = field(default_factory=list)
    comments: list[str] = field(default_factory=list)
    related_entities: list[dict] = field(default_factory=list)


@dataclass
class CategorizedAddress:
    address: str
    chain: str
    ofac_tickers: list[str]
    evm_compatible: bool
    # Primary-entity fields (kept for backward compatibility; see ``entities``).
    entity_id: str
    entity_name: str
    programs: list[str]  # merged + sorted across all entities
    date_listed: str  # earliest designation date across entities ("" if unknown)
    source_feature_ids: list[int]
    entity_designation_date: str | None = None
    address_normalized: str = ""
    address_checksum: str | None = None  # EIP-55 form for EVM addresses
    chains: list[str] = field(default_factory=list)
    entities: list[EntityInfo] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.address_normalized:
            self.address_normalized = normalize_address(self.address)


@dataclass
class CategorizeResult:
    chains: dict[str, list[CategorizedAddress]]
    unmapped_tickers: list[str]


def load_chain_mapping(config_path: str = "config/chain_mapping.yaml") -> dict:
    """Load the chain mapping configuration."""
    with open(config_path, "r") as f:
        return yaml.safe_load(f)


def get_unmapped_tickers(
    raw_addresses: Iterable[RawAddress | str],
    chain_mapping: dict,
) -> list[str]:
    """Return sorted tickers that are in neither direct_mappings nor multi_chain_tickers.

    Accepts parsed address records or bare ticker strings.
    """
    direct = chain_mapping.get("direct_mappings", {}) or {}
    multi = set(chain_mapping.get("multi_chain_tickers", []) or [])
    tickers = {r if isinstance(r, str) else r.ofac_ticker for r in raw_addresses}
    return sorted(t for t in tickers if t not in direct and t not in multi)


def _compile_patterns(chain_mapping: dict) -> list[tuple[re.Pattern, str]]:
    compiled = []
    for entry in chain_mapping.get("address_patterns", []) or []:
        try:
            compiled.append((re.compile(entry["pattern"]), entry["chain"]))
        except re.error as e:
            logger.error("Invalid regex pattern %r: %s", entry["pattern"], e)
            raise
    return compiled


def _merge_unique(target: list, items: Iterable) -> None:
    for item in items:
        if item not in target:
            target.append(item)


def _pick_display_address(variants: list[str]) -> str:
    """Choose the raw string to publish for a group of case variants."""
    if len(variants) == 1:
        return variants[0]
    for v in variants:  # a valid EIP-55 checksum form wins
        if is_evm_address(v) and to_checksum_address(v) == v:
            return v
    for v in variants:  # otherwise any mixed-case form
        if v != v.lower() and v != v.upper():
            return v
    return variants[0]


def categorize_addresses_detailed(
    raw_addresses: list[RawAddress],
    chain_mapping: dict,
) -> CategorizeResult:
    """
    Categorize raw addresses into chain buckets and report unmapped tickers.

    Args:
        raw_addresses: Output from ``src.parse.parse_sdn_xml``.
        chain_mapping: Loaded from config/chain_mapping.yaml.

    Returns:
        CategorizeResult with chain -> addresses (including an "unknown" bucket
        when needed) and the sorted list of unmapped tickers.
    """
    direct_mappings: dict[str, str] = chain_mapping.get("direct_mappings", {}) or {}
    multi_chain_tickers = set(chain_mapping.get("multi_chain_tickers", []) or [])
    address_patterns = _compile_patterns(chain_mapping)
    evm_ticker_overrides = chain_mapping.get("evm_ticker_overrides", {}) or {}

    # First pass: group by normalized address.
    grouped: dict[str, dict] = {}
    for ra in raw_addresses:
        key = normalize_address(ra.address)
        g = grouped.setdefault(key, {
            "variants": [],
            "tickers": [],
            "feature_ids": [],
            "entities": {},  # entity_id -> EntityInfo (insertion-ordered)
        })
        _merge_unique(g["variants"], [ra.address.strip()])
        _merge_unique(g["tickers"], [ra.ofac_ticker])
        _merge_unique(g["feature_ids"], [ra.feature_id])

        ent = g["entities"].get(ra.entity_id)
        if ent is None:
            g["entities"][ra.entity_id] = EntityInfo(
                entity_id=ra.entity_id,
                entity_name=ra.entity_name,
                party_type=ra.party_type,
                programs=list(ra.programs),
                entity_designation_date=ra.entity_designation_date,
                aliases=list(ra.aliases),
                comments=list(ra.comments),
                related_entities=[dict(r) for r in ra.related_entities],
            )
        else:
            _merge_unique(ent.programs, ra.programs)
            _merge_unique(ent.aliases, ra.aliases)
            _merge_unique(ent.comments, ra.comments)
            _merge_unique(ent.related_entities, ra.related_entities)

    # Second pass: decide the chain for each unique address.
    result: dict[str, list[CategorizedAddress]] = {}
    unmapped: set[str] = set()

    for norm, g in grouped.items():
        address = _pick_display_address(g["variants"])
        tickers: list[str] = g["tickers"]

        direct_chains: list[str] = []
        _merge_unique(direct_chains, (direct_mappings[t] for t in tickers if t in direct_mappings))
        address_unmapped = [
            t for t in tickers if t not in direct_mappings and t not in multi_chain_tickers
        ]
        unmapped.update(address_unmapped)

        chain: str | None = None
        if direct_chains:
            if len(direct_chains) > 1:
                logger.warning(
                    "Address %s has conflicting direct chain mappings %s; using %s.",
                    address, direct_chains, direct_chains[0],
                )
            chain = direct_chains[0]
        elif not address_unmapped:
            # Every ticker is multi-chain: infer from address format.
            for pattern, pattern_chain in address_patterns:
                if pattern.match(address):
                    chain = pattern_chain
                    break
            if chain == "ethereum":
                for t in tickers:
                    if t in evm_ticker_overrides:
                        chain = evm_ticker_overrides[t]
                        break
        if chain is None:
            chain = "unknown"
            if address_unmapped:
                logger.warning(
                    "Address %s has unmapped ticker(s) %s; sent to 'unknown'.",
                    address, address_unmapped,
                )
            else:
                logger.warning(
                    "Address %s (tickers %s) matched no address pattern; sent to 'unknown'.",
                    address, tickers,
                )

        evm = is_evm_address(address)
        entities = sorted(
            g["entities"].values(),
            key=lambda e: (e.entity_designation_date or "9999-99-99", e.entity_id),
        )
        primary = entities[0]
        dates = [e.entity_designation_date for e in entities if e.entity_designation_date]
        earliest = min(dates) if dates else None
        programs = sorted({p for e in entities for p in e.programs})

        cat = CategorizedAddress(
            address=address,
            chain=chain,
            ofac_tickers=sorted(tickers),
            evm_compatible=evm and chain in EVM_CHAINS,
            entity_id=primary.entity_id,
            entity_name=primary.entity_name,
            programs=programs,
            date_listed=earliest or "",
            source_feature_ids=sorted(g["feature_ids"]),
            entity_designation_date=earliest,
            address_normalized=norm,
            address_checksum=to_checksum_address(address) if evm else None,
            chains=sorted(set(direct_chains) | {chain}),
            entities=entities,
        )
        result.setdefault(chain, []).append(cat)

    unmapped_tickers = sorted(unmapped)
    if unmapped_tickers:
        logger.warning(
            "Unmapped tickers found: %s. Add them to config/chain_mapping.yaml.",
            unmapped_tickers,
        )

    for addrs in result.values():
        addrs.sort(key=lambda a: a.address)

    return CategorizeResult(chains=result, unmapped_tickers=unmapped_tickers)


def categorize_addresses(
    raw_addresses: list[RawAddress],
    chain_mapping: dict,
) -> dict[str, list[CategorizedAddress]]:
    """Categorize raw addresses into chain buckets (chain -> addresses).

    Thin wrapper around ``categorize_addresses_detailed`` for existing callers;
    use ``get_unmapped_tickers`` or the detailed variant to see unmapped tickers.
    """
    return categorize_addresses_detailed(raw_addresses, chain_mapping).chains
