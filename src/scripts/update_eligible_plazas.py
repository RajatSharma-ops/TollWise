"""
Explicitly triggered management script to ingest NHAI Annual Pass eligible toll plazas
from the official Rajmargyatra website and persist them atomically to a local JSON file.

Usage:
    python -m src.scripts.update_eligible_plazas
"""

import argparse
import json
import logging
import os
import re
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from pydantic import ValidationError

from src.annual_pass.models import (
    DatasetMetadata,
    EligiblePlazaRecord,
    EligiblePlazasDataset,
    PlazaCharges,
)
from src.utils.text_normalizer import normalize_plaza_name

logger = logging.getLogger(__name__)

DEFAULT_OUTPUT_PATH = Path(os.getenv("NHAI_ELIGIBLE_PLAZAS_PATH", "data/eligible_toll_plazas.json"))
SOURCE_URL = "https://rajmargyatra.nhai.gov.in/eligible-toll-plazas"
FETCH_SCRIPT_PATH = Path(__file__).resolve().parent / "fetch_rajmargyatra.mjs"

_NH_PATTERN = re.compile(r"\b(N[HE]\s*-?\s*\d+[A-Z]*)\b", re.IGNORECASE)


def _extract_nh_number(stretch: Optional[str]) -> Optional[str]:
    if not stretch or stretch.strip().upper() == "N/A":
        return None
    match = _NH_PATTERN.search(stretch)
    if not match:
        return None
    return re.sub(r"[\s-]+", "", match.group(1).upper())


def _parse_float(value: Any) -> Optional[float]:
    if value is None or value == "" or str(value).strip().upper() == "N/A":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def fetch_raw_rajmargyatra_payload(timeout_seconds: int = 180) -> Dict[str, Any]:
    """
    Runs the browser-based Rajmargyatra fetcher script and returns its parsed JSON payload.
    """
    node_bin = os.getenv("NODE_BIN", "node")
    cmd = [node_bin, "--experimental-websocket", str(FETCH_SCRIPT_PATH)]
    logger.info("Starting Rajmargyatra browser ingestion from %s", SOURCE_URL)
    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout_seconds,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"Rajmargyatra browser fetch failed (exit={result.returncode}): {result.stderr.strip()}"
        )
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Invalid JSON returned by Rajmargyatra fetcher: {exc}") from exc

    if not isinstance(payload, dict) or not isinstance(payload.get("records"), list):
        raise RuntimeError("Fetcher payload missing 'records' list")
    return payload


def validate_and_deduplicate_records(
    raw_records: List[Dict[str, Any]],
) -> Tuple[List[EligiblePlazaRecord], int]:
    """
    Validates raw Rajmargyatra records and deduplicates by tollplaza_id.
    Returns (valid_unique_records, skipped_invalid_count).
    """
    deduped: Dict[int, EligiblePlazaRecord] = {}
    skipped_invalid = 0

    for raw in raw_records:
        if not isinstance(raw, dict):
            skipped_invalid += 1
            continue

        raw_id = raw.get("tollplaza_id")
        raw_name = raw.get("tollplaza_name")
        loc = raw.get("location") if isinstance(raw.get("location"), dict) else {}
        lat = _parse_float(loc.get("latitude") if loc else raw.get("latitude"))
        lng = _parse_float(loc.get("longitude") if loc else raw.get("longitude"))

        if raw_id is None or not isinstance(raw_name, str) or not raw_name.strip() or lat is None or lng is None:
            skipped_invalid += 1
            continue

        normalized = normalize_plaza_name(raw_name)
        if not normalized:
            skipped_invalid += 1
            continue

        stretch_raw = raw.get("stretch")
        stretch = (
            stretch_raw.strip()
            if isinstance(stretch_raw, str) and stretch_raw.strip() and stretch_raw.strip().upper() != "N/A"
            else None
        )

        raw_charges = raw.get("charges") if isinstance(raw.get("charges"), dict) else {}
        charges = PlazaCharges(
            single_journey=_parse_float(raw_charges.get("singleJourney") or raw.get("CarRate_single")),
            return_journey=_parse_float(raw_charges.get("returnJourney") or raw.get("CarRate_multi")),
            monthly_pass=_parse_float(raw_charges.get("monthlyPass") or raw.get("CarRate_mth")),
        )

        try:
            record = EligiblePlazaRecord(
                tollplaza_id=int(raw_id),
                plaza_name=raw_name.strip(),
                normalized_name=normalized,
                latitude=lat,
                longitude=lng,
                stretch=stretch,
                nh_number=_extract_nh_number(stretch),
                charges=charges,
            )
        except (ValidationError, ValueError, TypeError):
            skipped_invalid += 1
            continue

        if record.tollplaza_id not in deduped:
            deduped[record.tollplaza_id] = record

    sorted_records = sorted(deduped.values(), key=lambda r: r.tollplaza_id)
    return sorted_records, skipped_invalid


def write_dataset_atomically(dataset: EligiblePlazasDataset, output_path: Path) -> None:
    """
    Writes the dataset to a temporary file in the target directory, validates it,
    and atomically replaces output_path. Existing file is untouched on any error.
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)
    serialized = dataset.model_dump_json(indent=2)

    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(output_path.parent),
            prefix=".eligible_toll_plazas_",
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            tmp_file.write(serialized)
            tmp_file.flush()
            os.fsync(tmp_file.fileno())
            tmp_path = Path(tmp_file.name)

        # Re-read and validate temporary file before replacing target
        reloaded = tmp_path.read_text(encoding="utf-8")
        EligiblePlazasDataset.model_validate_json(reloaded)

        os.replace(tmp_path, output_path)
        tmp_path = None
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def update_eligible_plazas(output_path: Path = DEFAULT_OUTPUT_PATH) -> EligiblePlazasDataset:
    """
    Fetches, validates, deduplicates, and atomically persists the eligible plazas dataset.
    """
    payload = fetch_raw_rajmargyatra_payload()
    raw_records = payload["records"]
    records, skipped_invalid = validate_and_deduplicate_records(raw_records)

    if not records:
        raise ValueError(
            f"No valid eligible plaza records extracted (raw={len(raw_records)}, skipped={skipped_invalid}). "
            "Preserving existing dataset."
        )

    dataset = EligiblePlazasDataset(
        metadata=DatasetMetadata(
            source_url=str(payload.get("source_url") or SOURCE_URL),
            retrieved_at=str(payload.get("retrieved_at") or datetime.now(timezone.utc).isoformat()),
            total_unique_records=len(records),
            source_version=payload.get("source_version"),
        ),
        records=records,
    )

    write_dataset_atomically(dataset, output_path)
    logger.info(
        "Successfully updated eligible toll plazas dataset: path=%s total_unique=%d skipped_invalid=%d",
        output_path,
        len(records),
        skipped_invalid,
    )
    return dataset


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )
    parser = argparse.ArgumentParser(
        description="Manually ingest NHAI Annual Pass eligible toll plazas from Rajmargyatra."
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT_PATH,
        help="Destination JSON path (default: data/eligible_toll_plazas.json)",
    )
    args = parser.parse_args()
    dataset = update_eligible_plazas(output_path=args.output)
    print(
        f"Saved {dataset.metadata.total_unique_records} unique eligible toll plazas "
        f"to {args.output} (retrieved_at={dataset.metadata.retrieved_at})"
    )


if __name__ == "__main__":
    main()
