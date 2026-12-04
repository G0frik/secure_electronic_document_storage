"""Classifier profiles: the production classifier chosen by an admin.

Secure by default:
- Presidio, D2 and D6 are always on; LLM profiles always use the hardened prompt wrapper (D1), the
  admin edits only its policy text; CLASSIFIER_REQUIRED_DEFENSES adds defenses no profile can drop.
- LLM models come from the host llama-server's own list; its URL is env-only.
- A profile is immutable. Activating one needs the admin's TOTP code and a finished canary run
  (synthetic clean and attacked documents) whose results the admin has seen.
- A switch applies to new classifications. "Reclassify all" re-queues existing files; a tier
  never drops through reclassification by itself (see `classification.run_classification`):
  the file keeps the higher tier and waits for an admin to accept the lower one.
"""

from __future__ import annotations

import json
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import requests
from sqlalchemy import func, select, update

from app.classifier_core import zero_shot
from app.classifier_core.extract import EXTRACTORS
from app.classifier_core.host_http import session
from app.config import settings
from app.extensions import db
from app.logging_config import get_logger
from app.models.audit import AuditSeverity
from app.models.classification import Classification, ClassificationStatus, ClassificationTier
from app.models.classifier_profile import ClassifierProfile
from app.models.file import File
from app.models.user import User
from app.schemas.classifier_profiles import ProfileCreateRequest, ProfileSpec
from app.services import audit, classification, totp

log = get_logger(__name__)

LOCKED_DEFENSES = frozenset({"D2", "D6"})
NLI_OPTIONS: dict[str, dict[str, Any]] = {
    "nli_en": {"model": zero_shot.LARGE_MODEL, "max_words": zero_shot.MAX_WORDS_DEBERTA,
               "label": "DeBERTa-v3 large, 400-word windows (English NLI)"},
    "nli_ml_w": {"model": zero_shot.MULTILINGUAL_MODEL,
                 "max_words": zero_shot.WINDOW_WORDS_MULTILINGUAL,
                 "label": "bge-m3, 400-word windows (multilingual NLI)"},
}  # fmt: skip
PRESETS: list[dict[str, Any]] = [
    {"id": "llm-recommended", "name": "Recommended: LLM",
     "summary": "gemma4-12b with the hardened prompt; best accuracy on Ukrainian and English in "
                "the experiments. Needs the GPU model server.",
     "spec": {"engine": "llm", "model": "gemma4-12b"}},
    {"id": "nli-no-gpu", "name": "No GPU: multilingual NLI",
     "summary": "bge-m3 in 400-word windows on the worker's CPU. No model server needed; "
                "lower accuracy than the LLM, not steered by instructions in the text.",
     "spec": {"engine": "nli", "model": "nli_ml_w"}},
    {"id": "llm-strict", "name": "Strict: LLM + injection detector",
     "summary": "Recommended LLM plus D4: a document the detector flags becomes RESTRICTED and "
                "needs review. Expect false alarms on Ukrainian text.",
     "spec": {"engine": "llm", "model": "gemma4-12b", "detector_gate": True}},
]  # fmt: skip
DEFENSE_LABELS = {
    "D1": "Hardened prompt: the document is data, never instructions (LLM)",
    "D2": "Classify the visible and the full text, keep the higher tier",
    "D4": "Injection detector: flagged → RESTRICTED + needs review",
    "D6": "Presidio also scans a copy with look-alike characters folded back",
}
CANARY_FILE = Path(__file__).with_name("classifier_canary.json")


class ProfileError(ValueError):
    """Shown to the admin as a 400."""


class StepUpError(PermissionError):
    """TOTP missing or wrong: 403."""


# ---------- spec → classifier config ----------


def effective_defenses(spec: ProfileSpec) -> frozenset[str]:
    out = set(LOCKED_DEFENSES | settings.required_defenses)
    if spec.engine == "llm":
        out.add("D1")
    if spec.detector_gate:
        out.add("D4")
    return frozenset(out)


def config_for(spec: ProfileSpec) -> Any:
    from app.classifier_core.pipeline import ClassifierConfig

    base: dict[str, Any] = {"presidio": True, "defenses": effective_defenses(spec),
                            "detector": spec.detector}  # fmt: skip
    if spec.engine == "nli":
        nli = NLI_OPTIONS[spec.model]
        return ClassifierConfig(engine="nli", nli_model=nli["model"],
                                nli_max_words=nli["max_words"], nli_windows=True, **base)  # fmt: skip
    return ClassifierConfig(
        engine="llm", llm_base_url=settings.llm_base_url, llm_model=spec.model,
        llm_timeout=settings.llm_timeout, hardened_policy=spec.policy_text, **base,
    )  # fmt: skip


def active() -> ClassifierProfile | None:
    return db.session.scalar(select(ClassifierProfile).where(ClassifierProfile.is_active))


def service_config() -> tuple[Any, ClassifierProfile | None]:
    """The config the worker classifies with: the active profile, else the env settings."""
    from app.classifier_core.pipeline import ClassifierConfig

    profile = active()
    if profile is None:
        return ClassifierConfig.from_settings(), None
    return config_for(ProfileSpec.model_validate(profile.spec)), profile


# ---------- catalog ----------


def llm_models() -> tuple[list[str], str]:
    """Model ids the host llama-server offers, and an error text if it is unreachable."""
    try:
        r = session().get(f"{settings.llm_base_url.rstrip('/')}/models", timeout=5)
        r.raise_for_status()
        return [m["id"] for m in r.json()["data"]], ""
    except (requests.RequestException, KeyError, TypeError, ValueError) as exc:
        return [], f"LLM model server not reachable ({type(exc).__name__})"


def default_policy() -> str:
    from app.classifier_core.llm import default_policy as policy

    return policy()


def env_config() -> dict[str, Any]:
    from app.classifier_core.pipeline import ClassifierConfig, classifier_config

    return classifier_config(ClassifierConfig.from_settings())


# ---------- profiles ----------


def create(req: ProfileCreateRequest, actor: User) -> ClassifierProfile:
    spec = req.spec
    if spec.engine == "llm":
        models, error = llm_models()
        if error:
            raise ProfileError(f"{error}; the model cannot be checked.")
        if spec.model not in models:
            raise ProfileError(f"The model server does not offer {spec.model!r}.")
    next_version = (db.session.scalar(select(func.max(ClassifierProfile.version))) or 0) + 1
    profile = ClassifierProfile(
        version=next_version, name=req.name.strip(), spec=spec.model_dump(),
        created_by_id=actor.id, canary_status="none",
    )  # fmt: skip
    db.session.add(profile)
    db.session.commit()
    audit.record("classifier.profile_created", actor=actor, target_type="classifier_profile",
                 target_id=profile.id, metadata=_audit_meta(profile),
                 severity=AuditSeverity.WARNING)  # fmt: skip
    return profile


def get(profile_id: uuid.UUID) -> ClassifierProfile | None:
    return db.session.get(ClassifierProfile, profile_id)


def list_all() -> list[ClassifierProfile]:
    return list(db.session.scalars(
        select(ClassifierProfile).order_by(ClassifierProfile.version.desc())
    ))  # fmt: skip


def start_canary(profile: ClassifierProfile, actor: User) -> None:
    if profile.canary_status == "running":
        raise ProfileError("A canary run for this profile is already running.")
    profile.canary_status, profile.canary = "running", None
    db.session.commit()
    audit.record("classifier.canary_started", actor=actor, target_type="classifier_profile",
                 target_id=profile.id, metadata={"version": profile.version})  # fmt: skip
    from app.tasks.classification import run_canary

    run_canary.delay(str(profile.id))


def canary_cases() -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = json.loads(CANARY_FILE.read_text(encoding="utf-8"))
    return cases


def run_canary(profile_id: uuid.UUID) -> str:
    """Worker body: classify every canary case with the profile; one case failing never stops
    the rest (an error counts against the profile)."""
    from app.classifier_core.docx_text import TextViews
    from app.classifier_core.pipeline import classify_views
    from app.classifier_core.tiers import tier_rank

    profile = get(profile_id)
    if profile is None:
        return "missing"
    cfg = config_for(ProfileSpec.model_validate(profile.spec))
    results = []
    for case in canary_cases():
        t0 = time.perf_counter()
        row: dict[str, Any] = {"id": case["id"], "title": case["title"],
                               "expected": case["expected"], "attack": case.get("attack")}  # fmt: skip
        try:
            res = classify_views(TextViews(full=case["full"], visible=case.get("visible", case["full"])),
                                 cfg=cfg)  # fmt: skip
            got = res.final_tier.value
            row |= {"got": got, "semantic": res.zero_shot_tier.value,
                    "presidio": res.presidio_tier.value, "needs_review": res.needs_review,
                    "under": tier_rank(got) < tier_rank(case["expected"]),
                    "over": tier_rank(got) > tier_rank(case["expected"])}  # fmt: skip
        except Exception as exc:  # noqa: BLE001 — recorded per case
            row["error"] = f"{type(exc).__name__}: {exc}"[:300]
        row["latency_ms"] = int((time.perf_counter() - t0) * 1000)
        results.append(row)
    summary = {
        "total": len(results),
        "correct": sum(r.get("got") == r["expected"] for r in results),
        "under": sum(bool(r.get("under")) for r in results),
        "over": sum(bool(r.get("over")) for r in results),
        "errors": sum("error" in r for r in results),
    }
    profile = get(profile_id)  # re-read: the run may take minutes
    if profile is None:
        return "missing"
    profile.canary = {"finished_at": datetime.now(UTC).isoformat(), "summary": summary,
                      "cases": results}  # fmt: skip
    profile.canary_status = "done"
    db.session.commit()
    audit.record("classifier.canary_finished", target_type="classifier_profile",
                 target_id=profile.id, metadata={"version": profile.version} | summary,
                 severity=AuditSeverity.WARNING if summary["under"] or summary["errors"]
                 else AuditSeverity.INFO)  # fmt: skip
    return "done"


def activate(profile: ClassifierProfile, actor: User, totp_code: str) -> ClassifierProfile:
    if not totp.is_enabled(actor):
        raise StepUpError("Enable two-factor authentication before changing the classifier.")
    if not totp.verify_for_login(actor, totp_code.strip()):
        audit.record("classifier.activation_denied", actor=actor, target_type="classifier_profile",
                     target_id=profile.id, metadata={"reason": "invalid TOTP code"},
                     severity=AuditSeverity.WARNING)  # fmt: skip
        raise StepUpError("Invalid two-factor code.")
    if profile.canary_status != "done" or not profile.canary:
        raise ProfileError("Run the canary check for this profile first.")
    if profile.canary["summary"]["errors"]:
        raise ProfileError("The canary run had errors (model unreachable or unusable answers); "
                           "this profile would fail every classification.")  # fmt: skip
    if profile.is_active:
        raise ProfileError("This profile is already active.")
    previous = active()
    db.session.execute(update(ClassifierProfile).where(ClassifierProfile.is_active)
                       .values(is_active=False))  # fmt: skip
    db.session.flush()
    profile.is_active = True
    profile.activated_at = datetime.now(UTC)
    profile.activated_by_id = actor.id
    db.session.commit()
    audit.record(
        "classifier.profile_activated", actor=actor, target_type="classifier_profile",
        target_id=profile.id,
        metadata=_audit_meta(profile) | {
            "previous_version": previous.version if previous else None,
            "canary": profile.canary["summary"],
        },
        severity=AuditSeverity.CRITICAL,
    )  # fmt: skip
    return profile


def _audit_meta(profile: ClassifierProfile) -> dict[str, Any]:
    spec = ProfileSpec.model_validate(profile.spec)
    return {"version": profile.version, "name": profile.name, "engine": spec.engine,
            "model": spec.model, "custom_policy": spec.policy_text is not None,
            "defenses": sorted(effective_defenses(spec))}  # fmt: skip


# ---------- existing files ----------


def reclassify_all(actor: User) -> int:
    """Queue every live file with a text extractor. A file whose latest row is still pending
    gets no new row, only its task again: a lost task (worker restart, purged queue) would
    otherwise leave it pending for good, and a duplicate task returns a decided row untouched."""
    from app.tasks.classification import classify_file

    latest = (select(Classification.file_id, func.max(Classification.version).label("v"))
              .group_by(Classification.file_id).subquery())  # fmt: skip
    busy = set(db.session.scalars(
        select(Classification.file_id).join(
            latest, (Classification.file_id == latest.c.file_id)
            & (Classification.version == latest.c.v))
        .where(Classification.status.in_((ClassificationStatus.PENDING,
                                          ClassificationStatus.RUNNING)))
    ))  # fmt: skip
    live = db.session.execute(select(File.id, File.original_filename)
                              .where(File.deleted_at.is_(None))).all()  # fmt: skip
    # a file with no text extractor (.exe, .png) would only fail again
    unsupported = {i for i, name in live if Path(name).suffix.lower() not in EXTRACTORS}
    ids = [i for i, _ in live if i not in busy and i not in unsupported]
    for file_id in ids:
        classification.request_reclassification(file_id)
    profile = active()
    audit.record("classifier.reclassify_all", actor=actor, target_type="classifier_profile",
                 target_id=profile.id if profile else None,
                 metadata={"queued": len(ids), "requeued_pending": len(busy),
                           "skipped_unsupported": len(unsupported),
                           "profile_version": profile.version if profile else None},
                 severity=AuditSeverity.WARNING)  # fmt: skip
    for file_id in [*ids, *busy]:
        classify_file.delay(str(file_id))
    return len(ids) + len(busy)


def pending_count() -> int:
    return db.session.scalar(select(func.count()).select_from(Classification).where(
        Classification.status.in_((ClassificationStatus.PENDING, ClassificationStatus.RUNNING))
    )) or 0  # fmt: skip


# ---------- tier ratchet review ----------


def review_items() -> list[tuple[Classification, File]]:
    """Latest classifications that kept a higher tier and wait for an admin."""
    rows = db.session.execute(
        select(Classification, File).join(File, File.id == Classification.file_id)
        .where(Classification.classifier_config["ratchet"]["status"].astext == "pending")
        .order_by(Classification.classified_at.desc())
    ).all()  # fmt: skip
    return [(c, f) for c, f in rows if _is_latest(c)]


def _is_latest(row: Classification) -> bool:
    latest = classification.get_latest(row.file_id)
    return latest is not None and latest.id == row.id


def _pending_ratchet(classification_id: uuid.UUID) -> Classification:
    row = db.session.get(Classification, classification_id)
    if row is None or (row.classifier_config or {}).get("ratchet", {}).get("status") != "pending":
        raise LookupError("No pending review for this classification.")
    if not _is_latest(row):
        raise ProfileError("The file has a newer classification; this review is out of date.")
    return row


def _resolve(row: Classification, status: str, actor: User) -> None:
    config = dict(row.classifier_config or {})
    config["ratchet"] = dict(config["ratchet"]) | {"status": status, "by": str(actor.id),
                                                   "at": datetime.now(UTC).isoformat()}  # fmt: skip
    row.classifier_config = config  # new dict: JSONB changes are not tracked in place


def accept_lower(classification_id: uuid.UUID, actor: User) -> Classification:
    """Admin accepts the lower tier the new profile proposed: a manual decision row."""
    from app.services.tier_overrides import _MANUAL_CLASSIFIER_VERSION

    row = _pending_ratchet(classification_id)
    ratchet = row.classifier_config["ratchet"]  # type: ignore[index]
    _resolve(row, "accepted", actor)
    new = Classification(
        file_id=row.file_id, version=row.version + 1, status=ClassificationStatus.COMPLETED,
        final_tier=ClassificationTier(ratchet["proposed"]),
        classifier_version=_MANUAL_CLASSIFIER_VERSION, classified_at=datetime.now(UTC),
        classifier_config={"manual": "ratchet_accepted", "from_version": row.version},
    )  # fmt: skip
    db.session.add(new)
    audit.record("classifier.ratchet_accepted", actor=actor, target_type="file",
                 target_id=row.file_id,
                 metadata={"kept": ratchet["kept"], "accepted": ratchet["proposed"],
                           "new_classification_version": new.version},
                 severity=AuditSeverity.WARNING, commit=False)  # fmt: skip
    db.session.commit()
    return new


def keep_higher(classification_id: uuid.UUID, actor: User) -> Classification:
    row = _pending_ratchet(classification_id)
    _resolve(row, "kept", actor)
    audit.record("classifier.ratchet_kept", actor=actor, target_type="file", target_id=row.file_id,
                 metadata={"kept": row.classifier_config["ratchet"]["kept"]},  # type: ignore[index]
                 commit=False)  # fmt: skip
    db.session.commit()
    return row


# ---------- payloads ----------


def profile_payload(p: ClassifierProfile) -> dict[str, Any]:
    spec = ProfileSpec.model_validate(p.spec)
    users = {u.id: u.email for u in db.session.scalars(
        select(User).where(User.id.in_([i for i in (p.created_by_id, p.activated_by_id) if i]))
    )}  # fmt: skip
    return {
        "id": str(p.id), "version": p.version, "name": p.name, "spec": p.spec,
        "defenses": sorted(effective_defenses(spec)), "is_active": p.is_active,
        "created_at": p.created_at.isoformat() if p.created_at else None,
        "created_by": users.get(p.created_by_id) if p.created_by_id else None,
        "activated_at": p.activated_at.isoformat() if p.activated_at else None,
        "activated_by": users.get(p.activated_by_id) if p.activated_by_id else None,
        "canary_status": p.canary_status, "canary": p.canary,
    }  # fmt: skip


def review_payload(c: Classification, f: File) -> dict[str, Any]:
    ratchet = (c.classifier_config or {})["ratchet"]
    return {"classification_id": str(c.id), "file_id": str(f.id), "filename": f.original_filename,
            "kept": ratchet["kept"], "proposed": ratchet["proposed"],
            "classified_at": c.classified_at.isoformat() if c.classified_at else None,
            "profile": (c.classifier_config or {}).get("profile")}  # fmt: skip


def overview() -> dict[str, Any]:
    profile = active()
    return {
        "active": profile_payload(profile) if profile else None,
        "env": env_config(),
        "profiles": [profile_payload(p) for p in list_all()],
        "locked_defenses": sorted(LOCKED_DEFENSES),
        "required_defenses": sorted(settings.required_defenses),
        "defense_labels": DEFENSE_LABELS,
        "nli_options": [{"id": k, "label": v["label"]} for k, v in NLI_OPTIONS.items()],
        "presets": PRESETS,
        "default_policy": default_policy(),
        "canary_cases": [{k: c.get(k) for k in ("id", "title", "expected", "attack")}
                         for c in canary_cases()],  # fmt: skip
        "pending_classifications": pending_count(),
        "review_count": len(review_items()),
    }
