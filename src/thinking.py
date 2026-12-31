from typing import Optional
from google.genai import types

VALID_THINKING_LEVELS = ("minimal", "low", "medium", "high")
_DOWNGRADE_ORDER = {
    "high": "medium",
    "medium": "low",
    "low": "minimal",
}


def normalize_thinking_level(raw: Optional[str], default: str = "high") -> str:
    """Normalizes a thinking level string to a valid Gemini thinking level."""
    value = (raw or "").strip().lower()
    if value in VALID_THINKING_LEVELS:
        return value
    return default


def downgrade_thinking_level(level: Optional[str]) -> Optional[str]:
    """Returns the next lower Gemini thinking level, or None if already at minimum."""
    if not level:
        return None
    return _DOWNGRADE_ORDER.get(level.strip().lower())


def build_thinking_config(level: Optional[str]) -> Optional[types.ThinkingConfig]:
    """Builds a types.ThinkingConfig using Gemini 3.8+/4 thinking_level, or None if disabled."""
    if not level:
        return None
    clean = level.strip().lower()
    if clean not in VALID_THINKING_LEVELS:
        return None
    return types.ThinkingConfig(thinking_level=clean)
