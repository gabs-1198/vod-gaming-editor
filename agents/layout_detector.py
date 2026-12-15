"""Detector de layout (1 unico frame por VOD, cacheado no SQLite -> ~258 tokens por VOD)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Literal

from google.genai import types
from pydantic import BaseModel, Field

from config import Settings, log_step
from core.media import extract_single_frame, probe_video
from core.prompt_registry import format_agent_guidance
from db import get_vod_layout, save_vod_layout
from llm_client import GeminiClient

logger = logging.getLogger("vod_editor.layout_detector")

LayoutMode = Literal[
    "gameplay_facecam_split",
    "gameplay_blurred_bg",
    "gameplay_center_crop",
    "talking_head",
]


class NormalizedBox(BaseModel):
    x: float = Field(ge=0.0, le=1.0)
    y: float = Field(ge=0.0, le=1.0)
    w: float = Field(ge=0.05, le=1.0)
    h: float = Field(ge=0.05, le=1.0)


class VodLayoutPlan(BaseModel):
    layout_mode: LayoutMode = Field(
        description=(
            "gameplay_facecam_split: jogo na tela + webcam do streamer no canto; "
            "gameplay_blurred_bg: jogo em tela cheia sem webcam; "
            "gameplay_center_crop: jogo centralizado sem bordas; "
            "talking_head: apenas pessoa falando na camera"
        )
    )
    webcam_box: NormalizedBox | None = Field(
        default=None,
        description="Caixa normalizada da webcam se layout_mode == gameplay_facecam_split",
    )
    speaker_cx: float = Field(default=0.5, ge=0.0, le=1.0)
    summary: str = Field(default="")


def detect_vod_layout(
    vod_path: Path,
    vod_id: str,
    *,
    settings: Settings,
    llm: GeminiClient | None = None,
    layout_override: str | None = None,
    sample_sec: float | None = None,
) -> VodLayoutPlan:
    """Retorna o layout do VOD usando override (0 tokens), cache SQLite (0 tokens) ou 1 frame."""
    if layout_override and layout_override != "auto":
        return VodLayoutPlan(
            layout_mode=layout_override,  # type: ignore[arg-type]
            summary=f"Override manual: {layout_override}",
        )

    cached = get_vod_layout(settings.db_path, vod_id)
    if cached:
        return VodLayoutPlan.model_validate(cached)

    if llm is None:
        return VodLayoutPlan(layout_mode="gameplay_blurred_bg", summary="Fallback sem LLM")

    info = probe_video(vod_path)
    ts = sample_sec if sample_sec is not None else max(1.0, info.duration_sec * 0.35)
    frame_jpg = settings.data_dir / "sheets" / vod_id / "layout_sample.jpg"
    extracted = extract_single_frame(vod_path, ts, frame_jpg, width=640)
    if not extracted:
        return VodLayoutPlan(layout_mode="gameplay_blurred_bg", summary="Fallback sem frame")

    prompt = (
        "Analise este frame de um VOD de game para edicao vertical (1080x1920):\n"
        "- Se houver webcam/facecam do streamer em algum canto + jogo ao fundo, use 'gameplay_facecam_split' "
        "e informe webcam_box [x,y,w,h] normalizado (0.0-1.0) estritamente dentro da webcam.\n"
        "- Se houver apenas gameplay sem webcam, use 'gameplay_blurred_bg'.\n"
        "- Se for apenas pessoa falando na camera sem jogo, use 'talking_head' e informe speaker_cx."
    )
    guidance = format_agent_guidance(settings.base_dir, "layout_detector")
    if guidance:
        prompt = f"{prompt}\n\n{guidance}"
    log_step("LayoutDetector", f"Detectando layout em 1 frame ({settings.model_fast})...", settings.logs_dir)
    plan = llm.generate_multimodal_structured(
        agent_name="layout_detector",
        model=settings.model_fast,
        parts=[
            types.Part.from_text(text=prompt),
            types.Part.from_bytes(data=extracted.read_bytes(), mime_type="image/jpeg"),
        ],
        response_schema=VodLayoutPlan,
        temperature=0.1,
        vod_id=vod_id,
    )
    save_vod_layout(settings.db_path, vod_id, plan.model_dump())
    return plan
