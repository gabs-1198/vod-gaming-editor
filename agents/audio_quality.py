"""Agente de Qualidade de Audio (0 tokens): analisa, nivela e normaliza volumes (EBU R128)."""

from __future__ import annotations

import json
import logging
import math
import re
import shutil
import subprocess
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from config import Settings, get_ffmpeg_path, log_step
from core.media import probe_video

logger = logging.getLogger("vod_editor.audio_quality")


@dataclass(frozen=True)
class AudioProfile:
    name: str
    target_lufs: float
    true_peak: float
    target_lra: float
    max_lra: float
    description: str


AUDIO_PROFILES: dict[str, AudioProfile] = {
    "social": AudioProfile(
        name="social",
        target_lufs=-14.0,
        true_peak=-1.5,
        target_lra=11.0,
        max_lra=11.0,
        description="TikTok / Reels / Shorts (-14 LUFS, TP -1.5 dBTP)",
    ),
    "youtube": AudioProfile(
        name="youtube",
        target_lufs=-14.0,
        true_peak=-1.0,
        target_lra=11.0,
        max_lra=12.0,
        description="YouTube padrao (-14 LUFS, TP -1.0 dBTP)",
    ),
    "podcast": AudioProfile(
        name="podcast",
        target_lufs=-16.0,
        true_peak=-1.5,
        target_lra=8.0,
        max_lra=9.0,
        description="Voz e podcast (-16 LUFS, LRA controlada)",
    ),
    "broadcast": AudioProfile(
        name="broadcast",
        target_lufs=-23.0,
        true_peak=-1.0,
        target_lra=7.0,
        max_lra=8.0,
        description="Padrao EBU R128 broadcast (-23 LUFS, TP -1.0 dBTP)",
    ),
}

LEVELING_STRENGTHS: dict[str, str] = {
    "gentle": (
        "highpass=f=80,"
        "acompressor=threshold=-22dB:ratio=2.2:attack=20:release=220:makeup=1.5,"
        "dynaudnorm=f=200:g=15:p=0.90:m=6:s=12"
    ),
    "balanced": (
        "highpass=f=80,"
        "acompressor=threshold=-20dB:ratio=3:attack=15:release=180:makeup=2,"
        "dynaudnorm=f=150:g=15:p=0.92:m=8:s=12"
    ),
    "aggressive": (
        "highpass=f=85,"
        "acompressor=threshold=-18dB:ratio=4:attack=10:release=140:makeup=3,"
        "dynaudnorm=f=120:g=13:p=0.94:m=12:s=10"
    ),
}

_LOUDNORM_JSON_RE = re.compile(r"\{[^{}]*\"input_i\"[^{}]*\}", re.DOTALL)


def _safe_float(value: Any, default: float = -99.0) -> float:
    if value is None:
        return default
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(parsed):
        return default
    return parsed


def _serialize_value(obj: Any) -> Any:
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, dict):
        return {k: _serialize_value(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_serialize_value(v) for v in obj]
    return obj


@dataclass(frozen=True)
class LoudnessMetrics:
    input_i: float
    input_tp: float
    input_lra: float
    input_thresh: float
    target_offset: float
    normalization_type: str = "unknown"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class AudioAnalysisReport:
    video_path: Path
    profile: str
    has_audio: bool
    target_lufs: float
    true_peak: float
    target_lra: float
    max_lra: float
    metrics: LoudnessMetrics | None = None
    issues: list[str] = field(default_factory=list)
    recommended_mode: str = "skip"
    needs_processing: bool = False

    def to_dict(self) -> dict[str, Any]:
        return _serialize_value(asdict(self))


@dataclass
class AudioQualityResult:
    video_path: Path
    output_path: Path
    profile: str
    mode: str
    status: str
    processed: bool
    leveled: bool
    normalized: bool
    elapsed_sec: float = 0.0
    before: LoudnessMetrics | None = None
    after: LoudnessMetrics | None = None
    issues: list[str] = field(default_factory=list)
    filter_chain: str = ""

    def to_dict(self) -> dict[str, Any]:
        return _serialize_value(asdict(self))


def get_audio_profile(name: str) -> AudioProfile:
    """Retorna o preset de qualidade de audio pelo nome."""
    key = (name or "social").strip().lower()
    if key not in AUDIO_PROFILES:
        valid = ", ".join(AUDIO_PROFILES.keys())
        raise ValueError(f"Perfil de audio invalido '{name}'. Opcoes: {valid}")
    return AUDIO_PROFILES[key]


def measure_loudness(
    video_path: Path,
    *,
    target_lufs: float = -14.0,
    true_peak: float = -1.5,
    target_lra: float = 11.0,
    pre_filter: str | None = None,
) -> LoudnessMetrics:
    """Mede sonoridade EBU R128 (passagem 1 do loudnorm) via FFmpeg (0 tokens)."""
    ffmpeg_exe = get_ffmpeg_path()
    loudnorm_arg = (
        f"loudnorm=I={target_lufs:.2f}:TP={true_peak:.2f}:LRA={target_lra:.2f}:print_format=json"
    )
    af_chain = f"{pre_filter},{loudnorm_arg}" if pre_filter else loudnorm_arg

    cmd = [
        ffmpeg_exe,
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "info",
        "-i",
        str(video_path),
        "-vn",
        "-af",
        af_chain,
        "-f",
        "null",
        "-",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    stderr = res.stderr or ""
    matches = _LOUDNORM_JSON_RE.findall(stderr)
    if not matches:
        raise RuntimeError(
            f"FFmpeg loudnorm nao retornou metricas JSON para {video_path.name}: {stderr[-400:]}"
        )

    payload = json.loads(matches[-1])
    return LoudnessMetrics(
        input_i=_safe_float(payload.get("input_i"), -99.0),
        input_tp=_safe_float(payload.get("input_tp"), -99.0),
        input_lra=_safe_float(payload.get("input_lra"), 0.0),
        input_thresh=_safe_float(payload.get("input_thresh"), -99.0),
        target_offset=_safe_float(payload.get("target_offset"), 0.0),
        normalization_type=str(payload.get("normalization_type") or "unknown"),
    )


def analyze_audio_quality(
    video_path: Path,
    *,
    profile: str = "social",
    target_lufs: float | None = None,
    true_peak: float | None = None,
    target_lra: float | None = None,
    tolerance_lu: float = 1.5,
    max_lra: float | None = None,
) -> AudioAnalysisReport:
    """Analisa volume integrado, true peak e faixa dinamica (LRA) do video."""
    if not video_path.exists():
        raise FileNotFoundError(f"Arquivo de video nao encontrado: {video_path}")

    prof = get_audio_profile(profile)
    eff_target_lufs = float(prof.target_lufs if target_lufs is None else target_lufs)
    eff_true_peak = float(prof.true_peak if true_peak is None else true_peak)
    eff_target_lra = float(prof.target_lra if target_lra is None else target_lra)
    eff_max_lra = float(prof.max_lra if max_lra is None else max_lra)

    info = probe_video(video_path)
    if not info.has_audio:
        return AudioAnalysisReport(
            video_path=video_path,
            profile=prof.name,
            has_audio=False,
            target_lufs=eff_target_lufs,
            true_peak=eff_true_peak,
            target_lra=eff_target_lra,
            max_lra=eff_max_lra,
            metrics=None,
            issues=["no_audio"],
            recommended_mode="no_audio",
            needs_processing=False,
        )

    metrics = measure_loudness(
        video_path,
        target_lufs=eff_target_lufs,
        true_peak=eff_true_peak,
        target_lra=eff_target_lra,
    )
    if metrics.input_i <= -70.0:
        return AudioAnalysisReport(
            video_path=video_path,
            profile=prof.name,
            has_audio=True,
            target_lufs=eff_target_lufs,
            true_peak=eff_true_peak,
            target_lra=eff_target_lra,
            max_lra=eff_max_lra,
            metrics=metrics,
            issues=["silent_audio"],
            recommended_mode="silent_skipped",
            needs_processing=False,
        )

    issues: list[str] = []
    if metrics.input_i < eff_target_lufs - tolerance_lu:
        issues.append("too_quiet")
    elif metrics.input_i > eff_target_lufs + tolerance_lu:
        issues.append("too_loud")

    if metrics.input_tp > eff_true_peak + 0.3:
        issues.append("clipping_risk")

    if metrics.input_lra > eff_max_lra:
        issues.append("high_dynamics")

    if "high_dynamics" in issues:
        recommended = "level_and_normalize"
        needs_proc = True
    elif issues:
        recommended = "normalize_2pass"
        needs_proc = True
    else:
        recommended = "skip"
        needs_proc = False

    return AudioAnalysisReport(
        video_path=video_path,
        profile=prof.name,
        has_audio=True,
        target_lufs=eff_target_lufs,
        true_peak=eff_true_peak,
        target_lra=eff_target_lra,
        max_lra=eff_max_lra,
        metrics=metrics,
        issues=issues,
        recommended_mode=recommended,
        needs_processing=needs_proc,
    )


def build_audio_filter_chain(
    *,
    target_lufs: float,
    true_peak: float,
    target_lra: float,
    measured: LoudnessMetrics | None = None,
    leveling: bool = False,
    level_strength: str = "balanced",
) -> str:
    """Monta a cadeia de filtros FFmpeg para nivelamento + loudnorm (2 passagens quando medido)."""
    strength_key = (level_strength or "balanced").strip().lower()
    if strength_key not in LEVELING_STRENGTHS:
        valid = ", ".join(LEVELING_STRENGTHS.keys())
        raise ValueError(f"Intensidade de nivelamento invalida '{level_strength}'. Opcoes: {valid}")

    valid_measured = (
        measured is not None
        and math.isfinite(measured.input_i)
        and math.isfinite(measured.input_tp)
        and math.isfinite(measured.input_lra)
        and math.isfinite(measured.input_thresh)
        and math.isfinite(measured.target_offset)
        and measured.input_i > -70.0
        and measured.input_thresh > -70.0
    )

    if valid_measured and measured is not None:
        loudnorm_filter = (
            f"loudnorm=I={target_lufs:.2f}:TP={true_peak:.2f}:LRA={target_lra:.2f}:"
            f"measured_I={measured.input_i:.2f}:measured_TP={measured.input_tp:.2f}:"
            f"measured_LRA={measured.input_lra:.2f}:measured_thresh={measured.input_thresh:.2f}:"
            f"offset={measured.target_offset:.2f}:linear=true"
        )
    else:
        loudnorm_filter = f"loudnorm=I={target_lufs:.2f}:TP={true_peak:.2f}:LRA={target_lra:.2f}"

    if leveling:
        return f"{LEVELING_STRENGTHS[strength_key]},{loudnorm_filter}"
    return loudnorm_filter


def process_video_audio(
    video_path: Path,
    *,
    output_path: Path | None = None,
    settings: Settings | None = None,
    profile: str = "social",
    mode: str = "auto",
    target_lufs: float | None = None,
    true_peak: float | None = None,
    target_lra: float | None = None,
    tolerance_lu: float = 1.5,
    max_lra: float | None = None,
    level_strength: str = "balanced",
    audio_bitrate: str = "192k",
    verify_after: bool = True,
) -> AudioQualityResult:
    """Analisa, nivela dinamicamente (quando necessario) e normaliza o audio mantendo -c:v copy."""
    eff_mode = (mode or "auto").strip().lower()
    if eff_mode not in {"auto", "normalize", "level"}:
        raise ValueError(f"Modo de audio invalido '{mode}'. Opcoes: auto, normalize, level")

    target_out = output_path if output_path is not None else video_path
    same_file = target_out.resolve() == video_path.resolve()

    t0 = time.monotonic()
    analysis = analyze_audio_quality(
        video_path,
        profile=profile,
        target_lufs=target_lufs,
        true_peak=true_peak,
        target_lra=target_lra,
        tolerance_lu=tolerance_lu,
        max_lra=max_lra,
    )

    if analysis.recommended_mode in {"no_audio", "silent_skipped"}:
        if not same_file:
            target_out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(video_path, target_out)
        if settings is not None:
            log_step(
                "Audio Quality",
                f"{video_path.name}: {analysis.recommended_mode}, mantendo arquivo original.",
                settings.logs_dir,
            )
        return AudioQualityResult(
            video_path=video_path,
            output_path=target_out,
            profile=analysis.profile,
            mode=eff_mode,
            status=analysis.recommended_mode,
            processed=False,
            leveled=False,
            normalized=False,
            elapsed_sec=round(time.monotonic() - t0, 3),
            before=analysis.metrics,
            after=analysis.metrics,
            issues=list(analysis.issues),
        )

    if eff_mode == "auto" and analysis.recommended_mode == "skip":
        if not same_file:
            target_out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(video_path, target_out)
        if settings is not None and analysis.metrics is not None:
            log_step(
                "Audio Quality",
                f"{video_path.name}: dentro da tolerancia ({analysis.metrics.input_i:.1f} LUFS, "
                f"LRA {analysis.metrics.input_lra:.1f} LU) -> pulado.",
                settings.logs_dir,
            )
        return AudioQualityResult(
            video_path=video_path,
            output_path=target_out,
            profile=analysis.profile,
            mode=eff_mode,
            status="skipped",
            processed=False,
            leveled=False,
            normalized=False,
            elapsed_sec=round(time.monotonic() - t0, 3),
            before=analysis.metrics,
            after=analysis.metrics,
            issues=list(analysis.issues),
        )

    use_leveling = (eff_mode == "level") or (
        eff_mode == "auto" and analysis.recommended_mode == "level_and_normalize"
    )
    strength_key = (level_strength or "balanced").strip().lower()
    if strength_key not in LEVELING_STRENGTHS:
        valid = ", ".join(LEVELING_STRENGTHS.keys())
        raise ValueError(f"Intensidade de nivelamento invalida '{level_strength}'. Opcoes: {valid}")

    if use_leveling:
        measured_for_pass2 = measure_loudness(
            video_path,
            target_lufs=analysis.target_lufs,
            true_peak=analysis.true_peak,
            target_lra=analysis.target_lra,
            pre_filter=LEVELING_STRENGTHS[strength_key],
        )
    else:
        measured_for_pass2 = analysis.metrics

    filter_chain = build_audio_filter_chain(
        target_lufs=analysis.target_lufs,
        true_peak=analysis.true_peak,
        target_lra=analysis.target_lra,
        measured=measured_for_pass2,
        leveling=use_leveling,
        level_strength=strength_key,
    )

    target_out.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = target_out.with_name(f"{target_out.stem}.audio_tmp{target_out.suffix or '.mp4'}")
    ffmpeg_exe = get_ffmpeg_path()

    cmd = [
        ffmpeg_exe,
        "-y",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(video_path),
        "-c:v",
        "copy",
        "-af",
        filter_chain,
        "-c:a",
        "aac",
        "-b:a",
        audio_bitrate,
        "-ar",
        "48000",
        "-movflags",
        "+faststart",
        str(tmp_out),
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0 or not tmp_out.exists():
            raise RuntimeError(f"AudioQuality falhou ao processar {video_path.name}: {res.stderr[-400:]}")
        tmp_out.replace(target_out)
    finally:
        if tmp_out.exists():
            try:
                tmp_out.unlink()
            except OSError:
                pass

    after_metrics = (
        measure_loudness(
            target_out,
            target_lufs=analysis.target_lufs,
            true_peak=analysis.true_peak,
            target_lra=analysis.target_lra,
        )
        if verify_after
        else None
    )

    elapsed = round(time.monotonic() - t0, 3)
    status_label = "leveled_and_normalized" if use_leveling else "normalized"
    if settings is not None and analysis.metrics is not None:
        after_txt = (
            f" -> {after_metrics.input_i:.1f} LUFS (TP {after_metrics.input_tp:.1f} dBTP, LRA {after_metrics.input_lra:.1f})"
            if after_metrics is not None
            else f" -> alvo {analysis.target_lufs:.1f} LUFS"
        )
        log_step(
            "Audio Quality",
            f"{video_path.name}: {status_label} [{analysis.profile}] "
            f"({analysis.metrics.input_i:.1f} LUFS, LRA {analysis.metrics.input_lra:.1f}{after_txt}) em {elapsed:.1f}s",
            settings.logs_dir,
        )

    return AudioQualityResult(
        video_path=video_path,
        output_path=target_out,
        profile=analysis.profile,
        mode=eff_mode,
        status=status_label,
        processed=True,
        leveled=use_leveling,
        normalized=True,
        elapsed_sec=elapsed,
        before=analysis.metrics,
        after=after_metrics,
        issues=list(analysis.issues),
        filter_chain=filter_chain,
    )
