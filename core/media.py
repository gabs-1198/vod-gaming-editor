"""Utilitarios de midia em streaming O(1) RAM para VODs longos (1h-8h) usando FFmpeg + PyAV + NumPy."""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

import av
import numpy as np

from config import get_ffmpeg_path

logger = logging.getLogger("vod_editor.media")


@dataclass(frozen=True)
class VideoInfo:
    duration_sec: float
    width: int
    height: int
    fps: float
    has_audio: bool


def probe_video(video_path: Path) -> VideoInfo:
    """Inspeciona duracao, resolucao e FPS sem depender de ffprobe no PATH."""
    try:
        with av.open(str(video_path)) as container:
            v_stream = next((s for s in container.streams if s.type == "video"), None)
            a_stream = next((s for s in container.streams if s.type == "audio"), None)
            duration_sec = 0.0
            if container.duration:
                duration_sec = float(container.duration) / float(av.time_base)
            elif v_stream and v_stream.duration and v_stream.time_base:
                duration_sec = float(v_stream.duration * v_stream.time_base)

            width = int(v_stream.width) if (v_stream and v_stream.width) else 1920
            height = int(v_stream.height) if (v_stream and v_stream.height) else 1080
            fps = 30.0
            if v_stream and v_stream.average_rate:
                fps = float(v_stream.average_rate)
            return VideoInfo(
                duration_sec=max(0.0, duration_sec),
                width=width,
                height=height,
                fps=max(1.0, fps),
                has_audio=a_stream is not None,
            )
    except Exception as exc:
        logger.debug("PyAV probe fallback para ffmpeg -i (%s)", exc)

    ffmpeg_exe = get_ffmpeg_path()
    res = subprocess.run([ffmpeg_exe, "-i", str(video_path)], capture_output=True, text=True)
    stderr = res.stderr or ""
    dur_m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", stderr)
    duration_sec = 0.0
    if dur_m:
        h, m, s = float(dur_m.group(1)), float(dur_m.group(2)), float(dur_m.group(3))
        duration_sec = h * 3600 + m * 60 + s
    dim_m = re.search(r"(\d{3,4})x(\d{3,4})", stderr)
    width, height = (int(dim_m.group(1)), int(dim_m.group(2))) if dim_m else (1920, 1080)
    fps_m = re.search(r"(\d+(?:\.\d+)?)\s*fps", stderr)
    fps = float(fps_m.group(1)) if fps_m else 30.0
    has_audio = "Audio:" in stderr
    return VideoInfo(duration_sec=duration_sec, width=width, height=height, fps=fps, has_audio=has_audio)


def compute_audio_rms_profile(
    video_path: Path,
    *,
    window_sec: float = 0.5,
    chunk_sec: float = 30.0,
    start_sec: float = 0.0,
    duration_sec: float | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Calcula perfil de energia RMS (dB) em streaming O(1) RAM (~10 MB para VODs de 8h)."""
    ffmpeg_exe = get_ffmpeg_path()
    sample_rate = 16000
    samples_per_win = max(1, int(round(sample_rate * window_sec)))
    win_bytes = samples_per_win * 2  # pcm_s16le = 2 bytes/sample
    wins_per_chunk = max(1, int(round(chunk_sec / window_sec)))
    chunk_bytes = wins_per_chunk * win_bytes

    cmd = [ffmpeg_exe, "-nostdin", "-hide_banner", "-loglevel", "error"]
    if start_sec > 0:
        cmd.extend(["-ss", f"{start_sec:.3f}"])
    if duration_sec is not None:
        cmd.extend(["-t", f"{duration_sec:.3f}"])
    cmd.extend(
        [
            "-i",
            str(video_path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(sample_rate),
            "-f",
            "s16le",
            "-acodec",
            "pcm_s16le",
            "pipe:1",
        ]
    )

    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdout is not None

    rms_values: list[float] = []
    leftover = b""
    try:
        while True:
            data = proc.stdout.read(chunk_bytes)
            if not data:
                break
            buf = leftover + data
            usable = (len(buf) // win_bytes) * win_bytes
            leftover = buf[usable:]
            if usable == 0:
                continue
            arr = np.frombuffer(buf[:usable], dtype=np.int16).astype(np.float32) / 32768.0
            arr = arr.reshape(-1, samples_per_win)
            rms = np.sqrt(np.mean(arr * arr, axis=1) + 1e-12)
            db = 20.0 * np.log10(rms + 1e-9)
            rms_values.extend(db.tolist())

        if len(leftover) >= 2:
            usable = (len(leftover) // 2) * 2
            arr = np.frombuffer(leftover[:usable], dtype=np.int16).astype(np.float32) / 32768.0
            rms = float(np.sqrt(np.mean(arr * arr) + 1e-12))
            rms_values.append(float(20.0 * np.log10(rms + 1e-9)))
    finally:
        proc.stdout.close()
        stderr_out = proc.stderr.read().decode("utf-8", "ignore") if proc.stderr else ""
        if proc.stderr:
            proc.stderr.close()
        rc = proc.wait()
        if rc != 0 and not rms_values:
            logger.warning("FFmpeg audio stream retornou codigo %d: %s", rc, stderr_out[-300:])

    if not rms_values:
        return np.zeros(0, dtype=np.float64), np.zeros(0, dtype=np.float32)

    times = start_sec + (np.arange(len(rms_values), dtype=np.float64) * window_sec)
    return times, np.asarray(rms_values, dtype=np.float32)


def find_audio_hotspots(
    times: np.ndarray,
    rms_db: np.ndarray,
    duration_sec: float,
    *,
    max_windows: int = 18,
    window_dur: float = 50.0,
    min_gap: float = 35.0,
    region: tuple[float, float] | None = None,
) -> list[tuple[float, float, float]]:
    """Seleciona as Top-K janelas de pico energetico espacadas, retornando (start, end, score_db)."""
    if len(times) == 0 or len(rms_db) == 0:
        return []

    reg_start, reg_end = region if region else (0.0, duration_sec)
    mask = (times >= reg_start) & (times <= reg_end)
    sub_times = times[mask]
    sub_db = rms_db[mask]
    if len(sub_times) == 0:
        return []

    step_sec = float(times[1] - times[0]) if len(times) > 1 else 0.5
    win_bins = max(1, int(round(10.0 / max(0.1, step_sec))))

    # Media movel de 10s + pico local para detectar gritos/reacoes/teamfights
    kernel = np.ones(win_bins, dtype=np.float32) / float(win_bins)
    smooth = np.convolve(sub_db, kernel, mode="same")
    combined_score = 0.65 * sub_db + 0.35 * smooth

    order = np.argsort(combined_score)[::-1]
    selected: list[tuple[float, float, float]] = []

    for idx in order:
        peak_t = float(sub_times[idx])
        peak_score = float(combined_score[idx])
        if any(abs(peak_t - ((s + e) * 0.5)) < (window_dur + min_gap) * 0.5 for s, e, _ in selected):
            continue
        w_start = max(reg_start, peak_t - window_dur * 0.45)
        w_end = min(reg_end, w_start + window_dur)
        w_start = max(reg_start, w_end - window_dur)
        if w_end - w_start < 12.0:
            continue
        selected.append((round(w_start, 2), round(w_end, 2), round(peak_score, 2)))
        if len(selected) >= max_windows:
            break

    selected.sort(key=lambda item: item[0])
    return selected


def compute_visual_activity_profile(
    video_path: Path,
    *,
    sample_fps: float = 1.0,
    start_sec: float = 0.0,
    duration_sec: float | None = None,
    width: int = 160,
    height: int = 90,
) -> tuple[np.ndarray, np.ndarray]:
    """Calcula delta visual frame-a-frame em 160x90 RGB24 via streaming (0 tokens)."""
    ffmpeg_exe = get_ffmpeg_path()
    frame_bytes = width * height * 3

    cmd = [ffmpeg_exe, "-nostdin", "-hide_banner", "-loglevel", "error"]
    if start_sec > 0:
        cmd.extend(["-ss", f"{start_sec:.3f}"])
    if duration_sec is not None:
        cmd.extend(["-t", f"{duration_sec:.3f}"])
    cmd.extend(
        [
            "-i",
            str(video_path),
            "-an",
            "-vf",
            f"fps={sample_fps:.3f},scale={width}:{height}",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "pipe:1",
        ]
    )

    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdout is not None

    diffs: list[float] = []
    prev_frame: np.ndarray | None = None
    try:
        while True:
            raw = proc.stdout.read(frame_bytes)
            if len(raw) < frame_bytes:
                break
            frame = np.frombuffer(raw, dtype=np.uint8).astype(np.int16)
            if prev_frame is None:
                diffs.append(0.0)
            else:
                # Diferenca media normalizada (0.0 a 1.0)
                delta = float(np.mean(np.abs(frame - prev_frame))) / 255.0
                diffs.append(delta)
            prev_frame = frame
    finally:
        proc.stdout.close()
        if proc.stderr:
            proc.stderr.close()
        proc.wait()

    if not diffs:
        return np.zeros(0, dtype=np.float64), np.zeros(0, dtype=np.float32)

    times = start_sec + (np.arange(len(diffs), dtype=np.float64) / max(0.05, sample_fps))
    return times, np.asarray(diffs, dtype=np.float32)


def extract_single_frame(
    video_path: Path,
    timestamp_sec: float,
    out_jpg: Path,
    *,
    width: int = 640,
) -> Path | None:
    """Extrai 1 frame JPEG usando seek rapido (-ss antes de -i)."""
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg_exe = get_ffmpeg_path()
    cmd = [
        ffmpeg_exe,
        "-y",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{max(0.0, timestamp_sec):.3f}",
        "-i",
        str(video_path),
        "-frames:v",
        "1",
        "-vf",
        f"scale={width}:-2",
        "-q:v",
        "4",
        str(out_jpg),
    ]
    res = subprocess.run(cmd, capture_output=True)
    if res.returncode == 0 and out_jpg.exists():
        return out_jpg
    return None


def build_contact_sheet(
    video_path: Path,
    timestamps: list[float],
    out_jpg: Path,
    *,
    cols: int = 4,
    thumb_w: int = 320,
    thumb_h: int = 180,
) -> Path | None:
    """Monta uma grade (contact sheet) de frames em 1 JPEG para economizar tokens de Visao."""
    if not timestamps:
        return None
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg_exe = get_ffmpeg_path()

    with tempfile.TemporaryDirectory(prefix="cs_") as tmp:
        tmp_dir = Path(tmp)
        extracted: list[Path] = []
        for idx, ts in enumerate(timestamps):
            frame_path = tmp_dir / f"f_{idx:03d}.jpg"
            cmd = [
                ffmpeg_exe,
                "-y",
                "-nostdin",
                "-hide_banner",
                "-loglevel",
                "error",
                "-ss",
                f"{max(0.0, ts):.3f}",
                "-i",
                str(video_path),
                "-frames:v",
                "1",
                "-vf",
                f"scale={thumb_w}:{thumb_h}:force_original_aspect_ratio=decrease,"
                f"pad={thumb_w}:{thumb_h}:(ow-iw)/2:(oh-ih)/2:#111111",
                "-q:v",
                "4",
                str(frame_path),
            ]
            res = subprocess.run(cmd, capture_output=True)
            if res.returncode == 0 and frame_path.exists():
                extracted.append(frame_path)

        if not extracted:
            return None

        rows = max(1, (len(extracted) + cols - 1) // cols)
        tile_cmd = [
            ffmpeg_exe,
            "-y",
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(tmp_dir / "f_%03d.jpg"),
            "-vf",
            f"tile={cols}x{rows}",
            "-q:v",
            "4",
            str(out_jpg),
        ]
        res = subprocess.run(tile_cmd, capture_output=True)
        if res.returncode == 0 and out_jpg.exists():
            return out_jpg

        # Fallback simples se houver apenas 1 frame ou padrao nao sequencial
        shutil.copy2(extracted[0], out_jpg)
        return out_jpg


def extract_stream_copy(
    source_video: Path,
    start_sec: float,
    end_sec: float,
    output_mp4: Path,
) -> Path:
    """Extrai trecho instantaneamente sem re-encode (-c copy)."""
    output_mp4.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg_exe = get_ffmpeg_path()
    dur = max(0.5, end_sec - start_sec)
    cmd = [
        ffmpeg_exe,
        "-y",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{max(0.0, start_sec):.3f}",
        "-t",
        f"{dur:.3f}",
        "-i",
        str(source_video),
        "-c",
        "copy",
        "-avoid_negative_ts",
        "make_zero",
        str(output_mp4),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0 or not output_mp4.exists():
        raise RuntimeError(f"FFmpeg stream copy falhou: {res.stderr[-400:]}")
    return output_mp4
