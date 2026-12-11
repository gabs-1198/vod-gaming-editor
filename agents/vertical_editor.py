"""Agente Principal 2 (Vertical Editor): edita apenas clipes aprovados para 9:16 (SEM legenda)."""

from __future__ import annotations

import logging
import re
import subprocess
import time
from pathlib import Path

from agents.dead_time_cutter import clip_keep_segments_for_range
from agents.layout_detector import VodLayoutPlan
from config import Settings, get_ffmpeg_path, log_step
from core.game_presets import GameEditPreset, get_game_preset
from core.media import probe_video
from db import update_clip_status

logger = logging.getLogger("vod_editor.vertical_editor")


def _even(val: float | int, minimum: int = 2) -> int:
    return max(minimum, int(val) & ~1)


def _slugify(text: str, max_len: int = 40) -> str:
    clean = re.sub(r"[^a-zA-Z0-9]+", "-", (text or "clipe").lower()).strip("-")
    return (clean[:max_len].strip("-")) or "clipe"


def _build_vertical_graph(
    input_v_label: str,
    layout_plan: VodLayoutPlan,
    src_w: int,
    src_h: int,
    blur_sigma: int | None = None,
    preset: GameEditPreset | None = None,
) -> str:
    """Constroi o grafo de video 1080x1920 sem queimar legendas."""
    active_preset = preset or get_game_preset("generic")
    mode = layout_plan.layout_mode

    if mode == "gameplay_facecam_split" and layout_plan.webcam_box is not None:
        wb = layout_plan.webcam_box
        wx = max(0, int(wb.x * src_w))
        wy = max(0, int(wb.y * src_h))
        ww = _even(max(120, wb.w * src_w), 120)
        wh = _even(max(120, wb.h * src_h), 120)
        wx = min(wx, max(0, src_w - ww))
        wy = min(wy, max(0, src_h - wh))

        cam_h = _even(active_preset.facecam_height_px, 200)
        div_h = (
            _even(active_preset.divider_height_px, 0)
            if (active_preset.divider_color and active_preset.divider_height_px > 0)
            else 0
        )
        game_h = _even(1920 - cam_h - div_h, 400)
        cam_h = 1920 - game_h - div_h

        game_crop_w = _even(min(src_w, src_h * 1080 / game_h), 120)
        game_x = max(0, (src_w - game_crop_w) // 2)
        cam_filter = (
            f"[cv]crop={ww}:{wh}:{wx}:{wy},scale=1080:{cam_h}:force_original_aspect_ratio=increase,"
            f"crop=1080:{cam_h},setsar=1"
        )
        game_filter = f"[gv]crop={game_crop_w}:{src_h}:{game_x}:0,scale=1080:{game_h},setsar=1[game]"

        if active_preset.facecam_position == "top":
            if div_h > 0 and active_preset.divider_color:
                cam_part = (
                    f"{cam_filter},pad=1080:{cam_h + div_h}:0:0:color={active_preset.divider_color}[top];"
                )
                stack_part = "[top][game]vstack=inputs=2[outv]"
            else:
                cam_part = f"{cam_filter}[top];"
                stack_part = "[top][game]vstack=inputs=2[outv]"
        else:
            if div_h > 0 and active_preset.divider_color:
                cam_part = (
                    f"{cam_filter},pad=1080:{cam_h + div_h}:0:{div_h}:color={active_preset.divider_color}[bot];"
                )
                stack_part = "[game][bot]vstack=inputs=2[outv]"
            else:
                cam_part = f"{cam_filter}[bot];"
                stack_part = "[game][bot]vstack=inputs=2[outv]"

        return f"[{input_v_label}]split=2[gv][cv];{game_filter};{cam_part}{stack_part}"

    if mode == "gameplay_center_crop":
        crop_w = _even(min(src_w, src_h * 9 / 16), 120)
        cx = max(0, (src_w - crop_w) // 2)
        return f"[{input_v_label}]crop={crop_w}:{src_h}:{cx}:0,scale=1080:1920,setsar=1[outv]"

    if mode == "talking_head":
        crop_w = _even(min(src_w, src_h * 9 / 16), 120)
        cx = max(0, min(src_w - crop_w, int(layout_plan.speaker_cx * src_w - crop_w / 2)))
        return f"[{input_v_label}]crop={crop_w}:{src_h}:{cx}:0,scale=1080:1920,setsar=1[outv]"

    # Padrao: gameplay_blurred_bg (fundo 9:16 desfocado + janela central configurada pelo preset)
    fg_crop_w = _even(
        min(src_w, src_h * active_preset.blur_fg_aspect_num / active_preset.blur_fg_aspect_den),
        120,
    )
    fg_x = max(0, (src_w - fg_crop_w) // 2)
    sigma = max(5, int(blur_sigma if blur_sigma is not None else active_preset.blur_sigma))
    y_expr = (
        "(H-h)/2"
        if active_preset.blur_fg_y_offset_px == 0
        else f"(H-h)/2{active_preset.blur_fg_y_offset_px:+d}"
    )
    return (
        f"[{input_v_label}]split=2[bv][fv];"
        f"[bv]scale=1080:1920:force_original_aspect_ratio=increase,"
        f"crop=1080:1920,gblur=sigma={sigma},setsar=1[bg];"
        f"[fv]crop={fg_crop_w}:{src_h}:{fg_x}:0,scale=1080:-2,setsar=1[fg];"
        f"[bg][fg]overlay=(W-w)/2:{y_expr}[outv]"
    )


def edit_approved_clip(
    clip: dict,
    vod_path: Path,
    layout_plan: VodLayoutPlan,
    settings: Settings,
    *,
    keep_segments: list[tuple[float, float]] | None = None,
    fps: int = 30,
    game: str = "generic",
    preset: GameEditPreset | None = None,
    normalize_audio: bool = True,
) -> Path:
    """Edita um clipe aprovado para vertical 1080x1920 SEM legendas (0 tokens)."""
    active_preset = preset or get_game_preset(game)
    clip_id = int(clip["id"])
    start_sec = float(clip["start_sec"])
    end_sec = float(clip["end_sec"])
    duration_sec = max(1.0, end_sec - start_sec)

    info = probe_video(vod_path)
    src_w, src_h = _even(info.width, 120), _even(info.height, 120)
    ffmpeg_exe = get_ffmpeg_path()

    slug = f"clip_{clip_id:03d}_{_slugify(str(clip.get('suggested_title') or clip.get('clip_type') or 'clipe'))}"
    out_dir = settings.edited_dir / str(clip["vod_id"])
    out_dir.mkdir(parents=True, exist_ok=True)
    output_mp4 = out_dir / f"{slug}_vertical.mp4"

    # Se houver segmentos de tempo morto dentro do clipe, trim+concat antes do layout vertical
    rel_keeps = (
        clip_keep_segments_for_range(keep_segments, start_sec, end_sec)
        if keep_segments
        else None
    )

    if rel_keeps and len(rel_keeps) > 1:
        trim_parts: list[str] = []
        v_labels: list[str] = []
        a_labels: list[str] = []
        for idx, (ks, ke) in enumerate(rel_keeps):
            trim_parts.append(f"[0:v]trim=start={ks:.3f}:end={ke:.3f},setpts=PTS-STARTPTS[tv{idx}]")
            if info.has_audio:
                trim_parts.append(f"[0:a]atrim=start={ks:.3f}:end={ke:.3f},asetpts=PTS-STARTPTS[ta{idx}]")
                a_labels.append(f"[ta{idx}]")
            v_labels.append(f"[tv{idx}]")
        if info.has_audio:
            trim_parts.append(f"{''.join(v_labels)}concat=n={len(rel_keeps)}:v=1:a=0[basev]")
            loud_filter = ",loudnorm=I=-14:TP=-1.5:LRA=11" if normalize_audio else ""
            trim_parts.append(
                f"{''.join(a_labels)}concat=n={len(rel_keeps)}:v=0:a=1{loud_filter}[basea]"
            )
            audio_map = "[basea]"
            audio_filter = []
        else:
            trim_parts.append(f"{''.join(v_labels)}concat=n={len(rel_keeps)}:v=1:a=0[basev]")
            audio_map = None
            audio_filter = []
        v_graph = _build_vertical_graph("basev", layout_plan, src_w, src_h, preset=active_preset)
        filter_complex = ";".join(trim_parts + [v_graph])
    else:
        filter_complex = _build_vertical_graph("0:v", layout_plan, src_w, src_h, preset=active_preset)
        audio_map = "0:a?" if info.has_audio else None
        audio_filter = ["-af", "loudnorm=I=-14:TP=-1.5:LRA=11"] if (info.has_audio and normalize_audio) else []

    def _run_cmd(codec_args: list[str]) -> subprocess.CompletedProcess[str]:
        cmd = [
            ffmpeg_exe,
            "-y",
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{start_sec:.3f}",
            "-t",
            f"{duration_sec:.3f}",
            "-i",
            str(vod_path),
            "-filter_complex",
            filter_complex,
            "-map",
            "[outv]",
        ]
        if audio_map:
            cmd.extend(["-map", audio_map, *audio_filter, "-c:a", "aac", "-b:a", "192k"])
        cmd.extend(
            [
                "-r",
                str(max(24, int(fps))),
                *codec_args,
                "-movflags",
                "+faststart",
                str(output_mp4),
            ]
        )
        return subprocess.run(cmd, capture_output=True, text=True)

    log_step(
        "2/4 Editor Vertical",
        f"Editando clipe #{clip_id} ({layout_plan.layout_mode} | preset={active_preset.style_name}, sem legenda)...",
        settings.logs_dir,
    )
    t0 = time.monotonic()
    res = _run_cmd(["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "23"]) if settings.use_nvenc else None
    if res is None or res.returncode != 0:
        if res is not None:
            logger.warning("NVENC indisponivel (%s); usando libx264.", res.stderr[-250:])
        res = _run_cmd(["-c:v", "libx264", "-preset", "veryfast", "-crf", "21"])

    if res.returncode != 0 or not output_mp4.exists():
        raise RuntimeError(f"Editor Vertical falhou no clipe #{clip_id}: {res.stderr[-400:]}")

    elapsed = time.monotonic() - t0
    update_clip_status(settings.db_path, clip_id, "edited", vertical_path=str(output_mp4))
    log_step(
        "2/4 Editor Vertical",
        f"Clipe #{clip_id} editado em {elapsed:.1f}s -> {output_mp4.name}",
        settings.logs_dir,
    )
    return output_mp4
