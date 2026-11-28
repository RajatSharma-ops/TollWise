from fastapi import APIRouter
from src.annual_pass.controller import get_annual_pass_controller

router = APIRouter(prefix="/annual-pass", tags=["Annual Pass"])
annual_pass_controller = get_annual_pass_controller()


@router.get("/status")
def get_dataset_status():
    """
    Returns information on whether the NHAI Annual Pass local JSON dataset is loaded.
    """
    metadata = annual_pass_controller._metadata
    return {
        "dataset_loaded": annual_pass_controller._dataset_loaded,
        "eligible_plazas_count": len(annual_pass_controller._records),
        "dataset_path": str(annual_pass_controller.dataset_path),
        "source_url": metadata.source_url if metadata else None,
        "retrieved_at": metadata.retrieved_at if metadata else None,
        "error": annual_pass_controller._dataset_error,
    }
