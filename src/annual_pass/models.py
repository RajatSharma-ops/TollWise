import os
from typing import Optional
from pydantic import BaseModel, Field


class PlazaCharges(BaseModel):
    single_journey: Optional[float] = None
    return_journey: Optional[float] = None
    monthly_pass: Optional[float] = None


class EligiblePlazaRecord(BaseModel):
    """
    Represents a validated NHAI Annual Pass eligible toll plaza record
    ingested from Rajmargyatra.
    """
    tollplaza_id: int = Field(..., gt=0)
    plaza_name: str = Field(..., min_length=1)
    normalized_name: str = Field(..., min_length=1)
    latitude: float = Field(..., ge=-90.0, le=90.0)
    longitude: float = Field(..., ge=-180.0, le=180.0)
    stretch: Optional[str] = None
    nh_number: Optional[str] = None
    charges: Optional[PlazaCharges] = None


class DatasetMetadata(BaseModel):
    source_url: str
    retrieved_at: str
    total_unique_records: int = Field(..., ge=1)
    source_version: Optional[str] = None


class EligiblePlazasDataset(BaseModel):
    metadata: DatasetMetadata
    records: list[EligiblePlazaRecord]


class GeoMatchingConfig(BaseModel):
    """
    Configurable thresholds for geospatial toll plaza matching.
    """
    geo_primary_radius_km: float = Field(
        default_factory=lambda: float(os.getenv("GEO_PRIMARY_RADIUS_KM", "2.0")),
        gt=0.0,
    )
    geo_max_radius_km: float = Field(
        default_factory=lambda: float(os.getenv("GEO_MAX_RADIUS_KM", "5.0")),
        gt=0.0,
    )
    geo_ambiguity_gap_km: float = Field(
        default_factory=lambda: float(os.getenv("GEO_AMBIGUITY_GAP_KM", "0.5")),
        ge=0.0,
    )
    name_similarity_threshold: float = Field(
        default_factory=lambda: float(os.getenv("NAME_SIMILARITY_THRESHOLD", "0.65")),
        ge=0.0,
        le=1.0,
    )
    name_verified_similarity_threshold: float = Field(
        default_factory=lambda: float(os.getenv("NAME_VERIFIED_SIMILARITY_THRESHOLD", "0.85")),
        ge=0.0,
        le=1.0,
    )
