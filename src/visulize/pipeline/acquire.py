"""Video acquisition: download and transcribe."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import logging
from pathlib import Path

from visulize.process_registry import tracked_subprocess

logger = logging.getLogger("visulize.acquire")

# YouTube auth: set YTDLP_COOKIES to a Netscape cookie file path
_COOKIES_PATH = os.environ.get("YTDLP_COOKIES", "")


# YouTube needs a JS runtime for its signature/n challenges (yt-dlp EJS); yt-dlp only
# enables deno by default.  VISULIZE_YTDLP_JS_RUNTIMES overrides (e.g. "node" or "deno,node").
_JS_RUNTIME_CANDIDATES = ("deno", "node", "bun")


def _ytdlp_js_runtimes() -> str | None:
    configured = os.environ.get("VISULIZE_YTDLP_JS_RUNTIMES", "").strip()
    if configured:
        return configured
    return next((name for name in _JS_RUNTIME_CANDIDATES if shutil.which(name)), None)


def _ytdlp_auth_args() -> list[str]:
    """Return yt-dlp flags shared by every call: cookies and the JS runtime."""
    args: list[str] = []
    if _COOKIES_PATH and Path(_COOKIES_PATH).is_file():
        args += ["--cookies", _COOKIES_PATH]
    runtimes = _ytdlp_js_runtimes()
    if runtimes:
        args += ["--js-runtimes", runtimes]
    return args


def _ytdlp_failure(exc: subprocess.CalledProcessError, what: str, source: str) -> RuntimeError:
    """Turn a yt-dlp failure into an error that carries yt-dlp's own last error line."""
    lines = [ln for ln in (exc.stderr or "").splitlines() if ln.strip()]
    errors = [ln for ln in lines if ln.startswith("ERROR")]
    detail = (errors or lines or [f"exit status {exc.returncode}"])[-1]
    return RuntimeError(f"{what} failed for {source}: {detail}")


def extract_video_id(source: str) -> str | None:
    """Extract a stable video ID from *source*.

    For YouTube URLs, returns the 11-character video ID.
    For other URLs, returns a short hash of the URL.
    For local files, returns None (not shareable).
    """
    if not source.startswith("http"):
        return None
    # YouTube patterns: /watch?v=ID, /live/ID, youtu.be/ID, /embed/ID, /shorts/ID
    match = re.search(
        r"(?:v=|/v/|/embed/|/live/|/shorts/|youtu\.be/)([a-zA-Z0-9_-]{11})", source
    )
    if match:
        return match.group(1)
    # Non-YouTube URL — use a short hash for dedup
    return hashlib.sha256(source.encode()).hexdigest()[:16]


def download_video(source: str, output_dir: Path) -> dict:
    """Download video via yt-dlp or reference local file."""
    output_dir.mkdir(parents=True, exist_ok=True)
    is_url = source.startswith("http")

    if is_url:
        cmd = [
            "yt-dlp",
            *_ytdlp_auth_args(),
            "--format", "bv*[vcodec^=avc1]+ba[ext=m4a]/b[ext=mp4]/b",
            "--write-subs", "--write-auto-subs", "--sub-lang", "en",
            "--write-info-json", "--write-thumbnail",
            "--merge-output-format", "mp4",
            "-o", str(output_dir / "%(id)s.%(ext)s"),
            source,
        ]
        logger.info("Downloading: %s", source)
        try:
            tracked_subprocess(cmd, check=True, capture_output=True, text=True, timeout=7200)
        except subprocess.CalledProcessError as exc:
            raise _ytdlp_failure(exc, "Download", source) from exc
        except subprocess.TimeoutExpired:
            logger.error("yt-dlp download timed out after 7200s for %s", source)
            raise RuntimeError(f"Download timed out after 7200s: {source}")
        info_files = list(output_dir.glob("*.info.json"))
        if info_files:
            return json.loads(info_files[0].read_text())
        return {"id": "unknown", "title": "Unknown"}
    else:
        local_path = Path(source)
        return {"id": local_path.stem, "title": local_path.stem, "local_path": str(local_path)}


def download_lowres(source: str, output_dir: Path) -> dict:
    """Download a low-resolution copy for fast scene pre-scanning."""
    output_dir.mkdir(parents=True, exist_ok=True)
    is_url = source.startswith("http")

    if not is_url:
        # Local file — just return it, no low-res needed
        local_path = Path(source)
        return {"id": local_path.stem, "title": local_path.stem, "local_path": str(local_path)}

    for attempt, fmt in enumerate(LOWRES_FORMATS, start=1):
        cmd = [
            "yt-dlp",
            *_ytdlp_auth_args(),
            "--format", fmt,
            "--write-info-json",
            "--merge-output-format", "mp4",
            "-o", str(output_dir / "%(id)s_lowres.%(ext)s"),
            source,
        ]
        logger.info("Downloading low-res for pre-scan (attempt %d, format %s): %s", attempt, fmt, source)
        try:
            tracked_subprocess(cmd, check=True, capture_output=True, text=True, timeout=3600)
        except subprocess.CalledProcessError as exc:
            raise _ytdlp_failure(exc, "Low-res download", source) from exc
        except subprocess.TimeoutExpired:
            logger.error("yt-dlp low-res download timed out after 3600s for %s", source)
            raise RuntimeError(f"Low-res download timed out after 3600s: {source}")
        info_files = list(output_dir.glob("*.info.json"))
        info = json.loads(info_files[0].read_text()) if info_files else {"id": "unknown", "title": "Unknown"}
        problem = _truncation_problem(output_dir, info)
        if problem is None:
            return info
        logger.warning("Low-res download looks truncated (%s): %s", problem, source)
        for stale in output_dir.iterdir():  # start the retry from an empty directory
            stale.unlink()
    raise RuntimeError(
        f"Low-res download truncated after {LOWRES_DOWNLOAD_ATTEMPTS} attempts for {source}: {problem}")


# One attempt per selector. YouTube's progressive format 18 (the only file with both picture and
# sound, so what "worst" picks) can stop at the same byte on every fetch (seen: 840171 of ~120 MB
# on a video with dubbed audio tracks), so the retry asks for separate DASH streams instead.
# "bv" (video-only), not "bv*": "bv*" admits format 18 again. "ba" ranks the original-language
# track first on videos with dubbed audio.
LOWRES_FORMATS = (
    "worst[ext=mp4]/worst",
    "bv[height<=360][vcodec^=avc1]+ba[ext=m4a]/bv[height<=360]+ba/b",
)
LOWRES_DOWNLOAD_ATTEMPTS = len(LOWRES_FORMATS)
# A file below this fraction of the size its format implies is treated as truncated.
MIN_EXPECTED_SIZE_RATIO = 0.25


def _expected_bytes(info: dict) -> float | None:
    """Size the chosen format should have, from yt-dlp's info (exact, approximate, or bitrate x duration)."""
    for key in ("filesize", "filesize_approx"):
        if info.get(key):
            return float(info[key])
    tbr, duration = info.get("tbr"), info.get("duration")
    if tbr and duration:
        return float(tbr) * 1000 / 8 * float(duration)
    return None


def _truncation_problem(output_dir: Path, info: dict) -> str | None:
    """Describe why the downloaded video looks truncated, or None if it looks complete.

    yt-dlp can exit 0 with a fraction of the stream (seen: 840 KB of a 33-minute
    360p video), which later yields an empty transcript instead of an error.
    """
    videos = [p for p in output_dir.iterdir() if p.suffix in (".mp4", ".webm", ".mkv")]
    if not videos:
        return "no video file"
    size = max(p.stat().st_size for p in videos)
    expected = _expected_bytes(info)
    if expected and size < MIN_EXPECTED_SIZE_RATIO * expected:
        return f"{size} bytes, expected about {int(expected)}"
    return None


def download_chunk(
    source: str,
    chunk_index: int,
    start: float,
    end: float,
    output_dir: Path,
) -> Path | None:
    """Download a time-range chunk of a video.

    Tries three methods in order:
    1. yt-dlp --download-sections (for YouTube URLs)
    2. FFmpeg with stream URL from yt-dlp --get-url (for YouTube URLs)
    3. FFmpeg -ss/-to on local file or direct URL

    Returns path to chunk file, or None if all methods fail.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    chunk_name = f"chunk_{chunk_index:03d}.mp4"
    chunk_path = output_dir / chunk_name
    is_url = source.startswith("http")

    if is_url:
        # Method 1: yt-dlp --download-sections
        try:
            section_spec = f"*{start}-{end}"
            cmd = [
                "yt-dlp",
                *_ytdlp_auth_args(),
                "--download-sections", section_spec,
                "--format", "bv*[vcodec^=avc1]+ba[ext=m4a]/b[ext=mp4]/b",
                "--merge-output-format", "mp4",
                "-o", str(chunk_path),
                source,
            ]
            logger.info(
                "Chunk %d: trying yt-dlp --download-sections (%.0f-%.0f)",
                chunk_index, start, end,
            )
            tracked_subprocess(cmd, check=True, capture_output=True, text=True, timeout=1800)
            if chunk_path.exists():
                return chunk_path
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError):
            logger.info(
                "Chunk %d: yt-dlp --download-sections failed, trying FFmpeg fallback",
                chunk_index,
            )

        # Method 2: yt-dlp --get-url + FFmpeg range
        try:
            url_cmd = [
                "yt-dlp",
                *_ytdlp_auth_args(),
                "--get-url",
                "--format", "bv*[vcodec^=avc1]+ba[ext=m4a]/b[ext=mp4]/b",
                source,
            ]
            url_result = tracked_subprocess(
                url_cmd, check=True, capture_output=True, text=True, timeout=60,
            )
            stream_url = url_result.stdout.strip().split("\n")[0]
            source = stream_url  # fall through to FFmpeg method
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            logger.warning(
                "Chunk %d: yt-dlp --get-url failed, cannot extract stream URL",
                chunk_index,
            )
            return None

    # Method 3 (or fallback): FFmpeg direct range
    try:
        cmd = [
            "ffmpeg", "-y",
            "-ss", str(start),
            "-to", str(end),
            "-i", source,
            "-c", "copy",
            str(chunk_path),
        ]
        logger.info("Chunk %d: FFmpeg range download (%.0f-%.0f)", chunk_index, start, end)
        tracked_subprocess(cmd, check=True, capture_output=True, text=True, timeout=1800)
        if chunk_path.exists():
            return chunk_path
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        logger.warning("Chunk %d: FFmpeg range download failed", chunk_index)

    return None


def parse_vtt(vtt_path: Path) -> list[dict]:
    """Parse a WebVTT subtitle file into segments."""
    content = vtt_path.read_text(encoding="utf-8")
    segments = []
    time_pattern = re.compile(
        r"(\d{2}):(\d{2}):(\d{2})\.(\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})\.(\d{3})"
    )
    lines = content.split("\n")
    i = 0
    while i < len(lines):
        match = time_pattern.match(lines[i].strip())
        if match:
            h1, m1, s1, ms1, h2, m2, s2, ms2 = match.groups()
            start = int(h1) * 3600 + int(m1) * 60 + int(s1) + int(ms1) / 1000
            end = int(h2) * 3600 + int(m2) * 60 + int(s2) + int(ms2) / 1000
            i += 1
            text_lines = []
            while i < len(lines) and lines[i].strip():
                text_lines.append(lines[i].strip())
                i += 1
            text = " ".join(text_lines)
            if text:
                segments.append({"start": start, "end": end, "text": text})
        else:
            i += 1
    return segments


def transcribe_local(video_path: Path, model_size: str = "base") -> dict:
    """Transcribe video audio using faster-whisper (local)."""
    from faster_whisper import WhisperModel
    import ctranslate2
    try:
        cuda_ok = bool(ctranslate2.get_supported_compute_types("cuda")) if hasattr(ctranslate2, "get_supported_compute_types") else False
    except Exception:
        cuda_ok = False
    device = "cuda" if cuda_ok else "cpu"
    compute = "float16" if cuda_ok else "int8"
    logger.info("Transcribing with whisper model=%s device=%s: %s", model_size, device, video_path)
    model = WhisperModel(model_size, device=device, compute_type=compute)
    segments_iter, info = model.transcribe(str(video_path), word_timestamps=True)
    segments = []
    for seg in segments_iter:
        segments.append({
            "start": seg.start, "end": seg.end, "text": seg.text.strip(),
            "words": [{"word": w.word, "start": w.start, "end": w.end} for w in (seg.words or [])],
        })
    return {"language": info.language, "segments": segments}


def get_transcript(video_dir: Path, video_path: Path, whisper_model: str = "base") -> dict:
    """Get transcript -- prefer existing subtitles, fall back to whisper."""
    for ext in ("*.vtt", "*.srt"):
        sub_files = list(video_dir.glob(ext))
        if sub_files:
            logger.info("Using existing subtitles: %s", sub_files[0])
            segments = parse_vtt(sub_files[0])
            return {"language": "en", "segments": segments, "source": "subtitles"}
    return transcribe_local(video_path, model_size=whisper_model)
