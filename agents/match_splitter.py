"""Agente Opcional 1 (Match Splitter): separa inicio e fim de partidas (LoL, Valorant, Deadlock, etc)."""

from __future__ import annotations

import logging
from pathlib import Path

from google.genai import types
from pydantic import BaseModel, Field

from config import Settings, log_step
from core.media import (
    build_contact_sheet,
    compute_visual_activity_profile,
    extract_stream_copy,
    probe_video,
)
from core.prompt_registry import format_agent_guidance
from db import replace_matches
from llm_client import GeminiClient

logger = logging.getLogger("vod_editor.match_splitter")

GAME_HINTS = {
    "lol": "League of Legends: Champion Select / Tela de Loading -> Summoner's Rift (HUD com minimapa no canto inferior direito e barras de vida) -> Victory/Defeat -> Lobby.",
    "valorant": "Valorant: Agent Select / Mapa loading -> Gameplay com HUD de armas/habilidades e placar no topo -> Match Summary / Lobby.",
    "deadlock": "Deadlock: Hero Select / Zipline inicial -> Gameplay em 3a pessoa com minimapa e almas no topo -> Post-game stats / Lobby.",
    "generic": "Jogo generico: transicoes claras entre lobby/menu/fila e gameplay ativo com HUD de partida.",
    "auto": "Identifique automaticamente o jogo (LoL, Valorant, Deadlock ou outro) e as transicoes entre lobby/fila, loading e partida ativa.",
}


class DetectedMatch(BaseModel):
    match_index: int = Field(ge=1, description="Numero sequencial da partida (1, 2, ...)")
    game: str = Field(description="Nome do jogo detectado (ex: lol, valorant, deadlock)")
    start_sec: float = Field(ge=0.0, description="Segundo aproximado de inicio da partida")
    end_sec: float = Field(ge=0.0, description="Segundo aproximado de fim da partida")
    label: str = Field(description="Rotulo curto (ex: Partida 1 - Summoner's Rift)")
    confidence: float = Field(ge=0.0, le=1.0, default=0.85)


class MatchSplitReport(BaseModel):
    detected_game: str = Field(description="Jogo principal identificado no VOD")
    matches: list[DetectedMatch] = Field(
        default_factory=list,
        description="Lista de partidas encontradas em ordem cronologica",
    )


def _select_sample_timestamps(duration_sec: float, motion_times, motion_scores, max_frames: int = 32) -> list[float]:
    """Combina amostragem uniforme com picos de mudanca visual (0 tokens)."""
    if duration_sec <= 5.0:
        return [max(0.0, duration_sec * 0.5)]

    # Base uniforme (garante cobertura de 1h a 8h)
    n_uniform = min(max_frames - 4, max(8, max_frames // 2))
    step = duration_sec / float(n_uniform + 1)
    samples = [round((i + 1) * step, 1) for i in range(n_uniform)]

    # Adiciona picos de transicao visual (lobby <-> loading <-> jogo)
    if len(motion_times) > 0 and len(motion_scores) > 0:
        import numpy as np

        order = np.argsort(motion_scores)[::-1]
        for idx in order:
            t = float(motion_times[idx])
            if all(abs(t - s) >= max(25.0, duration_sec / 60.0) for s in samples):
                samples.append(round(t, 1))
            if len(samples) >= max_frames:
                break

    samples = sorted(set(min(max(0.0, t), max(0.0, duration_sec - 0.5)) for t in samples))
    return samples[:max_frames]


def split_matches(
    vod_path: Path,
    vod_id: str,
    *,
    game: str = "auto",
    settings: Settings,
    llm: GeminiClient,
    export_matches: bool = False,
) -> list[dict]:
    """Detecta inicio e fim de partidas em VOD longo com custo minimo de tokens."""
    info = probe_video(vod_path)
    duration_sec = info.duration_sec
    if duration_sec <= 0:
        raise ValueError(f"Nao foi possivel determinar a duracao de {vod_path}")

    # Passo 1 (0 tokens): varredura visual ultraleve em 160x90
    sample_fps = 0.05 if duration_sec > 7200 else (0.1 if duration_sec > 1800 else 0.25)
    log_step(
        "MatchSplitter",
        f"Varrendo transicoes visuais em {vod_path.name} ({duration_sec / 60:.1f} min, fps={sample_fps})...",
        settings.logs_dir,
    )
    motion_times, motion_scores = compute_visual_activity_profile(vod_path, sample_fps=sample_fps)

    max_frames = 32 if duration_sec >= 3600 else 16
    timestamps = _select_sample_timestamps(duration_sec, motion_times, motion_scores, max_frames=max_frames)

    # Passo 2: monta 1 ou 2 contact sheets 4x4 (custo minimo de Visao)
    sheet_dir = settings.data_dir / "sheets" / vod_id
    sheet_dir.mkdir(parents=True, exist_ok=True)
    sheets: list[tuple[list[float], Path]] = []
    chunk_size = 16
    for idx in range(0, len(timestamps), chunk_size):
        chunk_ts = timestamps[idx : idx + chunk_size]
        sheet_path = sheet_dir / f"matches_{idx // chunk_size}.jpg"
        built = build_contact_sheet(vod_path, chunk_ts, sheet_path, cols=4, thumb_w=320, thumb_h=180)
        if built:
            sheets.append((chunk_ts, built))

    if not sheets:
        raise RuntimeError("Falha ao gerar contact sheets para separacao de partidas.")

    legend_lines: list[str] = []
    frame_num = 1
    for sheet_idx, (chunk_ts, _) in enumerate(sheets, start=1):
        legend_lines.append(f"Imagem {sheet_idx} (grade esquerda->direita, cima->baixo):")
        for ts in chunk_ts:
            mins, secs = divmod(int(ts), 60)
            hrs, mins = divmod(mins, 60)
            legend_lines.append(f"  Frame {frame_num}: {ts:.1f}s ({hrs:02d}:{mins:02d}:{secs:02d})")
            frame_num += 1

    hint = GAME_HINTS.get(game.lower(), GAME_HINTS["auto"])
    prompt = (
        "Voce e o Agente Separador de Partidas em VODs de games.\n"
        f"Duracao total do VOD: {duration_sec:.1f}s.\n"
        f"Dica de jogo: {hint}\n\n"
        "Cada imagem anexa e uma grade de frames ordenados da esquerda para direita, de cima para baixo.\n"
        "Legenda exata dos timestamps (em segundos):\n"
        + "\n".join(legend_lines)
        + "\n\nIdentifique cada partida (inicio quando o mapa/gameplay comeca, fim quando termina ou volta ao lobby).\n"
        "Ignore filas, menus e telas de pausa longas entre partidas. Se todo o video for 1 partida, retorne 1 partida."
    )
    guidance = format_agent_guidance(settings.base_dir, "match_splitter")
    if guidance:
        prompt = f"{prompt}\n\n{guidance}"

    parts: list = [types.Part.from_text(text=prompt)]
    for _, sheet_path in sheets:
        parts.append(types.Part.from_bytes(data=sheet_path.read_bytes(), mime_type="image/jpeg"))

    log_step("MatchSplitter", f"Validando partidas com {settings.model_fast}...", settings.logs_dir)
    report = llm.generate_multimodal_structured(
        agent_name="match_splitter",
        model=settings.model_fast,
        parts=parts,
        response_schema=MatchSplitReport,
        temperature=0.1,
        vod_id=vod_id,
    )

    normalized: list[dict] = []
    for idx, m in enumerate(sorted(report.matches, key=lambda x: x.start_sec), start=1):
        s = max(0.0, min(duration_sec, float(m.start_sec)))
        e = max(s, min(duration_sec, float(m.end_sec)))
        if e - s < 30.0:
            continue
        exported_path = ""
        if export_matches:
            out_mp4 = settings.matches_dir / vod_id / f"match_{idx:02d}.mp4"
            extract_stream_copy(vod_path, s, e, out_mp4)
            exported_path = str(out_mp4)
        normalized.append(
            {
                "match_index": idx,
                "game": m.game or report.detected_game,
                "start_sec": round(s, 2),
                "end_sec": round(e, 2),
                "label": m.label or f"Partida {idx}",
                "confidence": float(m.confidence),
                "exported_path": exported_path,
            }
        )

    if not normalized:
        normalized.append(
            {
                "match_index": 1,
                "game": report.detected_game or game,
                "start_sec": 0.0,
                "end_sec": round(duration_sec, 2),
                "label": "Partida 1 (VOD completo)",
                "confidence": 0.5,
                "exported_path": "",
            }
        )

    ids = replace_matches(settings.db_path, vod_id, normalized)
    for item, mid in zip(normalized, ids):
        item["id"] = mid

    log_step(
        "MatchSplitter",
        f"{len(normalized)} partida(s) detectada(s) ({report.detected_game}).",
        settings.logs_dir,
    )
    return normalized
