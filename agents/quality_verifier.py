"""Agente de Verificacao Pos-Render (0 tokens): valida specs de midia e gera contact sheet."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from config import Settings, log_step
from core.media import build_contact_sheet, probe_video

logger = logging.getLogger("vod_editor.quality_verifier")


@dataclass
class VerificationResult:
    passed: bool
    video_path: Path
    width: int = 0
    height: int = 0
    duration_sec: float = 0.0
    has_audio: bool = False
    contact_sheet_path: Path | None = None
    issues: list[str] = field(default_factory=list)


def verify_rendered_clip(
    video_path: Path,
    settings: Settings,
    *,
    expected_width: int = 1080,
    expected_height: int = 1920,
    min_duration_sec: float = 0.8,
    build_sheet: bool = True,
) -> VerificationResult:
    """Valida resolucao, duracao, audio e gera contact sheet de 4 frames (0 tokens)."""
    issues: list[str] = []
    if not video_path.exists() or video_path.stat().st_size == 0:
        issues.append(f"Arquivo ausente ou vazio: {video_path}")
        return VerificationResult(passed=False, video_path=video_path, issues=issues)

    info = probe_video(video_path)
    if info.width != expected_width or info.height != expected_height:
        issues.append(
            f"Resolucao incorreta: {info.width}x{info.height} (esperado {expected_width}x{expected_height})"
        )
    if info.duration_sec < min_duration_sec:
        issues.append(
            f"Duracao muito curta: {info.duration_sec:.2f}s (minimo {min_duration_sec:.2f}s)"
        )
    if not info.has_audio:
        issues.append("Faixa de audio ausente no arquivo final")

    sheet_path: Path | None = None
    if build_sheet and info.duration_sec > 0.4:
        dur = info.duration_sec
        timestamps = sorted(
            {
                round(min(dur - 0.1, 0.2), 2),
                round(dur * 0.33, 2),
                round(dur * 0.66, 2),
                round(max(0.1, dur - 0.3), 2),
            }
        )
        candidate_sheet = video_path.with_name(f"{video_path.stem}_verify.jpg")
        built = build_contact_sheet(
            video_path,
            timestamps,
            candidate_sheet,
            cols=2,
            thumb_w=270,
            thumb_h=480,
        )
        if built and built.exists():
            sheet_path = built
        else:
            issues.append("Falha ao gerar contact sheet de verificacao")

    passed = len(issues) == 0
    status_txt = "OK" if passed else f"FALHAS ({'; '.join(issues)})"
    log_step(
        "4/4 Quality Verifier",
        f"{video_path.name}: {info.width}x{info.height}, {info.duration_sec:.1f}s -> {status_txt}",
        settings.logs_dir,
    )
    return VerificationResult(
        passed=passed,
        video_path=video_path,
        width=info.width,
        height=info.height,
        duration_sec=info.duration_sec,
        has_audio=info.has_audio,
        contact_sheet_path=sheet_path,
        issues=issues,
    )
