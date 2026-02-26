"""FFmpeg keyframe extraction."""

from __future__ import annotations

import subprocess
import logging
from pathlib import Path

logger = logging.getLogger("visulize.extract")


def extract_keyframes(video_path, section, output_dir, max_frames=3):
    output_dir.mkdir(parents=True, exist_ok=True)
    start = section["start"]
    end = section["end"]
    duration = end - start
    interval = duration / (max_frames + 1)
    frames = []
    for i in range(max_frames):
        timestamp = start + interval * (i + 1)
        out_path = output_dir / f"frame_{i:03d}.png"
        subprocess.run(
            ["ffmpeg", "-y", "-ss", f"{timestamp:.3f}", "-i", str(video_path),
             "-frames:v", "1", "-q:v", "2", str(out_path)],
            capture_output=True, check=True,
        )
        frames.append({"path": str(out_path), "timestamp": round(timestamp, 2)})
        logger.info("Extracted frame %d at %.1fs -> %s", i, timestamp, out_path)
    return frames
