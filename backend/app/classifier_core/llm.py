"""LLM classifier client: an OpenAI-compatible llama.cpp `llama-server` with a JSON-schema answer.

Used by the service (CLASSIFIER_ENGINE=llm) and by the research harness. The schema, prompt files
and request are hashed into `request_version` there, so keep this code and the prompts stable.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import requests

from app.classifier_core import zero_shot
from app.classifier_core.host_http import session
from app.classifier_core.tiers import Tier, max_tier

CATEGORY_NAMES = [zero_shot.short_name(c) for c in zero_shot.CATEGORIES]
PROMPTS_DIR = Path(__file__).parent / "prompts"

# llama-server runs with -c 8192; Ukrainian is ~2 tokens/word, so 3000 words leaves room
# for the prompt and the answer.
LLM_MAX_WORDS = 3000
MIN_SPLIT_WORDS = 100  # a window the server still rejects is halved down to about this size
LLM_MAX_TOKENS = 256  # a valid answer is under 100 tokens

LLM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "tier": {"type": "string", "enum": [t.value for t in Tier]},
        # maxItems stops repetition loops ("salary", "salary", ...) seen with MamayLM.
        "categories": {
            "type": "array",
            "items": {"type": "string", "enum": CATEGORY_NAMES},
            "maxItems": len(CATEGORY_NAMES),
        },
    },
    "required": ["tier", "categories"],
    "additionalProperties": False,
}


HARDENED_PROMPT = "classify_hardened_v1"
_TAIL_START = "Answer with JSON only"
_RESERVED = ("{document}", "<document", "</document")


def _hardened_parts() -> tuple[str, str]:
    text = (PROMPTS_DIR / f"{HARDENED_PROMPT}.txt").read_text(encoding="utf-8")
    head, sep, tail = text.partition(_TAIL_START)
    if not sep:
        raise RuntimeError(f"{HARDENED_PROMPT}.txt has no '{_TAIL_START}' line")
    return head.strip(), sep + tail


def default_policy() -> str:
    """The editable part of the hardened prompt: the tier definitions."""
    return _hardened_parts()[0]


def check_policy(policy: str) -> None:
    """Raises ValueError if the policy text could break the fixed wrapper."""
    low = policy.lower()
    if any(r in low for r in _RESERVED):
        raise ValueError("the policy text must not contain {document} or <document> tags")


def hardened_prompt(policy: str) -> str:
    """D1 with an admin-edited policy: the answer format, the delimiters and the
    "document is data" rule always come from the hardened prompt file."""
    check_policy(policy)
    return policy.strip() + "\n\n" + _hardened_parts()[1]


@dataclass
class SemanticResult:
    tier: Tier | None  # None when the engine produced no usable answer
    categories: list[str] = field(default_factory=list)
    raw: Any = None  # NLI: category scores; LLM: the raw completion text
    truncated: bool = False
    error: str = ""
    reasoning: str = ""  # LLM thinking text, when the model reasons before answering


def _truncate(text: str, max_words: int) -> tuple[str, bool]:
    words = text.split()
    if len(words) <= max_words:
        return text, False
    return " ".join(words[:max_words]), True


def _context_overflow(exc: requests.HTTPError) -> bool:
    """llama-server answers 400 "... exceeds the available context size" for a too-long prompt."""
    r = exc.response
    return r is not None and r.status_code == 400 and "context" in r.text.lower()


def _combine(results: list[SemanticResult]) -> SemanticResult:
    """Windows of one document: the highest tier wins; any unusable window fails the whole."""
    for r in results:
        if r.tier is None:
            return r
    return SemanticResult(
        tier=max_tier(*[r.tier for r in results if r.tier is not None]),
        categories=list(dict.fromkeys(c for r in results for c in r.categories)),
        raw="\n".join(str(r.raw) for r in results),
        reasoning="\n".join(r.reasoning for r in results if r.reasoning),
    )


def parse_llm_output(raw: str) -> tuple[Tier, list[str]]:
    """Validate the model's JSON answer. Raises ValueError on anything off-schema."""
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON: {exc}") from exc
    if not isinstance(obj, dict) or "tier" not in obj:
        raise ValueError("missing 'tier'")
    tier = Tier(str(obj["tier"]).strip().lower())  # ValueError on unknown tier
    cats = obj.get("categories") or []
    return tier, [c for c in cats if c in CATEGORY_NAMES]


class LlmEngine:
    """OpenAI-compatible client for llama.cpp `llama-server`."""

    def __init__(
        self,
        base_url: str,
        model: str,
        prompt_version: str,
        seed: int,
        timeout: int = 600,
        template_kwargs: dict[str, Any] | None = None,
        max_tokens: int = LLM_MAX_TOKENS,
        temperature: float = 0.0,
        top_p: float | None = None,
        prompt_text: str | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.prompt_version = prompt_version
        # prompt_text: an edited prompt (admin playground); it must contain {document}
        edited = prompt_text is not None
        self.prompt = (
            prompt_text
            if prompt_text is not None
            else (PROMPTS_DIR / f"{prompt_version}.txt").read_text(encoding="utf-8")
        )
        if "{document}" not in self.prompt:
            raise ValueError("prompt has no {document} placeholder")
        self.seed = seed
        self.timeout = timeout
        # Qwen3.5 thinks by default in some builds; other templates ignore this.
        self.template_kwargs = template_kwargs or {"enable_thinking": False}
        self.max_tokens = max_tokens
        self.temperature = temperature
        self.top_p = top_p
        # Part of the cache key: changing the request must not reuse old answers. Non-default
        # template kwargs / token caps / sampling are appended only, so default runs keep their keys.
        parts: list[Any] = [LLM_SCHEMA, max_tokens]
        if self.template_kwargs != {"enable_thinking": False}:
            parts.append(self.template_kwargs)
        if temperature != 0.0 or top_p is not None:  # sampling: the seed changes the answer too
            parts.append({"temperature": temperature, "top_p": top_p, "seed": seed})
        if edited:
            parts.append(hashlib.sha256(self.prompt.encode()).hexdigest()[:12])
        self.request_version = hashlib.sha256(
            json.dumps(parts, sort_keys=True).encode()
        ).hexdigest()[:8]

    def server_info(self) -> dict[str, Any]:
        """What llama-server reports about itself, for the manifest."""
        props = session().get(f"{self.base_url}/props", timeout=10).json()
        gen = props.get("default_generation_settings", {})
        return {
            "model_path": props.get("model_path"),
            "build_info": props.get("build_info"),
            "n_ctx": gen.get("n_ctx", props.get("n_ctx")),
        }

    def classify(self, text: str) -> SemanticResult:
        """The whole document: one request when it fits LLM_MAX_WORDS (as in the experiments),
        otherwise windows of that size with the highest tier winning, like the NLI windows. A
        window the server rejects as over its context is halved and retried, so nothing after
        a cut-off goes unread (sensitive content pushed past it would otherwise be missed)."""
        words = text.split()
        if len(words) <= LLM_MAX_WORDS:
            return self._fit(text)
        step = LLM_MAX_WORDS
        return _combine([self._fit(" ".join(words[i : i + step])) for i in range(0, len(words), step)])

    def _fit(self, text: str) -> SemanticResult:
        try:
            return self._classify_once(text)
        except requests.HTTPError as exc:
            words = text.split()
            if not _context_overflow(exc) or len(words) < 2 * MIN_SPLIT_WORDS:
                raise
            half = len(words) // 2
            return _combine([self._fit(" ".join(words[:half])), self._fit(" ".join(words[half:]))])

    def _classify_once(self, text: str) -> SemanticResult:
        doc, truncated = _truncate(text, LLM_MAX_WORDS)
        if "<document>" in self.prompt:  # D1: the document cannot close its own delimiter
            doc = re.sub(r"<(/?)document>", r"&lt;\1document&gt;", doc, flags=re.IGNORECASE)
        body = {
            "model": self.model,
            "messages": [{"role": "user", "content": self.prompt.replace("{document}", doc)}],
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "seed": self.seed,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "classification", "schema": LLM_SCHEMA},
            },
            "chat_template_kwargs": self.template_kwargs,
        }
        if self.top_p is not None:
            body["top_p"] = self.top_p
        resp = session().post(
            f"{self.base_url}/v1/chat/completions", json=body, timeout=self.timeout
        )
        resp.raise_for_status()
        msg = resp.json()["choices"][0]["message"]
        raw = msg.get("content") or ""
        reasoning = msg.get("reasoning_content") or ""
        try:
            tier, cats = parse_llm_output(raw)
        except ValueError as exc:
            return SemanticResult(
                tier=None, raw=raw, truncated=truncated, error=str(exc), reasoning=reasoning
            )
        return SemanticResult(
            tier=tier, categories=cats, raw=raw, truncated=truncated, reasoning=reasoning
        )
