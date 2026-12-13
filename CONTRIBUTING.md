# Contributing

## How to add a new chain

1. Edit `config/chain_mapping.yaml`:
   - If the new chain has a unique OFAC ticker, add it to `direct_mappings`.
   - If the chain uses a distinct address format, add a regex pattern to `address_patterns`.
2. Add a test case to `tests/test_categorize.py` with a sample address.
3. Open a PR.

## Handling an `unmapped-ticker` issue

When OFAC lists an address under a ticker that is in neither `direct_mappings` nor `multi_chain_tickers`, the update workflow publishes that address in `data/chains/unknown.json`, records the ticker in `unmapped_tickers` in `data/metadata.json`, and opens (or updates) one issue labelled `unmapped-ticker`. To resolve it:

1. Find the chain the ticker belongs to (the issue names the ticker; `data/chains/unknown.json` has the addresses).
2. Add the ticker to `direct_mappings` in `config/chain_mapping.yaml`. If it is a token that exists on several chains, add it to `multi_chain_tickers` instead and make sure `address_patterns` can tell the chains apart.
3. Add a test case to `tests/test_categorize.py`, open a PR, and close the issue once the next scheduled run moves the addresses out of `unknown`.

## How to report a misclassified address

Open an issue with:
- The address
- Expected chain
- Actual chain (where the tool placed it)
- The OFAC ticker it was listed under

## Code style

- Standard Python (PEP 8)
- Type hints on all function signatures

## Testing

- All PRs must pass `pytest` and the Worker tests (`node --test worker/test_worker.mjs`)
- New features need test coverage
- Run tests locally: `pip install -r requirements-dev.txt && pytest tests/ -v`

## Commit messages

Conventional commits preferred but not enforced.
