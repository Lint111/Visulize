"""Pipeline configuration — environment variables, presets, and option resolution.

Resolution order (highest priority wins):
    1. Explicit ``options`` dict passed to ``submit_video``
    2. Preset values (if ``preset=`` specified)
    3. Environment variables
    4. Hardcoded defaults
"""

from __future__ import annotations

import json as _json
import os

# ---------------------------------------------------------------------------
# Hardcoded defaults (lowest priority)
# ---------------------------------------------------------------------------

DEFAULTS: dict[str, int | float | str] = {
    "chunk_seconds": 240,
    "max_frames": 10,
    "whisper_model": "base",
}

# ---------------------------------------------------------------------------
# Named presets — merged on top of env/defaults when preset= is specified
# ---------------------------------------------------------------------------

PRESETS: dict[str, dict] = {
    "fast": {
        "chunk_seconds": 900, "max_frames": 5, "whisper_model": "tiny", "scene_threshold": 35.0,
        "max_variants_per_section": 4,
        "models": {"analyze_variant": "sonnet", "summarize_transcript": "sonnet"},
        "skip_stages": ["analyze_node_graph", "extract_code_blocks", "extract_equations"],
    },
    "default": {},
    "detailed": {"chunk_seconds": 240, "max_frames": 12},
    "ultra": {"chunk_seconds": 120, "max_frames": 15},
}

# ---------------------------------------------------------------------------
# Environment variable mapping
# ---------------------------------------------------------------------------

def _parse_json(val: str) -> dict:
    return _json.loads(val)


def _parse_csv(val: str) -> list[str]:
    return [s.strip() for s in val.split(",") if s.strip()]


_ENV_MAP: dict[str, tuple[str, type]] = {
    "VISULIZE_CHUNK_SECONDS": ("chunk_seconds", float),
    "VISULIZE_MAX_FRAMES": ("max_frames", int),
    "VISULIZE_WHISPER_MODEL": ("whisper_model", str),
    "VISULIZE_MAX_VARIANTS_PER_SECTION": ("max_variants_per_section", int),
    "VISULIZE_MODELS": ("models", _parse_json),
    "VISULIZE_SKIP_STAGES": ("skip_stages", _parse_csv),
}


def _read_env() -> dict:
    """Read pipeline config from environment variables."""
    result: dict = {}
    for env_key, (opt_key, cast) in _ENV_MAP.items():
        raw = os.environ.get(env_key)
        if raw is not None:
            try:
                result[opt_key] = cast(raw)
            except (ValueError, TypeError):
                pass
    return result


def resolve_options(
    options: dict | None = None,
    preset: str | None = None,
) -> dict:
    """Merge config layers into a single options dict.

    Resolution order (highest priority wins):
        1. Explicit *options*
        2. Preset values
        3. Environment variables
        4. Hardcoded defaults
    """
    merged = dict(DEFAULTS)
    merged.update(_read_env())

    if preset is not None:
        preset_vals = PRESETS.get(preset)
        if preset_vals is None:
            raise ValueError(
                f"Unknown preset {preset!r}. "
                f"Available: {', '.join(sorted(PRESETS))}"
            )
        merged.update(preset_vals)

    if options:
        merged.update(options)

    return merged
