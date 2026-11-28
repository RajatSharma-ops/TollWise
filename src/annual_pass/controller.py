from collections import defaultdict
from dataclasses import dataclass
import logging
import math
import os
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from pydantic import ValidationError

from src.annual_pass.dtos import AnnualPassStatus, MatchClassification, TollEvaluationResult
from src.annual_pass.models import (
    DatasetMetadata,
    EligiblePlazaRecord,
    EligiblePlazasDataset,
    GeoMatchingConfig,
)
from src.utils.text_normalizer import compute_name_similarity, normalize_plaza_name

logger = logging.getLogger(__name__)

DEFAULT_DATASET_PATH = Path("data/eligible_toll_plazas.json")


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def _normalize_nh(nh: Optional[str]) -> Optional[str]:
    if not nh:
        return None
    return nh.strip().upper().replace(" ", "").replace("-", "")


@dataclass
class PlazaMatchResult:
    classification: MatchClassification
    matched_record: Optional[EligiblePlazaRecord] = None
    distance_km: Optional[float] = None
    confidence: str = "NONE"
    evidence: str = ""


class AnnualPassController:
    """
    Controller responsible for loading the local Rajmargyatra eligible toll plazas JSON
    into memory and evaluating toll plazas using geospatial + metadata matching.
    Never performs network calls or launches a browser.
    """

    def __init__(
        self,
        dataset_path: str | Path | None = None,
        auto_load: bool = True,
        matching_config: Optional[GeoMatchingConfig] = None,
    ):
        env_path = os.getenv("NHAI_ELIGIBLE_PLAZAS_PATH")
        if dataset_path is not None:
            self.dataset_path = Path(dataset_path)
        elif env_path:
            self.dataset_path = Path(env_path)
        else:
            self.dataset_path = DEFAULT_DATASET_PATH

        self.config = matching_config or GeoMatchingConfig()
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
        Evaluates a single toll plaza:
        1. Identifies the plaza via geospatial + metadata matching.
        2. Determines eligibility strictly from the authoritative NHAI dataset.
        3. Logs full explainability details for every evaluated plaza.
        """
        if not has_annual_pass:
            self._log_evaluation(
                plaza_name=plaza_name,
                latitude=latitude,
                longitude=longitude,
                nh_number=nh_number,
                match_result=PlazaMatchResult(
                    classification=MatchClassification.NO_MATCH,
                    confidence="NONE",
                    evidence="Skipped matching (user has no Annual Pass)",
                ),
                status=AnnualPassStatus.NOT_COVERED,
                reason="User does not hold an NHAI Annual Pass",
            )
            return TollEvaluationResult(
                name=plaza_name,
                normal_fee=normal_fee,
                annual_pass_status=AnnualPassStatus.NOT_COVERED,
                payable_fee=normal_fee,
            )

        if not self._dataset_loaded or not self._records:
            self._log_evaluation(
                plaza_name=plaza_name,
                latitude=latitude,
                longitude=longitude,
                nh_number=nh_number,
                match_result=PlazaMatchResult(
                    classification=MatchClassification.NO_MATCH,
                    confidence="NONE",
                    evidence="NHAI dataset not loaded",
                ),
                status=AnnualPassStatus.UNKNOWN,
                reason="Authoritative NHAI eligibility dataset is unavailable",
            )
            return TollEvaluationResult(
                name=plaza_name,
                normal_fee=normal_fee,
                annual_pass_status=AnnualPassStatus.UNKNOWN,
                payable_fee=normal_fee,
            )

        match_result = self._resolve_plaza_match(
            plaza_name=plaza_name,
            plaza_id=plaza_id,
            nh_number=nh_number,
            latitude=latitude,
            longitude=longitude,
        )

        # Eligibility determination separated from matching
        if (
            match_result.classification
            in (
                MatchClassification.EXACT_MATCH,
                MatchClassification.GEO_MATCH,
                MatchClassification.NAME_VERIFIED_MATCH,
            )
            and match_result.matched_record is not None
        ):
            status = AnnualPassStatus.COVERED
            payable_fee = 0.0
            reason = (
                f"Matched authoritative NHAI eligible plaza id={match_result.matched_record.tollplaza_id} "
                f"via {match_result.classification.value}"
            )
        elif match_result.classification == MatchClassification.AMBIGUOUS_MATCH:
            status = AnnualPassStatus.UNKNOWN
            payable_fee = normal_fee
            reason = f"Ambiguous plaza match ({match_result.evidence}); fee retained for safety"
        else:
            has_coords = latitude is not None and longitude is not None
            is_unnamed = not plaza_name or plaza_name.strip().lower() == "unknown toll plaza"
            if not has_coords and is_unnamed:
                status = AnnualPassStatus.UNKNOWN
                reason = "Insufficient TollGuru plaza metadata (missing coordinates and name)"
            else:
                status = AnnualPassStatus.NOT_COVERED
                reason = "Plaza not found in authoritative NHAI Annual Pass eligible list"
            payable_fee = normal_fee

        self._log_evaluation(
            plaza_name=plaza_name,
            latitude=latitude,
            longitude=longitude,
            nh_number=nh_number,
            match_result=match_result,
            status=status,
            reason=reason,
        )

        return TollEvaluationResult(
            name=plaza_name,
            normal_fee=normal_fee,
            annual_pass_status=status,
            payable_fee=payable_fee,
        )

    def _resolve_plaza_match(
        self,
        plaza_name: str,
        plaza_id: Optional[int] = None,
        nh_number: Optional[str] = None,
        latitude: Optional[float] = None,
        longitude: Optional[float] = None,
    ) -> PlazaMatchResult:
        """
        Geospatial-first toll plaza matching with secondary validation signals:
        1. Official plaza ID (if available)
        2. Geographic proximity (Haversine) + highway/name secondary validation
        3. Normalized name + highway verification fallback when coordinates are absent
        """
        # 1. Official plaza ID
        if plaza_id is not None and plaza_id in self._by_id:
            rec = self._by_id[plaza_id]
            dist = (
                _haversine_km(latitude, longitude, rec.latitude, rec.longitude)
                if latitude is not None and longitude is not None
                else None
            )
            return PlazaMatchResult(
                classification=MatchClassification.EXACT_MATCH,
                matched_record=rec,
                distance_km=round(dist, 4) if dist is not None else None,
                confidence="HIGH",
                evidence=f"Matched by official tollplaza_id={plaza_id}",
            )

        norm_input = normalize_plaza_name(plaza_name) if plaza_name else ""
        nh_norm = _normalize_nh(nh_number)

        # 2. Geospatial primary matching when coordinates are present
        if latitude is not None and longitude is not None:
            candidates: List[Tuple[float, float, bool, EligiblePlazaRecord]] = []
            for rec in self._records:
                dist = _haversine_km(latitude, longitude, rec.latitude, rec.longitude)
                if dist <= self.config.geo_max_radius_km:
                    name_sim = compute_name_similarity(plaza_name, rec.plaza_name)
                    nh_match = bool(nh_norm and rec.nh_number and _normalize_nh(rec.nh_number) == nh_norm)
                    candidates.append((dist, name_sim, nh_match, rec))

            if not candidates:
                return PlazaMatchResult(
                    classification=MatchClassification.NO_MATCH,
                    confidence="HIGH",
                    evidence=f"No NHAI eligible plaza within {self.config.geo_max_radius_km} km",
                )

            candidates.sort(key=lambda item: (item[0], -item[1]))
            best_dist, best_sim, best_nh, best_rec = candidates[0]
            exact_name = bool(norm_input and best_rec.normalized_name == norm_input)

            if len(candidates) == 1:
                if exact_name:
                    return PlazaMatchResult(
                        classification=MatchClassification.EXACT_MATCH,
                        matched_record=best_rec,
                        distance_km=round(best_dist, 4),
                        confidence="HIGH",
                        evidence=f"Unique geo candidate ({best_dist:.3f} km) with exact normalized name",
                    )
                if best_dist <= self.config.geo_primary_radius_km:
                    conf = (
                        "HIGH"
                        if (best_sim >= self.config.name_similarity_threshold or best_nh)
                        else "MEDIUM"
                    )
                    return PlazaMatchResult(
                        classification=MatchClassification.GEO_MATCH,
                        matched_record=best_rec,
                        distance_km=round(best_dist, 4),
                        confidence=conf,
                        evidence=(
                            f"Unique geo candidate within {self.config.geo_primary_radius_km} km "
                            f"(dist={best_dist:.3f} km, name_sim={best_sim:.2f}, nh_match={best_nh})"
                        ),
                    )
                # Between primary and max radius: require secondary validation
                if best_sim >= self.config.name_similarity_threshold or best_nh:
                    return PlazaMatchResult(
                        classification=MatchClassification.GEO_MATCH,
                        matched_record=best_rec,
                        distance_km=round(best_dist, 4),
                        confidence="MEDIUM",
                        evidence=(
                            f"Geo candidate within {self.config.geo_max_radius_km} km verified by "
                            f"secondary signal (dist={best_dist:.3f} km, name_sim={best_sim:.2f}, nh_match={best_nh})"
                        ),
                    )
                return PlazaMatchResult(
                    classification=MatchClassification.AMBIGUOUS_MATCH,
                    distance_km=round(best_dist, 4),
                    confidence="LOW",
                    evidence=(
                        f"Single geo candidate at {best_dist:.3f} km lacks secondary name/NH verification "
                        f"(name_sim={best_sim:.2f})"
                    ),
                )

            # Multiple candidates within geo_max_radius_km: check for decisive evidence
            second_dist, _, _, _ = candidates[1]
            dist_gap = second_dist - best_dist

            # Check if a single candidate has exact normalized name
            exact_matches = [c for c in candidates if norm_input and c[3].normalized_name == norm_input]
            if len(exact_matches) == 1:
                d, sim, nh_m, rec = exact_matches[0]
                return PlazaMatchResult(
                    classification=MatchClassification.EXACT_MATCH,
                    matched_record=rec,
                    distance_km=round(d, 4),
                    confidence="HIGH",
                    evidence=f"Disambiguated {len(candidates)} geo candidates by exact normalized name (dist={d:.3f} km)",
                )

            # Check if NH + name similarity uniquely identifies one candidate
            strong_secondary = [
                c for c in candidates
                if (c[2] and c[1] >= self.config.name_similarity_threshold)
                or c[1] >= self.config.name_verified_similarity_threshold
            ]
            if len(strong_secondary) == 1:
                d, sim, nh_m, rec = strong_secondary[0]
                return PlazaMatchResult(
                    classification=MatchClassification.GEO_MATCH,
                    matched_record=rec,
                    distance_km=round(d, 4),
                    confidence="HIGH",
                    evidence=(
                        f"Disambiguated {len(candidates)} geo candidates via secondary validation "
                        f"(dist={d:.3f} km, name_sim={sim:.2f}, nh_match={nh_m})"
                    ),
                )

            # Clear distance separation within primary radius
            if (
                best_dist <= self.config.geo_primary_radius_km
                and dist_gap >= self.config.geo_ambiguity_gap_km
                and (best_sim >= self.config.name_similarity_threshold or best_nh or best_dist <= 0.5)
            ):
                return PlazaMatchResult(
                    classification=MatchClassification.GEO_MATCH,
                    matched_record=best_rec,
                    distance_km=round(best_dist, 4),
                    confidence="MEDIUM",
                    evidence=(
                        f"Nearest geo candidate clearly separated (dist={best_dist:.3f} km, "
                        f"next={second_dist:.3f} km, name_sim={best_sim:.2f})"
                    ),
                )

            return PlazaMatchResult(
                classification=MatchClassification.AMBIGUOUS_MATCH,
                distance_km=round(best_dist, 4),
                confidence="LOW",
                evidence=(
                    f"{len(candidates)} NHAI plazas within {self.config.geo_max_radius_km} km "
                    f"(nearest={best_dist:.3f} km, second={second_dist:.3f} km) without decisive disambiguation"
                ),
            )

        # 3. Fallback when TollGuru coordinates are missing: strict name + NH verification
        if not norm_input or len(norm_input) < 3 or plaza_name.strip().lower() == "unknown toll plaza":
            return PlazaMatchResult(
                classification=MatchClassification.NO_MATCH,
                confidence="NONE",
                evidence="Missing coordinates and invalid/short plaza name",
            )

        name_candidates = self._by_normalized_name.get(norm_input, [])
        if len(name_candidates) == 1:
            return PlazaMatchResult(
                classification=MatchClassification.NAME_VERIFIED_MATCH,
                matched_record=name_candidates[0],
                confidence="HIGH",
                evidence="Exact normalized name match (coordinates unavailable from TollGuru)",
            )

        if len(name_candidates) > 1:
            if nh_norm:
                nh_matches = [c for c in name_candidates if _normalize_nh(c.nh_number) == nh_norm]
                if len(nh_matches) == 1:
                    return PlazaMatchResult(
                        classification=MatchClassification.NAME_VERIFIED_MATCH,
                        matched_record=nh_matches[0],
                        confidence="HIGH",
                        evidence=f"Exact normalized name + highway={nh_number} match",
                    )
            return PlazaMatchResult(
                classification=MatchClassification.AMBIGUOUS_MATCH,
                confidence="LOW",
                evidence=f"Multiple ({len(name_candidates)}) plazas share normalized name '{norm_input}' and no coordinates",
            )

        # Check high-threshold token similarity when coordinates are unavailable
        sim_matches: List[Tuple[float, EligiblePlazaRecord]] = []
        for rec in self._records:
            sim = compute_name_similarity(plaza_name, rec.plaza_name)
            if sim >= self.config.name_verified_similarity_threshold:
                sim_matches.append((sim, rec))

        if len(sim_matches) == 1:
            sim, rec = sim_matches[0]
            return PlazaMatchResult(
                classification=MatchClassification.NAME_VERIFIED_MATCH,
                matched_record=rec,
                confidence="MEDIUM",
                evidence=f"High token/name similarity ({sim:.2f}) without coordinates",
            )
        if len(sim_matches) > 1:
            return PlazaMatchResult(
                classification=MatchClassification.AMBIGUOUS_MATCH,
                confidence="LOW",
                evidence=f"Multiple ({len(sim_matches)}) plazas exceed name similarity threshold without coordinates",
            )

        return PlazaMatchResult(
            classification=MatchClassification.NO_MATCH,
            confidence="MEDIUM",
            evidence="No coordinate data and no verified name match in NHAI dataset",
        )

    def _log_evaluation(
        self,
        plaza_name: str,
        latitude: Optional[float],
        longitude: Optional[float],
        nh_number: Optional[str],
        match_result: PlazaMatchResult,
        status: AnnualPassStatus,
        reason: str,
    ) -> None:
        matched = match_result.matched_record
        logger.info(
            "Toll plaza evaluation: tg_name='%s' tg_coords=(%s,%s) nhai_name='%s' nhai_coords=(%s,%s) "
            "distance_km=%s highway='%s' classification=%s confidence=%s evidence='%s' "
            "eligibility=%s reason='%s'",
            plaza_name,
            f"{latitude:.6f}" if latitude is not None else "None",
            f"{longitude:.6f}" if longitude is not None else "None",
            matched.plaza_name if matched else "None",
            f"{matched.latitude:.6f}" if matched else "None",
            f"{matched.longitude:.6f}" if matched else "None",
            f"{match_result.distance_km:.4f}" if match_result.distance_km is not None else "N/A",
            nh_number or (matched.nh_number if matched else None) or "N/A",
            match_result.classification.value,
            match_result.confidence,
            match_result.evidence,
            status.value,
            reason,
        )


_shared_annual_pass_controller: Optional[AnnualPassController] = None


def get_annual_pass_controller() -> AnnualPassController:
    """
    Returns the shared in-memory AnnualPassController instance.
    """
    global _shared_annual_pass_controller
    if _shared_annual_pass_controller is None:
        _shared_annual_pass_controller = AnnualPassController(auto_load=False)
    return _shared_annual_pass_controller
