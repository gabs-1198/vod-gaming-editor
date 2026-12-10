"""Configuracoes centrais, caminhos e resolucao de binarios do vod-gaming-editor."""

from __future__ import annotations

import logging
import os
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from rich.logging import RichHandler

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "sim", "on"}


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return int(raw.strip())


@dataclass(frozen=True)
class Settings:
    gemini_api_key: str
    language: str
    model_fast: str
    model_smart: str
    whisper_model: str
    use_nvenc: bool
    min_virality_score: int
    max_hotspots_per_hour: int
    max_clip_sec: int
    channel_watermark: str

    base_dir: Path
    data_dir: Path
    matches_dir: Path
    previews_dir: Path
    output_dir: Path
    edited_dir: Path
    final_dir: Path
    logs_dir: Path
    db_path: Path

    @classmethod
    def load(cls, base_dir: Path | None = None) -> "Settings":
        root = base_dir or BASE_DIR
        data_dir = root / "data"
        matches_dir = data_dir / "matches"
        previews_dir = data_dir / "previews"
        output_dir = root / "output"
        edited_dir = output_dir / "vertical"
        final_dir = output_dir / "final"
        logs_dir = root / "logs"

        for d in (data_dir, matches_dir, previews_dir, output_dir, edited_dir, final_dir, logs_dir):
            d.mkdir(parents=True, exist_ok=True)

        return cls(
            gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
            language=os.getenv("LANGUAGE", "pt").strip() or "pt",
            model_fast=os.getenv("MODEL_FAST", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite",
            model_smart=os.getenv("MODEL_SMART", "gemini-3.6-flash").strip() or "gemini-3.6-flash",
            whisper_model=os.getenv("WHISPER_MODEL", "small").strip() or "small",
            use_nvenc=_env_bool("USE_NVENC", True),
            min_virality_score=_env_int("MIN_VIRALITY_SCORE", 70),
            max_hotspots_per_hour=_env_int("MAX_HOTSPOTS_PER_HOUR", 6),
            max_clip_sec=max(15, _env_int("MAX_CLIP_SEC", 180)),
            channel_watermark=os.getenv("CHANNEL_HANDLE", os.getenv("CHANNEL_WATERMARK", "")).strip(),
            base_dir=root,
            data_dir=data_dir,
            matches_dir=matches_dir,
            previews_dir=previews_dir,
            output_dir=output_dir,
            edited_dir=edited_dir,
            final_dir=final_dir,
            logs_dir=logs_dir,
            db_path=data_dir / "editor.db",
        )


def get_ffmpeg_path() -> str:
    """Resolve o executavel do FFmpeg no PATH ou via imageio-ffmpeg."""
    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        return system_ffmpeg

    import imageio_ffmpeg

    return imageio_ffmpeg.get_ffmpeg_exe()


def setup_logging(logs_dir: Path) -> logging.Logger:
    """Configura log em arquivo e no terminal em tempo real."""
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = logs_dir / "pipeline.log"

    logger = logging.getLogger("vod_editor")
    if logger.handlers:
        return logger

    logger.setLevel(logging.INFO)
    logger.propagate = False

    file_formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setFormatter(file_formatter)
    logger.addHandler(file_handler)

    console_handler = RichHandler(
        show_path=False,
        rich_tracebacks=False,
        log_time_format="[%H:%M:%S]",
    )
    console_handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(console_handler)

    return logger


def log_step(stage: str, message: str, logs_dir: Path | None = None) -> None:
    """Registra o passo atual no log e atualiza logs/current_status.txt."""
    logger = logging.getLogger("vod_editor")
    text = f"[{stage}] {message}"
    logger.info(text)

    target_dir = logs_dir or (BASE_DIR / "logs")
    target_dir.mkdir(parents=True, exist_ok=True)
    status_file = target_dir / "current_status.txt"
    tmp_file = target_dir / "current_status.tmp"
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        tmp_file.write_text(f"{stamp} | {text}\n", encoding="utf-8")
        tmp_file.replace(status_file)
    except OSError:
        pass
