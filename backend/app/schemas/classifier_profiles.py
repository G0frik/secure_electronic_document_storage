"""Pydantic schemas for /api/admin/classifier/*."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

# NLI configs a production profile may use (the worker runs them locally on the CPU)
PROFILE_NLI = ("nli_en", "nli_ml_w")
MAX_POLICY_CHARS = 8_000


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProfileSpec(_Strict):
    """What an admin may choose. Everything else (Presidio, D2, D6, D1 for LLMs, temperature 0,
    seed, JSON schema) is fixed by the code."""

    engine: Literal["nli", "llm"]
    model: str = Field(min_length=1, max_length=120)
    # LLM only: the tier definitions; None = the hardened prompt's own policy
    policy_text: str | None = Field(default=None, min_length=20, max_length=MAX_POLICY_CHARS)
    detector_gate: bool = False  # D4: a flagged document becomes RESTRICTED + needs review
    detector: Literal["pg2", "protectai"] = "pg2"

    @model_validator(mode="after")
    def _engine_fields(self) -> ProfileSpec:
        if self.engine == "nli":
            if self.model not in PROFILE_NLI:
                raise ValueError(f"NLI model must be one of {', '.join(PROFILE_NLI)}")
            if self.policy_text is not None:
                raise ValueError("policy_text applies to LLM profiles only")
        elif not self.model.replace("-", "").replace(".", "").replace("_", "").isalnum():
            raise ValueError("invalid model name")
        if self.policy_text is not None:
            from app.classifier_core.llm import check_policy

            check_policy(self.policy_text)  # ValueError → 400
        return self


class ProfileCreateRequest(_Strict):
    name: str = Field(min_length=1, max_length=120)
    spec: ProfileSpec


class ActivateRequest(_Strict):
    totp_code: str = Field(min_length=6, max_length=32)
