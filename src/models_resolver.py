import logging
import re
from typing import Optional, List
from google import genai

logger = logging.getLogger("tommi.models")

_CACHED_RESOLVED_MODELS: Optional[List[str]] = None

MAX_CANDIDATE_MODELS = 3
FAST_CODENAME_PRIORITY = [
    "gemini-helium",
]
FLASH_MODEL_PATTERN = re.compile(r"^gemini-(\d+(?:\.\d+)*)-(?:flash|hydrogen)$")
DEPRECATED_MODELS = {"gemini-2.5-flash"}


def clear_model_cache() -> None:
    """Clears the cached list of resolved candidate models."""
    global _CACHED_RESOLVED_MODELS
    _CACHED_RESOLVED_MODELS = None


def _parse_flash_version(model_name: str) -> Optional[tuple]:
    """Extract numeric version tuple from 'gemini-X.X-flash' or 'gemini-X.X-hydrogen' model name, or None if not matching."""
    match = FLASH_MODEL_PATTERN.match(model_name)
    if match:
        try:
            parts = [int(x) for x in match.group(1).split(".")]
            if len(parts) == 1:
                parts.append(0)
            return tuple(parts)
        except ValueError:
            return None
    return None


def resolve_candidate_models(client: genai.Client, configured_model: Optional[str] = "auto") -> List[str]:
    """
    Resolves a prioritized list of Gemini models to try.
    If a specific model name is provided, returns [configured_model].
    If 'auto' (or empty) is provided, queries the Gemini API for prioritized fast
    codename models (e.g. Helium) followed by the newest numbered Hydrogen/Flash
    models up to MAX_CANDIDATE_MODELS (filtering out deprecated models <= 2.0).
    """
    global _CACHED_RESOLVED_MODELS

    if configured_model and configured_model.strip().lower() != "auto":
        return [configured_model.strip()]

    if _CACHED_RESOLVED_MODELS:
        return _CACHED_RESOLVED_MODELS

    logger.info("Discovering available Gemini Helium/Hydrogen/Flash models via API...")
    available_names = set()
    numbered_candidates: dict[str, tuple] = {}

    models_pager = client.models.list(config={"page_size": 100})
    for model in models_pager:
        name = getattr(model, "name", "")
        if name.startswith("models/"):
            name = name[7:]

        if not name or name in DEPRECATED_MODELS:
            continue

        available_names.add(name)

        ver = _parse_flash_version(name)
        if ver is not None and ver > (2, 0):
            numbered_candidates[name] = ver

    prioritized_models = [
        name for name in FAST_CODENAME_PRIORITY if name in available_names
    ]
    sorted_numbered = sorted(
        (name for name in numbered_candidates if name not in prioritized_models),
        key=lambda m: numbered_candidates[m],
        reverse=True,
    )
    top_candidates = (prioritized_models + sorted_numbered)[:MAX_CANDIDATE_MODELS]

    if not top_candidates:
        raise ValueError("No supported fast Gemini models (Helium, Hydrogen, or Flash > 2.0) found from Gemini API model list.")

    logger.info(f"Discovered standard Helium/Hydrogen/Flash model(s) via API; selected candidates: {top_candidates}")
    _CACHED_RESOLVED_MODELS = top_candidates
    return _CACHED_RESOLVED_MODELS


def resolve_model_name(client: genai.Client, configured_model: Optional[str] = "auto") -> str:
    candidates = resolve_candidate_models(client, configured_model)
    return candidates[0]
