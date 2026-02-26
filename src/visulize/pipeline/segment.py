"""Scene detection and transcript alignment into sections."""

from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger("visulize.segment")


def detect_scenes(video_path: Path, threshold: float = 27.0) -> list[tuple[float, float]]:
    from scenedetect import open_video, SceneManager
    from scenedetect.detectors import ContentDetector
    logger.info("Detecting scenes in %s (threshold=%.1f)", video_path, threshold)
    video = open_video(str(video_path))
    sm = SceneManager()
    sm.add_detector(ContentDetector(threshold=threshold))
    sm.detect_scenes(video)
    return [(s[0].get_seconds(), s[1].get_seconds()) for s in sm.get_scene_list()]


def build_sections(scenes, transcript, min_section_sec=15.0):
    if not scenes:
        return []
    sections = []
    for i, (start, end) in enumerate(scenes):
        text_chunks = [seg for seg in transcript.get("segments", []) if seg["end"] > start and seg["start"] < end]
        transcript_text = " ".join(c["text"].strip() for c in text_chunks)
        sections.append({"index": i, "start": start, "end": end, "duration": end - start, "transcript": transcript_text})
    merged = []
    for s in sections:
        if merged and s["duration"] < min_section_sec:
            merged[-1]["end"] = s["end"]
            merged[-1]["duration"] = merged[-1]["end"] - merged[-1]["start"]
            if s["transcript"]:
                merged[-1]["transcript"] += " " + s["transcript"]
        else:
            merged.append(s)
    for i, s in enumerate(merged):
        s["index"] = i
        s["dir_name"] = f"{i:03d}"
        s["timestamp_range"] = [s["start"], s["end"]]
    return merged
