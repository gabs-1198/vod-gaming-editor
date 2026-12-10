"""Agente Opcional 2 (Dead-Time Cutter): remove silencio e tempo morto com 0 tokens."""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path
from typing import Literal

import numpy as np

from config import Settings, get_ffmpeg_path, log_step
from core.media import (
    compute_audio_rms_profile,
    compute_visual_activity_profile,
    probe_video,
)
from db import save_vod_dead_time

logger = logging.getLogger("vod_editor.dead_time_cutter")


def detect_keep_segments(
    video_path: Path,
    *,
    vod_id: str | None = None,
    settings: Settings | None = None,
    start_sec: float = 0.0,
    duration_sec: float | None = None,
    noise_db: float = -35.0,
    min_silence_sec: float = 4.0,
    padding_sec: float = 0.35,
    mode: Literal["audio_visual", "audio_only"] = "audio_visual",
    motion_threshold: float = 0.015,
) -> list[tuple[float, float]]:
    """Detecta segmentos ativos (nao mortos) em 0 tokens via FFmpeg + NumPy."""
    info = probe_video(video_path)
    total_dur = duration_sec if duration_sec is not None else max(0.0, info.duration_sec - start_sec)
    if total_dur <= 0.5:
        return [(start_sec, start_sec + max(0.5, total_dur))]

    window_sec = 0.5
    times, rms_db = compute_audio_rms_profile(
        video_path,
        window_sec=window_sec,
        start_sec=start_sec,
        duration_sec=total_dur,
    )
    if len(times) == 0:
        return [(start_sec, start_sec + total_dur)]

    active_mask = rms_db > noise_db

    # Protecao gamer: se ha acao visual intensa (ex: clutch silencioso), nao corta!
    if mode == "audio_visual":
        m_times, m_scores = compute_visual_activity_profile(
            video_path,
            sample_fps=1.0,
            start_sec=start_sec,
            duration_sec=total_dur,
        )
        if len(m_times) > 0 and len(m_scores) > 0:
            interp_motion = np.interp(times, m_times, m_scores)
            active_mask = active_mask | (interp_motion > motion_threshold)

    # Preenche pequenas lacunas menores que min_silence_sec para nao picotar falas
    min_dead_bins = max(1, int(round(min_silence_sec / window_sec)))
    filled = active_mask.copy()
    n = len(filled)
    i = 0
    while i < n:
        if not filled[i]:
            j = i
            while j < n and not filled[j]:
                j += 1
            if (j - i) < min_dead_bins:
                filled[i:j] = True
            i = j
        else:
            i += 1

    # Extrai intervalos continuos ativos com padding
    raw_segments: list[tuple[float, float]] = []
    abs_end = start_sec + total_dur
    in_seg = False
    seg_start = start_sec
    for idx, is_active in enumerate(filled):
        t = float(times[idx])
        if is_active and not in_seg:
            in_seg = True
            seg_start = max(start_sec, t - padding_sec)
        elif not is_active and in_seg:
            in_seg = False
            seg_end = min(abs_end, t + padding_sec)
            raw_segments.append((seg_start, seg_end))
    if in_seg:
        raw_segments.append((seg_start, abs_end))

    # Merge de intervalos sobrepostos apos padding
    merged: list[tuple[float, float]] = []
    for s, e in raw_segments:
        if e - s < 0.3:
            continue
        if merged and s <= merged[-1][1] + 0.15:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((round(s, 3), round(e, 3)))

    if not merged:
        merged = [(round(start_sec, 3), round(abs_end, 3))]

    if settings and vod_id and start_sec == 0.0 and duration_sec is None:
        save_vod_dead_time(settings.db_path, vod_id, merged)
        kept = sum(e - s for s, e in merged)
        log_step(
            "DeadTimeCutter",
            f"{len(merged)} bloco(s) ativo(s) mantidos ({kept / 60:.1f} min de {total_dur / 60:.1f} min).",
            settings.logs_dir,
        )
    return merged


def detect_keep_segments_for_clip(
    video_path: Path,
    clip_start: float,
    clip_end: float,
    *,
    settings: Settings | None = None,
    noise_db: float = -35.0,
    min_silence_sec: float = 4.0,
    padding_sec: float = 0.35,
    mode: Literal["audio_visual", "audio_only"] = "audio_visual",
    motion_threshold: float = 0.015,
) -> list[tuple[float, float]]:
    """Detecta segmentos ativos (0 tokens) apenas dentro da janela de um clipe."""
    dur = max(0.5, clip_end - clip_start)
    segments = detect_keep_segments(
        video_path,
        start_sec=clip_start,
        duration_sec=dur,
        noise_db=noise_db,
        min_silence_sec=min_silence_sec,
        padding_sec=padding_sec,
        mode=mode,
        motion_threshold=motion_threshold,
    )
    if settings:
        kept = sum(e - s for s, e in segments)
        log_step(
            "DeadTimeCutter",
            f"Clipe [{clip_start:.1f}s-{clip_end:.1f}s]: {len(segments)} bloco(s) ativo(s) mantido(s) ({kept:.1f}s de {dur:.1f}s).",
            settings.logs_dir,
        )
    return segments


def detect_keep_segments_for_clips(
    video_path: Path,
    clips: list[dict],
    *,
    vod_id: str | None = None,
    settings: Settings | None = None,
    noise_db: float = -35.0,
    min_silence_sec: float = 4.0,
    padding_sec: float = 0.35,
    mode: Literal["audio_visual", "audio_only"] = "audio_visual",
    motion_threshold: float = 0.015,
) -> list[tuple[float, float]]:
    """Detecta e persiste segmentos ativos apenas para os clipes descobertos (0 tokens)."""
    raw: list[tuple[float, float]] = []
    for clip in clips:
        cs = float(clip["start_sec"])
        ce = float(clip["end_sec"])
        raw.extend(
            detect_keep_segments_for_clip(
                video_path,
                cs,
                ce,
                settings=None,
                noise_db=noise_db,
                min_silence_sec=min_silence_sec,
                padding_sec=padding_sec,
                mode=mode,
                motion_threshold=motion_threshold,
            )
        )

    raw.sort(key=lambda seg: seg[0])
    merged: list[tuple[float, float]] = []
    for s, e in raw:
        if merged and s <= merged[-1][1] + 0.15:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((round(s, 3), round(e, 3)))

    if settings and vod_id and merged:
        save_vod_dead_time(settings.db_path, vod_id, merged)
        kept = sum(e - s for s, e in merged)
        log_step(
            "DeadTimeCutter",
            f"{len(merged)} bloco(s) ativo(s) salvos para {len(clips)} clipe(s) ({kept:.1f}s ativos).",
            settings.logs_dir,
        )
    return merged


def remap_timestamp(t: float, keep_segments: list[tuple[float, float]]) -> float:
    """Mapeia um timestamp do VOD original para o tempo comprimido apos corte de tempo morto."""
    acc = 0.0
    for s, e in keep_segments:
        if t <= s:
            return round(acc, 3)
        if t <= e:
            return round(acc + (t - s), 3)
        acc += e - s
    return round(acc, 3)


def clip_keep_segments_for_range(
    keep_segments: list[tuple[float, float]],
    clip_start: float,
    clip_end: float,
) -> list[tuple[float, float]]:
    """Recorta keep_segments para o intervalo [clip_start, clip_end] em tempo relativo ao clipe (0.0...)."""
    out: list[tuple[float, float]] = []
    for s, e in keep_segments:
        os_ = max(clip_start, s)
        oe_ = min(clip_end, e)
        if oe_ - os_ >= 0.35:
            out.append((round(os_ - clip_start, 3), round(oe_ - clip_start, 3)))
    if not out:
        return [(0.0, round(max(0.5, clip_end - clip_start), 3))]
    return out


def cut_dead_time_video(
    source_video: Path,
    keep_segments: list[tuple[float, float]],
    output_mp4: Path,
    *,
    use_nvenc: bool = True,
) -> Path:
    """Renderiza um MP4 concatenando apenas os segmentos ativos (sem tempo morto)."""
    output_mp4.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg_exe = get_ffmpeg_path()

    if len(keep_segments) == 1:
        s, e = keep_segments[0]
        cmd = [
            ffmpeg_exe,
            "-y",
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{s:.3f}",
            "-t",
            f"{max(0.3, e - s):.3f}",
            "-i",
            str(source_video),
            "-c",
            "copy",
            str(output_mp4),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode == 0 and output_mp4.exists():
            return output_mp4

    parts: list[str] = []
    labels: list[str] = []
    for idx, (s, e) in enumerate(keep_segments):
        parts.append(f"[0:v]trim=start={s:.3f}:end={e:.3f},setpts=PTS-STARTPTS[v{idx}]")
        parts.append(f"[0:a]atrim=start={s:.3f}:end={e:.3f},asetpts=PTS-STARTPTS[a{idx}]")
        labels.append(f"[v{idx}][a{idx}]")
    parts.append(f"{''.join(labels)}concat=n={len(keep_segments)}:v=1:a=1[outv][outa]")
    filter_complex = ";".join(parts)

    codec_args = (
        ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "23"]
        if use_nvenc
        else ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21"]
    )
    cmd = [
        ffmpeg_exe,
        "-y",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(source_video),
        "-filter_complex",
        filter_complex,
        "-map",
        "[outv]",
        "-map",
        "[outa]",
        *codec_args,
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        str(output_mp4),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0 and use_nvenc:
        cmd_cpu = [
            ffmpeg_exe,
            "-y",
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(source_video),
            "-filter_complex",
            filter_complex,
            "-map",
            "[outv]",
            "-map",
            "[outa]",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "21",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            str(output_mp4),
        ]
        res = subprocess.run(cmd_cpu, capture_output=True, text=True)
    if res.returncode != 0 or not output_mp4.exists():
        raise RuntimeError(f"DeadTimeCutter falhou ao renderizar {output_mp4.name}: {res.stderr[-400:]}")
    return output_mp4
