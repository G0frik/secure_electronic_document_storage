"""Admin: choose the production classifier (profiles), canary check, reclassify, tier review."""

from __future__ import annotations

import uuid
from typing import Any

from flask import Blueprint, abort, jsonify, request
from pydantic import BaseModel, ValidationError

from app.extensions import limiter
from app.schemas.classifier_profiles import ActivateRequest, ProfileCreateRequest
from app.services import classifier_profiles as profiles
from app.services import csrf
from app.utils.auth_decorators import admin_required, current_user_or_none

bp = Blueprint("admin_classifier", __name__, url_prefix="/api/admin/classifier")


def _actor() -> Any:
    actor = current_user_or_none()
    if actor is None:  # admin_required already guarantees a user
        abort(401)
    return actor


def _parse(model: type[BaseModel], body: Any) -> Any:
    try:
        return model.model_validate(body or {})
    except ValidationError as exc:
        abort(400, description="; ".join(
            f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()
        ))  # fmt: skip


def _profile_or_404(profile_id: uuid.UUID) -> Any:
    profile = profiles.get(profile_id)
    if profile is None:
        abort(404, description="Profile not found.")
    return profile


@bp.get("")
@admin_required
def overview():  # type: ignore[no-untyped-def]
    return jsonify(profiles.overview()), 200


@bp.get("/llm-models")
@admin_required
def llm_models():  # type: ignore[no-untyped-def]
    models, error = profiles.llm_models()
    return jsonify({"models": models, "error": error}), 200


@bp.post("/profiles")
@admin_required
@csrf.csrf_protect
def create_profile():  # type: ignore[no-untyped-def]
    req = _parse(ProfileCreateRequest, request.get_json(silent=True))
    try:
        profile = profiles.create(req, _actor())
    except profiles.ProfileError as exc:
        abort(400, description=str(exc))
    return jsonify(profiles.profile_payload(profile)), 201


@bp.get("/profiles/<uuid:profile_id>")
@admin_required
def get_profile(profile_id: uuid.UUID):  # type: ignore[no-untyped-def]
    return jsonify(profiles.profile_payload(_profile_or_404(profile_id))), 200


@bp.post("/profiles/<uuid:profile_id>/canary")
@admin_required
@csrf.csrf_protect
def start_canary(profile_id: uuid.UUID):  # type: ignore[no-untyped-def]
    profile = _profile_or_404(profile_id)
    try:
        profiles.start_canary(profile, _actor())
    except profiles.ProfileError as exc:
        abort(409, description=str(exc))
    return jsonify(profiles.profile_payload(profile)), 202


@bp.post("/profiles/<uuid:profile_id>/activate")
@limiter.limit("5 per minute")
@admin_required
@csrf.csrf_protect
def activate(profile_id: uuid.UUID):  # type: ignore[no-untyped-def]
    req = _parse(ActivateRequest, request.get_json(silent=True))
    profile = _profile_or_404(profile_id)
    try:
        profiles.activate(profile, _actor(), req.totp_code)
    except profiles.StepUpError as exc:
        abort(403, description=str(exc))
    except profiles.ProfileError as exc:
        abort(409, description=str(exc))
    return jsonify(profiles.profile_payload(profile)), 200


@bp.post("/reclassify-all")
@limiter.limit("2 per minute")
@admin_required
@csrf.csrf_protect
def reclassify_all():  # type: ignore[no-untyped-def]
    return jsonify({"queued": profiles.reclassify_all(_actor())}), 202


@bp.get("/review")
@admin_required
def review():  # type: ignore[no-untyped-def]
    return jsonify(
        {"items": [profiles.review_payload(c, f) for c, f in profiles.review_items()]}
    ), 200


@bp.post("/review/<uuid:classification_id>/<any(accept, keep):decision>")
@admin_required
@csrf.csrf_protect
def decide(classification_id: uuid.UUID, decision: str):  # type: ignore[no-untyped-def]
    actor = _actor()
    try:
        if decision == "accept":
            row = profiles.accept_lower(classification_id, actor)
        else:
            row = profiles.keep_higher(classification_id, actor)
    except LookupError as exc:
        abort(404, description=str(exc))
    except profiles.ProfileError as exc:
        abort(409, description=str(exc))
    return jsonify({"file_id": str(row.file_id), "version": row.version,
                    "final_tier": row.final_tier.value if row.final_tier else None}), 200  # fmt: skip
