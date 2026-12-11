"""Agente Principal 1 (VOD Watcher): analisa VODs de 1h a 8h com minimo de tokens e acha clipes virais."""

from __future__ import annotations

import logging
import math
from pathlib import Path
from typing import Literal

from google.genai import types
from pydantic import BaseModel, Field

from config import Settings, log_step
from core.media import (
    build_contact_sheet,
    compute_audio_rms_profile,
    extract_stream_copy,
    find_audio_hotspots,
    probe_video,
)
from core.prompt_registry import format_agent_guidance
from core.whisper_engine import transcribe_window
from db import insert_clip
from llm_client import GeminiClient

logger = logging.getLogger("vod_editor.vod_watcher")

ClipCategory = Literal["jogada_boa", "engracado", "viral", "clutch", "rage"]


class VodClipCandidate(BaseModel):
    start_sec: float = Field(ge=0.0, description="Segundo inicial exato no VOD")
    end_sec: float = Field(ge=0.0, description="Segundo final exato no VOD")
    clip_type: ClipCategory = Field(description="Categoria: jogada_boa, engracado, viral, clutch ou rage")
    virality_score: int = Field(ge=0, le=100, description="Nota de potencial viral de 0 a 100")
    hook: str = Field(description="Frase curta de gancho dos primeiros 3 segundos (max 60 chars)")
    suggested_title: str = Field(description="Titulo curto para Shorts/TikTok/Reels (max 70 chars)")
    reason: str = Field(description="Por que esse momento funciona como clipe")


class VodHighlightsReport(BaseModel):
    clips: list[VodClipCandidate] = Field(
        default_factory=list,
        description="Melhores clipes encontrados nos blocos analisados, ordenados do melhor para o pior",
    )


class VisualVerifyResult(BaseModel):
    approved: bool = Field(description="True se as imagens mostram gameplay/acao/reacao real e nao tela parada/menu")
    adjusted_score: int = Field(ge=0, le=100, description="Nota ajustada apos ver os frames")
    note: str = Field(description="Observacao curta")


def _format_hms(seconds: float) -> str:
    total = max(0, int(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def _build_hotspot_windows(
    vod_path: Path,
    duration_sec: float,
    *,
    matches: list[dict] | None,
    keep_segments: list[tuple[float, float]] | None,
    settings: Settings,
    max_clip_sec: float = 180.0,
) -> list[tuple[float, float, float, int | None]]:
    """Seleciona janelas de pico energetico (0 tokens) respeitando partidas e tempo morto."""
    window_dur = max(55.0, float(max_clip_sec))
    log_step("1/4 VOD Watcher", "Calculando perfil de energia de audio em streaming (0 tokens)...", settings.logs_dir)
    times, rms_db = compute_audio_rms_profile(vod_path, window_sec=0.5, chunk_sec=30.0)

    # Se Dead-Time Cutter rodou, zera energia fora de keep_segments para nao escolher lobby/silencio
    if keep_segments and len(times) > 0:
        import numpy as np

        keep_mask = np.zeros(len(times), dtype=bool)
        for ks, ke in keep_segments:
            keep_mask |= (times >= ks) & (times <= ke)
        rms_db = np.where(keep_mask, rms_db, -90.0)

    windows_with_match: list[tuple[float, float, float, int | None]] = []
    if matches:
        total_match_dur = sum(max(1.0, float(m["end_sec"]) - float(m["start_sec"])) for m in matches)
        total_budget = max(4, min(42, int(math.ceil((total_match_dur / 3600.0) * settings.max_hotspots_per_hour))))
        for m in matches:
            ms, me = float(m["start_sec"]), float(m["end_sec"])
            share = max(2, int(round(total_budget * ((me - ms) / total_match_dur))))
            spots = find_audio_hotspots(
                times,
                rms_db,
                duration_sec,
                max_windows=share,
                window_dur=window_dur,
                min_gap=35.0,
                region=(ms, me),
            )
            for s, e, score_db in spots:
                windows_with_match.append((s, e, score_db, m.get("id")))
    else:
        total_budget = max(4, min(42, int(math.ceil((duration_sec / 3600.0) * settings.max_hotspots_per_hour))))
        spots = find_audio_hotspots(
            times,
            rms_db,
            duration_sec,
            max_windows=total_budget,
            window_dur=window_dur,
            min_gap=35.0,
        )
        for s, e, score_db in spots:
            windows_with_match.append((s, e, score_db, None))

    # Fallback para videos muito curtos ou silenciosos
    if not windows_with_match and duration_sec > 5.0:
        windows_with_match.append((0.0, min(duration_sec, window_dur), -30.0, matches[0].get("id") if matches else None))

    log_step(
        "1/4 VOD Watcher",
        f"{len(windows_with_match)} janela(s) de hotspot selecionadas (0 tokens).",
        settings.logs_dir,
    )
    return windows_with_match


def _transcribe_hotspots(
    vod_path: Path,
    windows: list[tuple[float, float, float, int | None]],
    *,
    scan_mode: Literal["hybrid", "full"],
    duration_sec: float,
    settings: Settings,
) -> list[dict]:
    """Transcreve localmente apenas os hotspots (hybrid) ou o VOD inteiro (full)."""
    blocks: list[dict] = []
    if scan_mode == "full":
        log_step(
            "1/4 VOD Watcher",
            f"Modo full: transcrevendo VOD completo com Whisper '{settings.whisper_model}'...",
            settings.logs_dir,
        )
        segs = transcribe_window(
            vod_path,
            start_sec=0.0,
            duration_sec=duration_sec,
            model_size=settings.whisper_model,
            language=settings.language,
            word_timestamps=False,
            offset_to_vod=True,
        )
        for seg in segs:
            if seg.get("text"):
                blocks.append(
                    {
                        "start": seg["start"],
                        "end": seg["end"],
                        "text": seg["text"],
                        "peak_db": -20.0,
                        "match_id": None,
                    }
                )
        return blocks

    log_step(
        "1/4 VOD Watcher",
        f"Modo hybrid: transcrevendo {len(windows)} janela(s) com Whisper '{settings.whisper_model}' (0 tokens)...",
        settings.logs_dir,
    )
    for idx, (ws, we, peak_db, match_id) in enumerate(windows, start=1):
        segs = transcribe_window(
            vod_path,
            start_sec=ws,
            duration_sec=max(5.0, we - ws),
            model_size=settings.whisper_model,
            language=settings.language,
            word_timestamps=False,
            offset_to_vod=True,
        )
        joined = " ".join(f"[{s['start']:.0f}s] {s['text']}" for s in segs if s.get("text")).strip()
        if not joined:
            joined = "(pico de audio/acao sem fala clara)"
        blocks.append(
            {
                "window_idx": idx,
                "start": ws,
                "end": we,
                "peak_db": peak_db,
                "match_id": match_id,
                "text": joined,
            }
        )
    return blocks


def watch_vod_and_find_clips(
    vod_path: Path,
    vod_id: str,
    *,
    game: str = "auto",
    max_clips: int = 8,
    min_score: int | None = None,
    max_clip_sec: float | None = None,
    scan_mode: Literal["hybrid", "full"] = "hybrid",
    matches: list[dict] | None = None,
    keep_segments: list[tuple[float, float]] | None = None,
    verify_visual: bool = False,
    preview_candidates: bool = False,
    auto_approve: bool = False,
    settings: Settings,
    llm: GeminiClient,
) -> list[dict]:
    """Assiste o VOD (1h-8h) e salva os melhores clipes candidatos no SQLite."""
    info = probe_video(vod_path)
    duration_sec = info.duration_sec
    threshold = min_score if min_score is not None else settings.min_virality_score
    clip_max_sec = max(15.0, float(max_clip_sec if max_clip_sec is not None else settings.max_clip_sec))

    windows = _build_hotspot_windows(
        vod_path,
        duration_sec,
        matches=matches,
        keep_segments=keep_segments,
        settings=settings,
        max_clip_sec=clip_max_sec,
    )
    blocks = _transcribe_hotspots(
        vod_path,
        windows,
        scan_mode=scan_mode,
        duration_sec=duration_sec,
        settings=settings,
    )

    if not blocks:
        log_step("1/4 VOD Watcher", "Nenhum bloco com fala/energia encontrado.", settings.logs_dir)
        return []

    # Envia em no maximo 2 batches compactos para gastar o minimo de tokens possivel
    batch_size = 24 if scan_mode == "hybrid" else 120
    all_candidates: list[VodClipCandidate] = []
    for b_start in range(0, len(blocks), batch_size):
        batch = blocks[b_start : b_start + batch_size]
        compact_lines = [
            f"[{b['start']:.1f}s-{b['end']:.1f}s | pico={b['peak_db']:.1f}dB] {b['text']}"
            for b in batch
        ]
        guidance = format_agent_guidance(settings.base_dir, "vod_watcher")
        guidance_block = f"\n\n{guidance}" if guidance else ""
        prompt = (
            "Voce e o Curador de Clipes Virais de Games (TikTok / Shorts / Reels).\n"
            f"Jogo: {game}. Duracao total do VOD: {_format_hms(duration_sec)} ({duration_sec:.0f}s).\n"
            f"Encontre ate {max_clips} melhores clipes (a partir de 10s, podendo ir ate {int(clip_max_sec)}s se necessario) entre os blocos abaixo.\n"
            "Priorize: jogada_boa (clutch, outplay, ace), engracado (risadas, fail), viral (reacao forte), rage.\n"
            "Regras:\n"
            "- Use timestamps reais em segundos [start_sec, end_sec] dentro dos blocos.\n"
            "- Defina livremente a duracao ideal de cada clipe para reter o maximo de engajamento do inicio ao desfecho, sem cortes artificiais e sem enrolacao morta.\n"
            "- Nao corte antes do desfecho da jogada ou da piada.\n"
            "- Titulo e gancho curtos e diretos em PT-BR."
            f"{guidance_block}\n\n"
            "Blocos:\n" + "\n".join(compact_lines)
        )
        log_step(
            "1/4 VOD Watcher",
            f"Classificando {len(batch)} blocos com {settings.model_fast}...",
            settings.logs_dir,
        )
        report = llm.generate_structured(
            agent_name="vod_watcher",
            model=settings.model_fast,
            prompt=prompt,
            response_schema=VodHighlightsReport,
            temperature=0.25,
            vod_id=vod_id,
        )
        all_candidates.extend(report.clips)

    # Deduplica e filtra por score/duracao
    all_candidates.sort(key=lambda c: c.virality_score, reverse=True)
    accepted: list[dict] = []
    for cand in all_candidates:
        s = max(0.0, min(duration_sec, float(cand.start_sec)))
        e = max(s, min(duration_sec, float(cand.end_sec)))
        dur = e - s
        if dur < 10.0 or dur > clip_max_sec:
            continue
        if cand.virality_score < threshold:
            continue
        if any(abs(s - a["start_sec"]) < 15.0 for a in accepted):
            continue

        score = int(cand.virality_score)
        if verify_visual:
            sheet_path = settings.data_dir / "sheets" / vod_id / f"verify_{len(accepted)+1}.jpg"
            ts_list = [round(s + (dur * f), 2) for f in (0.1, 0.3, 0.5, 0.7, 0.85, 0.95)]
            built = build_contact_sheet(vod_path, ts_list, sheet_path, cols=3, thumb_w=320, thumb_h=180)
            if built:
                v_prompt = (
                    f"Verifique este clipe ({cand.clip_type}): {cand.suggested_title}.\n"
                    "Se for apenas menu/fila/tela parada, approved=false. Se tiver gameplay ou reacao real, approved=true."
                )
                v_res = llm.generate_multimodal_structured(
                    agent_name="vod_watcher_verify",
                    model=settings.model_fast,
                    parts=[
                        types.Part.from_text(text=v_prompt),
                        types.Part.from_bytes(data=built.read_bytes(), mime_type="image/jpeg"),
                    ],
                    response_schema=VisualVerifyResult,
                    temperature=0.1,
                    vod_id=vod_id,
                )
                if not v_res.approved:
                    continue
                score = v_res.adjusted_score

        match_id = None
        if matches:
            mid = (s + e) * 0.5
            for m in matches:
                if float(m["start_sec"]) <= mid <= float(m["end_sec"]):
                    match_id = m.get("id")
                    break

        preview_path = ""
        if preview_candidates:
            prev_mp4 = settings.previews_dir / vod_id / f"cand_{len(accepted)+1:02d}.mp4"
            extract_stream_copy(vod_path, s, e, prev_mp4)
            preview_path = str(prev_mp4)

        status = "approved" if auto_approve else "pending_review"
        clip_id = insert_clip(
            settings.db_path,
            vod_id=vod_id,
            match_id=match_id,
            start_sec=round(s, 2),
            end_sec=round(e, 2),
            clip_type=cand.clip_type,
            virality_score=score,
            hook=cand.hook,
            suggested_title=cand.suggested_title,
            reason=cand.reason,
            preview_path=preview_path,
            status=status,
        )
        accepted.append(
            {
                "id": clip_id,
                "vod_id": vod_id,
                "match_id": match_id,
                "start_sec": round(s, 2),
                "end_sec": round(e, 2),
                "clip_type": cand.clip_type,
                "virality_score": score,
                "hook": cand.hook,
                "suggested_title": cand.suggested_title,
                "reason": cand.reason,
                "preview_path": preview_path,
                "status": status,
            }
        )
        if len(accepted) >= max_clips:
            break

    log_step(
        "1/4 VOD Watcher",
        f"{len(accepted)} clipe(s) salvos como '{'approved' if auto_approve else 'pending_review'}'.",
        settings.logs_dir,
    )
    return accepted
