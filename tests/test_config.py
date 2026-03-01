"""Tests for pipeline configuration resolution."""

import os
import pytest
from visulize.config import resolve_options, DEFAULTS, PRESETS


class TestResolveOptions:
    def test_defaults_when_no_overrides(self):
        opts = resolve_options()
        assert opts["chunk_seconds"] == DEFAULTS["chunk_seconds"]
        assert opts["max_frames"] == DEFAULTS["max_frames"]
        assert opts["whisper_model"] == DEFAULTS["whisper_model"]

    def test_explicit_options_override_defaults(self):
        opts = resolve_options(options={"chunk_seconds": 120, "max_frames": 15})
        assert opts["chunk_seconds"] == 120
        assert opts["max_frames"] == 15
        assert opts["whisper_model"] == DEFAULTS["whisper_model"]

    def test_preset_overrides_defaults(self):
        opts = resolve_options(preset="fast")
        assert opts["chunk_seconds"] == 900
        assert opts["max_frames"] == 5

    def test_preset_detailed(self):
        opts = resolve_options(preset="detailed")
        assert opts["chunk_seconds"] == 240
        assert opts["max_frames"] == 12

    def test_preset_ultra(self):
        opts = resolve_options(preset="ultra")
        assert opts["chunk_seconds"] == 120
        assert opts["max_frames"] == 15

    def test_preset_default_uses_env_defaults(self):
        opts = resolve_options(preset="default")
        assert opts["chunk_seconds"] == DEFAULTS["chunk_seconds"]
        assert opts["max_frames"] == DEFAULTS["max_frames"]

    def test_explicit_options_override_preset(self):
        opts = resolve_options(options={"max_frames": 20}, preset="fast")
        assert opts["chunk_seconds"] == 900  # from preset
        assert opts["max_frames"] == 20  # explicit wins

    def test_unknown_preset_raises(self):
        with pytest.raises(ValueError, match="Unknown preset"):
            resolve_options(preset="nonexistent")

    def test_env_overrides_defaults(self, monkeypatch):
        monkeypatch.setenv("VISULIZE_CHUNK_SECONDS", "300")
        monkeypatch.setenv("VISULIZE_MAX_FRAMES", "8")
        opts = resolve_options()
        assert opts["chunk_seconds"] == 300.0
        assert opts["max_frames"] == 8

    def test_env_whisper_model(self, monkeypatch):
        monkeypatch.setenv("VISULIZE_WHISPER_MODEL", "large")
        opts = resolve_options()
        assert opts["whisper_model"] == "large"

    def test_preset_overrides_env(self, monkeypatch):
        monkeypatch.setenv("VISULIZE_CHUNK_SECONDS", "300")
        opts = resolve_options(preset="ultra")
        assert opts["chunk_seconds"] == 120  # preset wins over env

    def test_explicit_overrides_env(self, monkeypatch):
        monkeypatch.setenv("VISULIZE_MAX_FRAMES", "8")
        opts = resolve_options(options={"max_frames": 25})
        assert opts["max_frames"] == 25  # explicit wins

    def test_full_resolution_order(self, monkeypatch):
        """Explicit > preset > env > defaults."""
        monkeypatch.setenv("VISULIZE_CHUNK_SECONDS", "300")
        monkeypatch.setenv("VISULIZE_MAX_FRAMES", "8")
        opts = resolve_options(
            options={"max_frames": 25},
            preset="ultra",  # chunk_seconds=120
        )
        assert opts["chunk_seconds"] == 120  # preset (no explicit override)
        assert opts["max_frames"] == 25  # explicit wins over preset+env
        assert opts["whisper_model"] == DEFAULTS["whisper_model"]  # default

    def test_extra_options_pass_through(self):
        opts = resolve_options(options={"streaming": True, "scene_threshold": 27.0})
        assert opts["streaming"] is True
        assert opts["scene_threshold"] == 27.0
        assert opts["chunk_seconds"] == DEFAULTS["chunk_seconds"]

    def test_invalid_env_value_ignored(self, monkeypatch):
        monkeypatch.setenv("VISULIZE_MAX_FRAMES", "not_a_number")
        opts = resolve_options()
        assert opts["max_frames"] == DEFAULTS["max_frames"]
