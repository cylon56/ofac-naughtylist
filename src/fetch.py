"""Download the SDN (or Consolidated) Advanced XML file from OFAC."""

import hashlib
import logging
import time

import requests

logger = logging.getLogger(__name__)

# Single source of truth for OFAC list URLs. These are the canonical Sanctions
# List Service endpoints (the treasury.gov/ofac/downloads URLs redirect here).
SOURCES = {
    "SDN": "https://sanctionslistservice.ofac.treas.gov/api/publicationpreview/exports/sdn_advanced.xml",
    "CONSOLIDATED": "https://sanctionslistservice.ofac.treas.gov/api/publicationpreview/exports/cons_advanced.xml",
}

# Backward-compatible alias.
URLS = SOURCES

USER_AGENT = "ofac-naughtylist/1.0 (https://github.com/cylon56/ofac-naughtylist)"


def sha256_file(path: str, chunk_size: int = 1024 * 1024) -> str:
    """Return the hex SHA-256 of a file, read in chunks."""
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download_sdn_xml(
    output_path: str = "./sdn_advanced.xml",
    source: str = "SDN",
) -> str:
    """
    Download the SDN (or Consolidated) Advanced XML file from OFAC.

    Args:
        output_path: Local path to save the downloaded XML.
        source: "SDN" or "CONSOLIDATED".

    Returns:
        Path to the downloaded file.

    Raises:
        requests.HTTPError: If the download fails after retries.
        ValueError: If source is not recognized.
    """
    if source not in SOURCES:
        raise ValueError(f"Unknown source: {source}. Must be one of: {list(SOURCES.keys())}")

    url = SOURCES[source]
    headers = {"User-Agent": USER_AGENT}

    max_retries = 3
    backoff_seconds = 2

    for attempt in range(1, max_retries + 1):
        try:
            logger.info("Downloading %s XML (attempt %d/%d)...", source, attempt, max_retries)
            with requests.get(url, headers=headers, stream=True, timeout=120) as response:
                response.raise_for_status()
                with open(output_path, "wb") as f:
                    for chunk in response.iter_content(chunk_size=1024 * 1024):
                        f.write(chunk)

            logger.info("Downloaded %s to %s", source, output_path)
            return output_path

        except (requests.RequestException, TimeoutError) as e:
            if attempt == max_retries:
                logger.error("Failed to download after %d attempts: %s", max_retries, e)
                raise
            wait = backoff_seconds * (2 ** (attempt - 1))
            logger.warning("Download attempt %d failed: %s. Retrying in %ds...", attempt, e, wait)
            time.sleep(wait)

    # Should not reach here, but satisfy type checker
    raise RuntimeError("Download failed")
