# OFAC Naughty List

The U.S. Treasury's Office of Foreign Assets Control (OFAC) publishes sanctioned digital currency addresses as part of its [Specially Designated Nationals (SDN) list](https://ofac.treasury.gov/specially-designated-nationals-and-blocked-persons-list-sdn-human-readable-lists). This data is freely available — but it's buried inside a ~129 MB XML file alongside thousands of non-crypto sanctions entries, with no separation by blockchain network.

Commercial services like Chainalysis charge significant fees to provide this same public data in a usable format. **This tool does it for free.** It downloads the official OFAC SDN Advanced XML, parses out every "Digital Currency Address" feature along with entity metadata (name, sanctions programs, listing date), infers the blockchain network from address format and ticker context, and publishes structured, per-chain JSON files plus ready-to-use exports. It checks every 6 hours, commits only when the data changes, and serves everything — browser lookup UI, REST & k-anonymity API, feeds, bulk exports, and a read-only MCP server — at **[ofac.naughtylist.net](https://ofac.naughtylist.net)**.

Inspired by [0xB10C/ofac-sanctioned-digital-currency-addresses](https://github.com/0xB10C/ofac-sanctioned-digital-currency-addresses), which organizes addresses by ticker symbol (ETH.txt, XBT.txt, USDT.txt). This project takes a different approach: organizing by **chain** (ethereum.json, bitcoin.json, tron.json) — which is what compliance engines and on-chain screening tools actually need. A USDT address on Tron and a USDT address on Ethereum require different screening logic, and this tool handles that distinction automatically.

## What it does

- **Downloads** the [SDN Advanced XML](https://sanctionslistservice.ofac.treas.gov/api/publicationpreview/exports/sdn_advanced.xml) (~129 MB) from OFAC every 6 hours
- **Extracts** all digital currency addresses by scanning the XML's `FeatureType` reference table for "Digital Currency Address" entries, then matching each `Feature` on sanctioned entity profiles to its ticker and address value
- **Resolves multi-chain tokens** like USDT and USDC (which exist on Ethereum, Tron, BSC, etc.) by inferring the correct chain from address format — a `0x` prefix means EVM, a `T` prefix means Tron, etc.
- **Publishes** per-chain JSON files with full entity metadata, a changelog and feeds of additions and delistings, and bulk exports (text, CSV, NDJSON, SQLite, Bloom filters, an EVM Merkle tree, STIX 2.1)
- **Serves** it all from Cloudflare Workers Static Assets, with a small edge API for single, batch, and privacy-preserving lookups and a read-only MCP server

## Quick start

Fetch the latest sanctioned addresses for any chain:

```bash
# Ethereum addresses
curl https://raw.githubusercontent.com/cylon56/ofac-naughtylist/main/data/chains/ethereum.json

# Bitcoin addresses
curl https://raw.githubusercontent.com/cylon56/ofac-naughtylist/main/data/chains/bitcoin.json

# All addresses across all chains
curl https://raw.githubusercontent.com/cylon56/ofac-naughtylist/main/data/all_addresses.json

# Every EVM-compatible address (sanctioned on all EVM networks)
curl https://raw.githubusercontent.com/cylon56/ofac-naughtylist/main/data/chains/evm.json
```

Or query the live edge API at **[ofac.naughtylist.net](https://ofac.naughtylist.net)** (see [Cloudflare deployment](#cloudflare-deployment)):

```bash
# Single address check
curl https://ofac.naughtylist.net/v1/check/0x7F367cC41522cE07553e823bf3be79A889DEbe1B

# Static per-chain or consolidated EVM JSON from the edge
curl https://ofac.naughtylist.net/chains/evm.json
```

## Current sanctions snapshot

> Last updated: **2026-11-20** | OFAC list dated **2026-12-10** | **1065 addresses** across **114 sanctioned entities**

| Chain | Addresses | Latest Designation | File |
| ----- | --------: | ------------------ | ---- |
| Bitcoin | 535 | 2026-08-24 | `data/chains/bitcoin.json` |
| Tron | 352 | 2026-11-19 | `data/chains/tron.json` |
| Ethereum | 127 | 2026-10-28 | `data/chains/ethereum.json` |
| Litecoin | 13 | 2026-07-13 | `data/chains/litecoin.json` |
| Monero | 11 | 2025-03-04 | `data/chains/monero.json` |
| Bitcoin Cash | 7 | 2022-11-09 | `data/chains/bitcoin_cash.json` |
| Dash | 5 | 2026-07-13 | `data/chains/dash.json` |
| Solana | 4 | 2026-08-07 | `data/chains/solana.json` |
| Zcash | 4 | 2026-07-13 | `data/chains/zcash.json` |
| Dogecoin | 2 | 2026-07-13 | `data/chains/dogecoin.json` |
| Bitcoin Gold | 1 | 2020-09-16 | `data/chains/bitcoin_gold.json` |
| Bitcoin SV | 1 | 2020-09-10 | `data/chains/bitcoin_sv.json` |
| BNB Beacon Chain | 1 | 2026-08-07 | `data/chains/bnb_beacon.json` |
| Ripple | 1 | 2021-11-08 | `data/chains/ripple.json` |
| Verge | 1 | 2021-04-15 | `data/chains/verge.json` |

Additional supported chains (no explicit sanctions): Arbitrum, BSC, Ethereum Classic. Note that EVM addresses sanctioned on Ethereum are valid on all EVM-compatible chains — an address flagged on Ethereum should be treated as sanctioned on Arbitrum, BSC, etc. as well. Check the `evm_compatible` field (or use `data/chains/evm.json`) to identify these addresses.

Addresses that can't be mapped to a known chain are placed in `data/chains/unknown.json`.

## Output schema

Schema version `2.0.0`. Each per-chain file (`data/chains/<chain>.json`) contains:

```json
{
  "chain": "ethereum",
  "source_list": "SDN",
  "source_xml_url": "https://sanctionslistservice.ofac.treas.gov/api/publicationpreview/exports/sdn_advanced.xml",
  "address_count": 127,
  "addresses": [
    {
      "address": "0x7F367cC41522cE07553e823bf3be79A889DEbe1B",
      "address_normalized": "0x7f367cc41522ce07553e823bf3be79a889debe1b",
      "address_checksum": "0x7F367cC41522cE07553e823bf3be79A889DEbe1B",
      "chain": "ethereum",
      "chains": ["ethereum"],
      "ofac_tickers": ["ETH"],
      "evm_compatible": true,
      "entity_id": "29584",
      "entity_name": "Potekhin Danil",
      "programs": ["CYBER2"],
      "date_listed": "2020-09-16",
      "entity_designation_date": "2020-09-16",
      "first_seen": "2026-12-10",
      "source_feature_ids": [36447],
      "entities": [
        {
          "entity_id": "29584",
          "entity_name": "Potekhin Danil",
          "party_type": "Individual",
          "programs": ["CYBER2"],
          "entity_designation_date": "2020-09-16"
        }
      ]
    }
  ]
}
```

- `entity_id` is the OFAC profile ID as a string. An address listed under several parties has every party in `entities`; the top-level entity fields describe the earliest-designated one. Address records carry only an entity summary; each party's `aliases`, `comments`, and `related_entities` live in `entities.json` (the API joins them into `/v1/check` results).
- `address_normalized` is the lookup key: EVM and bech32 addresses are lowercased, everything else keeps its case.
- `first_seen` is the OFAC issue date of the first published list that contained the address (the v2 migration seeded existing addresses with that run's issue date).

`data/metadata.json` holds the provenance and aggregate statistics:
- `ofac_date_of_issue`: the `DateOfIssue` of the source XML
- `source_xml_sha256`: SHA-256 of the downloaded XML
- `dataset_sha256`: SHA-256 over the canonical JSON of every address record with its full entity details; it changes only when the data does, and it is the API's `ETag`
- `last_updated`: when `dataset_sha256` last changed
- `last_checked`: when a run last rewrote the files (unchanged runs write nothing)
- counts, per-chain totals, `ofac_tickers_found`, and `unmapped_tickers`

### Other published files

`chains/`, `all_addresses.json`, `entities.json`, `metadata.json`, `changelog/`, and `delisted.json` are committed to this repository. Everything else is a build artifact: it is regenerated on every run, served from the Cloudflare deployment, and not committed.

| Path | Contents |
| ---- | -------- |
| `all_addresses.json` | Every address record, sorted by chain then address |
| `chains/evm.json` | Deduplicated union of all `evm_compatible` addresses across chains |
| `by-address.json` | Records keyed by `address_normalized` for O(1) lookup |
| `entities.json` | `{ total_entities, entities: [...] }` with each party's aliases, comments, related entities, programs, chains, and addresses |
| `programs.json` | `{ total_programs, programs: { "<PROGRAM>": { address_count, entity_count, addresses } } }` |
| `changelog/YYYY-MM-DD.json`, `changelog/latest.json`, `changelog/index.json` | Additions and delistings per day, the latest change, and an index |
| `delisted.json` | Addresses removed from the list, with `first_seen` and `removed_at` |
| `feed.xml`, `feed.json` | Atom 1.0 and JSON Feed 1.1 built from the changelog |
| `exports/all.txt`, `exports/evm.txt`, `exports/<chain>.txt` | One normalized address per line, sorted |
| `exports/all.csv`, `exports/all.ndjson` | Tabular and line-delimited JSON versions of every record |
| `exports/naughtylist.sqlite` | SQLite database: `metadata`, `entities`, `addresses`, `address_entities`, `aliases`, `programs`, `changelog` |
| `exports/filters/{all,evm}.bloom` (+ `.bloom.json`) | Bloom filters (target false-positive rate 0.0001; SHA-256 double hashing, parameters in the `.json`) |
| `exports/merkle/evm.json`, `exports/merkle/evm_root.txt` | OpenZeppelin `StandardMerkleTree` (`standard-v1`, leaf encoding `["address"]`) over EVM addresses, with a proof per address, for on-chain `MerkleProof.verify` |
| `exports/stix2.json` | STIX 2.1 bundle: an `identity` per sanctioned party, an `indicator` per address, and `related-to` relationships |
| `manifest.json`, `SHA256SUMS` | SHA-256 and size of every published file, with the dataset provenance hashes |

## How it works

1. **Scheduled run** every 6 hours at :17 (`17 */6 * * *`) in GitHub Actions
2. **Download** the SDN Advanced XML (~129 MB) from OFAC and hash it
3. **Parse** the XML in one streaming pass to extract every "Digital Currency Address" feature with entity metadata
4. **Categorize** each address by chain using ticker mapping + address format inference
5. **Circuit breaker**: stop without writing anything if the file has no digital currency feature types, yields zero addresses, or the address count drops by more than 5% from the last published total (override a real mass delisting with `--force`)
6. **Generate** the JSON dataset, changelog, feeds, exports, and manifest. If `dataset_sha256` and `ofac_date_of_issue` match what is already published, the committed files are left byte-identical (only the gitignored build artifacts are regenerated), so unchanged runs make no commit
7. **Refresh** the snapshot table in this README
8. **Commit** changes to `data/` and `README.md`, then deploy to Cloudflare Workers
9. **Open or update an issue** labelled `unmapped-ticker` if OFAC used a ticker missing from `config/chain_mapping.yaml`

## Cloudflare deployment

Live at **[https://ofac.naughtylist.net](https://ofac.naughtylist.net)** (lookup UI at `/`, agent guide at [`/llms.txt`](https://ofac.naughtylist.net/llms.txt), OpenAPI spec at [`/openapi.json`](https://ofac.naughtylist.net/openapi.json), Atom feed at [`/feed.xml`](https://ofac.naughtylist.net/feed.xml), and MCP server at `https://ofac.naughtylist.net/mcp`).

`wrangler.jsonc` serves `data/` with [Workers Static Assets](https://developers.cloudflare.com/workers/static-assets/). The pipeline copies the site templates from `static/` (`index.html`, `llms.txt`, `openapi.json`, `_headers`) into `data/`, so the deployed origin has a browser lookup page and machine-readable docs next to the data. Only the API routes below run the Worker (`worker/index.js`, no dependencies); every other path is a static file with CORS enabled.

| Route | Description |
| ----- | ----------- |
| `GET /v1/check/{address}` | Screen one address. Returns `sanctioned`, the matching record, `evm_cross_chain_warning`, and a `provenance` block |
| `POST /v1/check/batch` | Screen up to 1,000 addresses: `{"addresses": ["0x...", "bc1..."]}` |
| `GET /v1/hash-prefix/{prefix}` | k-anonymity lookup: send the first 5 hex characters of `sha256(address_normalized)` and match the returned full hashes locally, so the address never leaves your machine |
| `GET /v1/shields.json` | Shields.io badge endpoint |
| `GET\|POST /mcp` | Read-only MCP server (Streamable HTTP, JSON-RPC 2.0) with `check_address`, `search_entities`, `get_entity_wallets`, and `get_recent_changes` |

API responses carry `ETag: "<dataset_sha256>"` and `Cache-Control: public, max-age=300, stale-while-revalidate=86400`. The full contract is in `static/openapi.json`.

To deploy, set the `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID` repository secrets; the update workflow then runs `wrangler deploy` after each data change. Locally: `npx wrangler deploy`.

## Running locally

Requires Python 3.11+.

```bash
git clone https://github.com/cylon56/ofac-naughtylist.git
cd ofac-naughtylist
pip install -r requirements.txt

# Run full pipeline (downloads the ~129 MB XML from OFAC, writes to data/)
python -m src.main

# Run with a local XML file (skip download)
python -m src.main --xml ./sdn_advanced.xml

# Write output to a custom directory
python -m src.main --output-dir ./my-output

# Publish even though the address count dropped by more than 5%
python -m src.main --force

# Verbose logging (shows discovered tickers, parse progress)
python -m src.main -v

# See all options
python -m src.main --help
```

Feed and link URLs default to the raw GitHub `data/` path; set `NAUGHTYLIST_BASE_URL` to your deployed origin to change them.

## Development

```bash
pip install -r requirements-dev.txt
pytest tests/ -v
node --test worker/test_worker.mjs
```

The Python tests use small hand-crafted XML fixtures (`tests/fixtures/`) covering multi-ticker deduplication, multi-chain token inference, unknown ticker fallback, multi-entity addresses, every supported address format, changelog and delisting history, and every export. No network access is required. The Worker tests run against in-memory fixtures with Node 22's built-in test runner.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). The main contribution surface is `config/chain_mapping.yaml` for adding new chains and tickers.

## Disclaimer

See [DISCLAIMER.md](DISCLAIMER.md). This tool is NOT a substitute for a comprehensive sanctions compliance program.

## License

[MIT](LICENSE)
