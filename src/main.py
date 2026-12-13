"""CLI entrypoint for ofac-naughtylist pipeline."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys

from src.categorize import categorize_addresses_detailed, load_chain_mapping
from src.fetch import SOURCES, download_sdn_xml, sha256_file
from src.output import generate_output
from src.parse import parse_sdn_xml_detailed
from src.readme import update_readme

# Refuse to publish if the address count falls by more than this fraction.
MAX_DROP_FRACTION = 0.05

logger = logging.getLogger(__name__)


def check_circuit_breaker(
    feature_type_count: int,
    total_addresses: int,
    previous_total: int | None,
    force: bool = False,
) -> str | None:
    """Return a reason to abort before writing anything, or None if it is safe.

    Zero digital-currency feature types or zero addresses always abort (that is
    a broken or truncated source file, never a real list). A drop of more than
    5% against the previously published total aborts unless ``force`` is set.
    """
    if feature_type_count == 0:
        return "source XML has no 'Digital Currency Address' feature types"
    if total_addresses == 0:
        return "no digital currency addresses were extracted"
    if previous_total and previous_total > 0 and not force:
        if total_addresses < previous_total * (1 - MAX_DROP_FRACTION):
            return (
                f"address count dropped from {previous_total} to {total_addresses} "
                f"(>{MAX_DROP_FRACTION:.0%}); re-run with --force if this is a real delisting"
            )
    return None


def _previous_total(output_dir: str) -> int | None:
    try:
        with open(os.path.join(output_dir, "metadata.json")) as f:
            total = json.load(f).get("total_addresses")
        return total if isinstance(total, int) else None
    except (FileNotFoundError, json.JSONDecodeError, AttributeError):
        return None


def main() -> int:
    """CLI entrypoint. Orchestrates: fetch -> parse -> categorize -> output."""
    parser = argparse.ArgumentParser(
        description="Extract and categorize OFAC-sanctioned digital currency addresses."
    )
    parser.add_argument(
        "--xml",
        type=str,
        default=None,
        help="Path to local SDN Advanced XML file (skips download).",
    )
    parser.add_argument(
        "--source",
        type=str,
        default="SDN",
        choices=list(SOURCES.keys()),
        help="OFAC list to use (default: SDN).",
    )
    parser.add_argument(
        "--config",
        type=str,
        default="config/chain_mapping.yaml",
        help="Path to chain mapping config (default: config/chain_mapping.yaml).",
    )
    parser.add_argument(
        "--output-dir",
        type=str,
        default="data",
        help="Output directory (default: data).",
    )
    parser.add_argument(
        "--static-dir",
        type=str,
        default="static",
        help="Site templates copied into the output directory (default: static).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        default=False,
        help="Publish even if the address count dropped by more than 5%%.",
    )
    parser.add_argument(
        "--verbose", "-v",
        action="store_true",
        help="Enable verbose logging.",
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s: %(message)s",
    )

    try:
        # Step 1: Fetch XML
        if args.xml:
            xml_path = args.xml
            logger.info("Using local XML: %s", xml_path)
        else:
            xml_path = download_sdn_xml(source=args.source)

        # Step 2: Parse XML
        logger.info("Parsing XML...")
        parsed = parse_sdn_xml_detailed(xml_path)
        parsed.source_xml_sha256 = sha256_file(xml_path)
        logger.info(
            "Extracted %d raw address records (OFAC date of issue %s).",
            len(parsed.addresses), parsed.ofac_date_of_issue,
        )

        # Step 3: Categorize
        logger.info("Loading chain mapping from %s...", args.config)
        chain_mapping = load_chain_mapping(args.config)
        result = categorize_addresses_detailed(parsed.addresses, chain_mapping)
        categorized = result.chains
        total = sum(len(addrs) for addrs in categorized.values())

        # Step 4: Circuit breaker, before anything is written.
        reason = check_circuit_breaker(
            parsed.digital_currency_feature_type_count,
            total,
            _previous_total(args.output_dir),
            force=args.force,
        )
        if reason:
            logger.error("Circuit breaker tripped, nothing written: %s", reason)
            return 1

        # Step 5: Generate output
        logger.info("Generating output to %s...", args.output_dir)
        outcome = generate_output(
            categorized,
            output_dir=args.output_dir,
            source_list=args.source,
            source_xml_url=SOURCES[args.source],
            ofac_date_of_issue=parsed.ofac_date_of_issue,
            source_xml_sha256=parsed.source_xml_sha256,
            unmapped_tickers=result.unmapped_tickers,
            static_dir=args.static_dir,
        )

        # Step 6: Refresh the README snapshot so it stays in sync with the data
        # on every run (README lives one level above the data output dir).
        readme_path = os.path.join(
            os.path.dirname(os.path.abspath(args.output_dir)), "README.md"
        )
        update_readme(readme_path, args.output_dir)

        # Print summary
        status = "unchanged" if outcome.skipped else f"+{outcome.added}/-{outcome.removed}"
        print(f"\nSummary: {total} addresses across {len(categorized)} chains ({status})")
        for chain, addrs in sorted(categorized.items()):
            print(f"  {chain}: {len(addrs)}")
        if result.unmapped_tickers:
            print(f"  unmapped tickers: {', '.join(result.unmapped_tickers)}")

        return 0

    except Exception:
        logger.exception("Pipeline failed")
        return 1


if __name__ == "__main__":
    sys.exit(main())
