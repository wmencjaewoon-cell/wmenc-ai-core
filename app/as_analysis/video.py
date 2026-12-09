"""Extract ordered, bounded video frames for Ollama's image interface."""

import json
import math
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from app.errors import ApiError

MAX_VIDEO_SECONDS = 60
MAX_IMAGE_PIXELS = 50_000_000
_LOCAL_VIDEO = ["-protocol_whitelist", "file,pipe", "-format_whitelist", "mov,matroska,webm"]


def frame_positions(duration: float, max_frames: int) -> list[float]:
    if duration <= 1:
        return [duration / 2]
    count = next(count for maximum, count in ((5, 4), (10, 6), (20, 8), (40, 10), (60, 12)) if duration <= maximum)
    count = min(count, max_frames)
    if count == 1:
        return [duration / 2]
    margin = min(0.35, duration / (count * 2))
    return [margin + (duration - 2 * margin) * index / (count - 1) for index in range(count)]


def _probe(path: Path) -> float:
    result = subprocess.run(
        ["ffprobe", "-v", "error", *_LOCAL_VIDEO, "-select_streams", "v:0",
         "-show_entries", "format=duration:stream=width,height", "-of", "json", str(path)],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=8, check=True,
    )
    metadata = json.loads(result.stdout)
    duration = float(metadata["format"]["duration"])
    stream = metadata["streams"][0]
    pixels = int(stream["width"]) * int(stream["height"])
    if not (math.isfinite(duration) and duration > 0 and 0 < pixels <= MAX_IMAGE_PIXELS):
        raise ValueError("Invalid video dimensions or duration")
    if duration > MAX_VIDEO_SECONDS:
        raise ApiError(400, "as_video_duration", "영상은 60초 이하만 분석할 수 있습니다.")
    return duration


def extract_video_frames(video: bytes, *, max_frames: int) -> list[bytes]:
    deadline = monotonic() + 45
    try:
        with TemporaryDirectory(prefix="wm-as-video-") as directory:
            # Demuxer detection supports MP4, MOV, M4V and WebM regardless of the temporary suffix.
            path = Path(directory) / "video"
            path.write_bytes(video)
            duration = _probe(path)
            frames = []
            for position in frame_positions(duration, max_frames):
                remaining = deadline - monotonic()
                if remaining <= 0:
                    break
                try:
                    frame = subprocess.run(
                        ["ffmpeg", "-nostdin", "-v", "error", *_LOCAL_VIDEO, "-threads", "1", "-ss", f"{position:.3f}",
                         "-i", str(path), "-map", "0:v:0", "-frames:v", "1", "-an", "-sn", "-dn", "-filter_threads", "1",
                         "-vf", "scale=384:384:force_original_aspect_ratio=decrease:force_divisible_by=2",
                         "-q:v", "3", "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1"],
                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=min(remaining, 8), check=True,
                    )
                except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                    continue
                if frame.stdout:
                    frames.append(frame.stdout)
    except FileNotFoundError as error:
        raise ApiError(503, "as_ffmpeg_unavailable", "영상 분석에 필요한 FFmpeg와 FFprobe를 사용할 수 없습니다.") from error
    except (KeyError, IndexError, TypeError, ValueError, OSError, subprocess.SubprocessError) as error:
        raise ApiError(400, "as_video_invalid", "영상의 길이 또는 화면을 읽을 수 없습니다.") from error
    if not frames:
        raise ApiError(400, "as_video_invalid", "영상에서 분석할 화면을 추출하지 못했습니다.")
    return frames
