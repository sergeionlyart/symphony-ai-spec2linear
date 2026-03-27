from __future__ import annotations

from typing import Any


class Spec2LinearError(Exception):
    error_code = "spec2linear_error"

    def __init__(
        self,
        message: str,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}


class InputError(Spec2LinearError):
    error_code = "input_error"


class ConfigError(Spec2LinearError):
    error_code = "config_error"


class ValidationError(Spec2LinearError):
    error_code = "validation_error"


class LLMSchemaError(Spec2LinearError):
    error_code = "llm_schema_error"


class LLMRequestError(Spec2LinearError):
    error_code = "llm_request_error"


class LLMTimeoutError(Spec2LinearError):
    error_code = "llm_timeout_error"


class LLMTransportError(Spec2LinearError):
    error_code = "llm_transport_error"


class LLMRateLimitError(Spec2LinearError):
    error_code = "llm_rate_limit_error"


class LLMAuthError(Spec2LinearError):
    error_code = "llm_auth_error"


class LLMServiceError(Spec2LinearError):
    error_code = "llm_service_error"


class LLMQualityError(Spec2LinearError):
    error_code = "llm_quality_error"


class LLMIncompleteError(Spec2LinearError):
    error_code = "llm_incomplete_error"


class LLMRefusalError(Spec2LinearError):
    error_code = "llm_refusal_error"


class LLMModelLimitError(Spec2LinearError):
    error_code = "llm_model_limit_error"


class NormalizationError(Spec2LinearError):
    error_code = "normalization_error"


class LinearLookupError(Spec2LinearError):
    error_code = "linear_lookup_error"


class LinearTransportError(Spec2LinearError):
    error_code = "linear_transport_error"


class LinearGraphQLError(Spec2LinearError):
    error_code = "linear_graphql_error"


class PartialApplyError(Spec2LinearError):
    error_code = "partial_apply_error"


class VerificationError(Spec2LinearError):
    error_code = "verification_error"
