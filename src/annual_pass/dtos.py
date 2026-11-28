from enum import Enum
from pydantic import BaseModel


class AnnualPassStatus(str, Enum):
    COVERED = "COVERED"
    NOT_COVERED = "NOT_COVERED"
    UNKNOWN = "UNKNOWN"


class MatchClassification(str, Enum):
    EXACT_MATCH = "EXACT_MATCH"
    GEO_MATCH = "GEO_MATCH"
    NAME_VERIFIED_MATCH = "NAME_VERIFIED_MATCH"
    AMBIGUOUS_MATCH = "AMBIGUOUS_MATCH"
    NO_MATCH = "NO_MATCH"


class TollEvaluationResult(BaseModel):
    name: str
    normal_fee: float
    annual_pass_status: AnnualPassStatus
    payable_fee: float
