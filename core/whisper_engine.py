"""Motor local de transcricao com faster-whisper (CUDA auto-detect + CPU int8 + cache)."""

from __future__ import annotations

import logging
import os
import site
import subprocess
import sys
from pathlib import Path

import ctranslate2
import numpy as np
from faster_whisper import WhisperModel

from config import get_ffmpeg_path

logger = logging.getLogger("vod_editor.whisper")

_CUDA_USABLE: bool | None = None
_MODEL_CACHE: dict[tuple[str, str, str], WhisperModel] = {}


def _register_cuda_dll_dirs() -> None:
    """Registra pastas bin do nvidia-cublas/cudnn no Windows antes de usar ctranslate2."""
    if os.name != "nt":
        return
    candidates: list[Path] = []
    roots = [Path(sys.prefix) / "Lib" / "site-packages"]
    try:
        roots.extend(Path(p) for p in site.getsitepackages())
    except Exception:
        pass
    for root in roots:
        for pkg in ("cublas", "cudnn", "cuda_nvrtc"):
            bin_dir = root / "nvidia" / pkg / "bin"
            if bin_dir.is_dir() and bin_dir not in candidates:
                candidates.append(bin_dir)

    path_parts = os.environ.get("PATH", "").split(os.pathsep)
    for bin_dir in candidates:
        bin_str = str(bin_dir)
        if hasattr(os, "add_dll_directory"):
            try:
                os.add_dll_directory(bin_str)
            except OSError:
                pass
        if bin_str not in path_parts:
            path_parts.insert(0, bin_str)
    os.environ["PATH"] = os.pathsep.join(path_parts)


_register_cuda_dll_dirs()


def _get_whisper_model(model_size: str) -> WhisperModel:
    global _CUDA_USABLE
    if _CUDA_USABLE is None:
        try:
            _CUDA_USABLE = ctranslate2.get_cuda_device_count() > 0
        except Exception:
            _CUDA_USABLE = False

    if _CUDA_USABLE:
        key = (model_size, "cuda", "float16")
        if key in _MODEL_CACHE:
            return _MODEL_CACHE[key]
        try:
            model = WhisperModel(model_size, device="cuda", compute_type="float16")
            _MODEL_CACHE[key] = model
            return model
        except Exception as exc:
            _CUDA_USABLE = False
            logger.warning("CUDA indisponivel para Whisper (%s). Usando CPU int8.", exc)

    key = (model_size, "cpu", "int8")
    if key not in _MODEL_CACHE:
        _MODEL_CACHE[key] = WhisperModel(model_size, device="cpu", compute_type="int8")
    return _MODEL_CACHE[key]


def _load_audio_window_16k(
    video_path: Path,
    start_sec: float = 0.0,
    duration_sec: float | None = None,
) -> np.ndarray:
    """Extrai apenas a janela desejada em float32 16kHz mono via FFmpeg."""
    ffmpeg_exe = get_ffmpeg_path()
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
            "-f",
            "f32le",
            "-acodec",
            "pcm_f32le",
            "-ac",
            "1",
            "-ar",
            "16000",
            "pipe:1",
        ]
    )
    res = subprocess.run(cmd, capture_output=True)
    if res.returncode != 0:
        raise RuntimeError(
            f"FFmpeg falhou ao extrair audio para Whisper: {res.stderr.decode('utf-8', 'ignore')[-300:]}"
        )
    if not res.stdout:
        return np.zeros(0, dtype=np.float32)
    return np.frombuffer(res.stdout, dtype=np.float32).copy()


def transcribe_window(
    video_path: Path,
    *,
    start_sec: float = 0.0,
    duration_sec: float | None = None,
    model_size: str = "small",
    language: str = "pt",
    word_timestamps: bool = True,
    offset_to_vod: bool = True,
    initial_prompt: str | None = None,
    hotwords: str | None = None,
) -> list[dict]:
    """Transcreve localmente um trecho (ou clipe inteiro) com timestamps por palavra."""
    audio_array = _load_audio_window_16k(video_path, start_sec=start_sec, duration_sec=duration_sec)
    if len(audio_array) < 1600:
        return []

    model = _get_whisper_model(model_size)
    transcribe_kwargs: dict[str, object] = {
        "language": language,
        "word_timestamps": word_timestamps,
        "vad_filter": True,
    }
    if initial_prompt and initial_prompt.strip():
        transcribe_kwargs["initial_prompt"] = initial_prompt.strip()
    if hotwords and hotwords.strip():
        transcribe_kwargs["hotwords"] = hotwords.strip()

    segments_iter, _ = model.transcribe(audio_array, **transcribe_kwargs)

    time_offset = start_sec if offset_to_vod else 0.0
    results: list[dict] = []
    for seg in segments_iter:
        words = [
            {
                "word": w.word.strip(),
                "start": round(float(w.start) + time_offset, 3),
                "end": round(float(w.end) + time_offset, 3),
            }
            for w in (seg.words or [])
            if w.word and w.word.strip()
        ]
        results.append(
            {
                "start": round(float(seg.start) + time_offset, 3),
                "end": round(float(seg.end) + time_offset, 3),
                "text": seg.text.strip(),
                "words": words,
            }
        )
    return results
