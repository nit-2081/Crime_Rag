"""Health check endpoint."""

from fastapi import APIRouter

from app.config.settings import get_settings
from app.schemas.api_models import HealthResponse

router = APIRouter()


@router.get("/health", response_model=HealthResponse, summary="Application health")
def health() -> HealthResponse:
    settings = get_settings()
    return HealthResponse(
        status="ok",
        app_env=settings.app_env,
        version=settings.app_version,
    )
