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
