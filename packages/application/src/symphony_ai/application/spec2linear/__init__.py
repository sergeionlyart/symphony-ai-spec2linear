from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

__all__ = [
    "ApplyService",
    "PlanService",
    "ResumeService",
    "ValidateService",
    "VerifyService",
]

if TYPE_CHECKING:
    from .apply_service import ApplyService
    from .plan_service import PlanService
    from .resume_service import ResumeService
    from .validate_service import ValidateService
    from .verify_service import VerifyService


def __getattr__(name: str) -> Any:
    module_name_by_symbol = {
        "ApplyService": ".apply_service",
        "PlanService": ".plan_service",
        "ResumeService": ".resume_service",
        "ValidateService": ".validate_service",
        "VerifyService": ".verify_service",
    }
    module_name = module_name_by_symbol.get(name)
    if module_name is None:
        raise AttributeError(name)
    module = import_module(module_name, __name__)
    return getattr(module, name)
