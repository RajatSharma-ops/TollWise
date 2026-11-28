import logging
import math
import os
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Optional

from pydantic import ValidationError

from src.annual_pass.dtos import AnnualPassStatus, TollEvaluationResult
from src.annual_pass.models import DatasetMetadata, EligiblePlazaRecord, EligiblePlazasDataset
from src.utils.text_normalizer import normalize_plaza_name

logger = logging.getLogger(__name__)

DEFAULT_DATASET_PATH = Path("data/eligible_toll_plazas.json")
GEO_MATCH_MAX_KM = 5.0


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


class AnnualPassController:
    """
    Controller responsible for loading the local Rajmargyatra eligible toll plazas JSON
    into memory and evaluating toll plazas against it.
    Never performs network calls or launches a browser.
    """

    def __init__(self, dataset_path: str | Path | None = None, auto_load: bool = True):
        env_path = os.getenv("NHAI_ELIGIBLE_PLAZAS_PATH")
        if dataset_path is not None:
            self.dataset_path = Path(dataset_path)
        elif env_path:
            self.dataset_path = Path(env_path)
        else:
            self.dataset_path = DEFAULT_DATASET_PATH

        self._records: List[EligiblePlazaRecord] = []
        self._by_id: Dict[int, EligiblePlazaRecord] = {}
        self._by_normalized_name: Dict[str, List[EligiblePlazaRecord]] = defaultdict(list)
        self._metadata: Optional[DatasetMetadata] = None
        self._dataset_loaded: bool = False
        self._dataset_error: Optional[str] = None

        if auto_load:
            self.load_dataset()

    def load_dataset(self) -> bool:
        """
        Loads and validates the local JSON dataset into memory once.
        If missing or invalid, marks eligibility data unavailable without raising.
        """
        logger.info("NHAI eligibility dataset load started: path=%s", self.dataset_path)
        self._records = []
        self._by_id = {}
        self._by_normalized_name = defaultdict(list)
        self._metadata = None
        self._dataset_loaded = False
        self._dataset_error = None

        if not self.dataset_path.is_file():
            self._dataset_error = f"Eligibility dataset file not found at {self.dataset_path}"
            logger.error("NHAI eligibility dataset unavailable: %s", self._dataset_error)
            return False

        try:
            raw_text = self.dataset_path.read_text(encoding="utf-8")
            dataset = EligiblePlazasDataset.model_validate_json(raw_text)
        except (OSError, ValidationError, ValueError) as exc:
            self._dataset_error = f"Failed to parse or validate eligibility dataset: {exc}"
            logger.error("NHAI eligibility dataset invalid: %s", self._dataset_error)
            return False

        if not dataset.records:
            self._dataset_error = "Eligibility dataset contains zero records"
            logger.error("NHAI eligibility dataset invalid: %s", self._dataset_error)
            return False

        for record in dataset.records:
            self._records.append(record)
            self._by_id[record.tollplaza_id] = record
            self._by_normalized_name[record.normalized_name].append(record)

        self._metadata = dataset.metadata
        self._dataset_loaded = True
        logger.info(
            "NHAI eligibility cache initialization completed: records=%d source=%s retrieved_at=%s",
            len(self._records),
            dataset.metadata.source_url,
            dataset.metadata.retrieved_at,
        )
        return True

    def evaluate_toll(
        self,
        plaza_name: str,
        normal_fee: float,
        has_annual_pass: bool,
        plaza_id: Optional[int] = None,
        nh_number: Optional[str] = None,
        latitude: Optional[float] = None,
        longitude: Optional[float] = None,
    ) -> TollEvaluationResult:
        """
        Evaluates a single toll plaza against the in-memory NHAI eligible plaza index.
        """
        if not has_annual_pass:
            return TollEvaluationResult(
                name=plaza_name,
                normal_fee=normal_fee,
                annual_pass_status=AnnualPassStatus.NOT_COVERED,
                payable_fee=normal_fee,
            )

        if not self._dataset_loaded or not self._records:
            return TollEvaluationResult(
                name=plaza_name,
                normal_fee=normal_fee,
                annual_pass_status=AnnualPassStatus.UNKNOWN,
                payable_fee=normal_fee,
            )

        status = self._match_plaza(
            plaza_name=plaza_name,
            plaza_id=plaza_id,
            nh_number=nh_number,
            latitude=latitude,
            longitude=longitude,
        )

        payable_fee = 0.0 if status == AnnualPassStatus.COVERED else normal_fee
        return TollEvaluationResult(
            name=plaza_name,
            normal_fee=normal_fee,
            annual_pass_status=status,
            payable_fee=payable_fee,
        )

    def _match_plaza(
        self,
        plaza_name: str,
        plaza_id: Optional[int] = None,
        nh_number: Optional[str] = None,
        latitude: Optional[float] = None,
        longitude: Optional[float] = None,
    ) -> AnnualPassStatus:
        """
        Matches a TollGuru plaza against the cached Rajmargyatra dataset using strict priority:
        1. Official toll-plaza ID
        2. Exact normalized plaza name
        3. Plaza name + highway number (disambiguation)
        4. Plaza name + geographical context (disambiguation)
        Never relies on fuzzy similarity alone to waive a toll.
        """
        # 1. Official toll-plaza code / ID
        if plaza_id is not None and plaza_id in self._by_id:
            return AnnualPassStatus.COVERED

        if not plaza_name or plaza_name.strip().lower() == "unknown toll plaza":
            return AnnualPassStatus.UNKNOWN

        normalized = normalize_plaza_name(plaza_name)
        if not normalized or len(normalized) < 3:
            return AnnualPassStatus.UNKNOWN

        # 2. Exact normalized plaza name
        candidates = self._by_normalized_name.get(normalized, [])
        if len(candidates) == 1:
            return AnnualPassStatus.COVERED

        if len(candidates) > 1:
            # 3. Disambiguate with highway number
            if nh_number:
                nh_norm = nh_number.strip().upper().replace(" ", "").replace("-", "")
                nh_matches = [
                    c for c in candidates
                    if c.nh_number and c.nh_number.upper() == nh_norm
                ]
                if len(nh_matches) == 1:
                    return AnnualPassStatus.COVERED

            # 4. Disambiguate with geographical context
            if latitude is not None and longitude is not None:
                geo_matches = [
                    c for c in candidates
                    if _haversine_km(latitude, longitude, c.latitude, c.longitude) <= GEO_MATCH_MAX_KM
                ]
                if len(geo_matches) == 1:
                    return AnnualPassStatus.COVERED

            logger.warning(
                "Ambiguous toll plaza match: plaza='%s' normalized='%s' candidates=%d",
                plaza_name,
                normalized,
                len(candidates),
            )
            return AnnualPassStatus.UNKNOWN

        return AnnualPassStatus.NOT_COVERED


_shared_annual_pass_controller: Optional[AnnualPassController] = None


def get_annual_pass_controller() -> AnnualPassController:
    """
    Returns the shared in-memory AnnualPassController instance.
    """
    global _shared_annual_pass_controller
    if _shared_annual_pass_controller is None:
        _shared_annual_pass_controller = AnnualPassController(auto_load=False)
    return _shared_annual_pass_controller
