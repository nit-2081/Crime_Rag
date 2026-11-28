"""Configured chat models available to the frontend."""

from fastapi import APIRouter

from app.config.llm_config import available_llm_models, get_active_llm
from app.schemas.api_models import LLMModelsResponse, LLMModelOption

router = APIRouter()


@router.get("/models", response_model=LLMModelsResponse, summary="List configured chat models")
def list_models() -> LLMModelsResponse:
    active = get_active_llm()
    options = [LLMModelOption(**model) for model in available_llm_models()]
    default_id = f"{active.provider}:{active.model}"
    if options and default_id not in {option.id for option in options}:
        default_id = options[0].id
    return LLMModelsResponse(
        models=options,
        default_model_id=default_id,
    )
