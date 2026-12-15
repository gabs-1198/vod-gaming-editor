"""Perfis automaticos de edicao vertical (TikTok/Shorts/Reels) por jogo."""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass
from pathlib import Path

logger = logging.getLogger("vod_editor.game_presets")


@dataclass(frozen=True)
class GameEditPreset:
    game: str
    style_name: str
    preferred_layout: str | None
    no_facecam_layout: str
    facecam_position: str = "top"
    facecam_height_px: int = 768
    divider_color: str | None = None
    divider_height_px: int = 0
    blur_fg_aspect_num: int = 80
    blur_fg_aspect_den: int = 63
    blur_fg_y_offset_px: int = 0
    blur_sigma: int = 24
    burn_spoken_subtitles: bool = True
    subtitle_font: str = "Arial"
    subtitle_font_size: int = 58
    subtitle_alignment: int = 2
    subtitle_margin_v: int = 260
    subtitle_fallback_alignment: int = 2
    subtitle_fallback_margin_v: int = 460
    subtitle_max_words: int = 3
    subtitle_max_chars: int = 20
    subtitle_all_caps: bool = True
    subtitle_highlight_italic: bool = False
    subtitle_highlight_color: str = "&H0000FFFF&"
    subtitle_outline: int = 4
    subtitle_shadow: int = 2
    show_hook_banner: bool = True
    hook_duration_sec: float | None = 3.2
    hook_font: str = "Arial"
    hook_font_size: int = 64
    hook_italic: bool = False
    hook_uppercase: bool = True
    hook_color: str = "&H0000E6FF&"
    hook_margin_v: int = 140
    watermark_margin_v: int = 90


_LOL_PRESET = GameEditPreset(
    game="lol",
    style_name="ilha_das_lendas",
    preferred_layout=None,
    no_facecam_layout="gameplay_center_crop",
    facecam_position="top",
    facecam_height_px=768,
    divider_color="#7B3FE4",
    divider_height_px=4,
    blur_fg_aspect_num=80,
    blur_fg_aspect_den=63,
    blur_fg_y_offset_px=0,
    blur_sigma=24,
    burn_spoken_subtitles=True,
    subtitle_font="Arial",
    subtitle_font_size=66,
    subtitle_alignment=2,
    subtitle_margin_v=520,
    subtitle_fallback_alignment=2,
    subtitle_fallback_margin_v=460,
    subtitle_max_words=3,
    subtitle_max_chars=18,
    subtitle_all_caps=False,
    subtitle_highlight_italic=False,
    subtitle_highlight_color="&H0000FFFF&",
    subtitle_outline=5,
    subtitle_shadow=3,
    show_hook_banner=False,
    hook_duration_sec=3.2,
    hook_font="Arial",
    hook_font_size=64,
    hook_italic=False,
    hook_uppercase=True,
    hook_color="&H0000E6FF&",
    hook_margin_v=140,
    watermark_margin_v=90,
)

_VALORANT_PRESET = GameEditPreset(
    game="valorant",
    style_name="tck10",
    preferred_layout=None,
    no_facecam_layout="gameplay_center_crop",
    facecam_position="top",
    facecam_height_px=820,
    divider_color=None,
    divider_height_px=0,
    blur_fg_aspect_num=80,
    blur_fg_aspect_den=63,
    blur_fg_y_offset_px=0,
    blur_sigma=24,
    burn_spoken_subtitles=True,
    subtitle_font="Arial",
    subtitle_font_size=62,
    subtitle_alignment=8,
    subtitle_margin_v=760,
    subtitle_fallback_alignment=2,
    subtitle_fallback_margin_v=460,
    subtitle_max_words=4,
    subtitle_max_chars=22,
    subtitle_all_caps=False,
    subtitle_highlight_italic=True,
    subtitle_highlight_color="&H0044FF00&",
    subtitle_outline=5,
    subtitle_shadow=2,
    show_hook_banner=True,
    hook_duration_sec=2.8,
    hook_font="Arial",
    hook_font_size=64,
    hook_italic=False,
    hook_uppercase=True,
    hook_color="&H0000E6FF&",
    hook_margin_v=140,
    watermark_margin_v=90,
)

_DEADLOCK_PRESET = GameEditPreset(
    game="deadlock",
    style_name="pinnkpawz",
    preferred_layout="gameplay_blurred_bg",
    no_facecam_layout="gameplay_blurred_bg",
    facecam_position="top",
    facecam_height_px=730,
    divider_color=None,
    divider_height_px=0,
    blur_fg_aspect_num=1,
    blur_fg_aspect_den=1,
    blur_fg_y_offset_px=36,
    blur_sigma=28,
    burn_spoken_subtitles=False,
    subtitle_font="Georgia",
    subtitle_font_size=54,
    subtitle_alignment=2,
    subtitle_margin_v=300,
    subtitle_fallback_alignment=2,
    subtitle_fallback_margin_v=460,
    subtitle_max_words=3,
    subtitle_max_chars=18,
    subtitle_all_caps=False,
    subtitle_highlight_italic=False,
    subtitle_highlight_color="&H0000FFFF&",
    subtitle_outline=2,
    subtitle_shadow=3,
    show_hook_banner=True,
    hook_duration_sec=None,
    hook_font="Georgia",
    hook_font_size=52,
    hook_italic=True,
    hook_uppercase=False,
    hook_color="&H00E8D4FF&",
    hook_margin_v=175,
    watermark_margin_v=160,
)

_GENERIC_PRESET = GameEditPreset(
    game="generic",
    style_name="default",
    preferred_layout=None,
    no_facecam_layout="gameplay_blurred_bg",
    facecam_position="top",
    facecam_height_px=730,
    divider_color=None,
    divider_height_px=0,
    blur_fg_aspect_num=80,
    blur_fg_aspect_den=63,
    blur_fg_y_offset_px=0,
    blur_sigma=24,
    burn_spoken_subtitles=True,
    subtitle_font="Arial",
    subtitle_font_size=58,
    subtitle_alignment=2,
    subtitle_margin_v=300,
    subtitle_fallback_alignment=2,
    subtitle_fallback_margin_v=460,
    subtitle_max_words=3,
    subtitle_max_chars=20,
    subtitle_all_caps=True,
    subtitle_highlight_italic=False,
    subtitle_highlight_color="&H0000FFFF&",
    subtitle_outline=4,
    subtitle_shadow=2,
    show_hook_banner=True,
    hook_duration_sec=3.2,
    hook_font="Arial",
    hook_font_size=64,
    hook_italic=False,
    hook_uppercase=True,
    hook_color="&H0000E6FF&",
    hook_margin_v=140,
    watermark_margin_v=90,
)

_PRESETS: dict[str, GameEditPreset] = {
    "lol": _LOL_PRESET,
    "league": _LOL_PRESET,
    "valorant": _VALORANT_PRESET,
    "val": _VALORANT_PRESET,
    "deadlock": _DEADLOCK_PRESET,
}

_DEFAULT_PRESETS_DIR = Path(__file__).resolve().parent.parent / "presets"


def _load_custom_presets(presets_dir: Path | None = None) -> dict[str, GameEditPreset]:
    """Carrega presets JSON customizados de presets/*.json sem precisar editar codigo."""
    target_dir = presets_dir or _DEFAULT_PRESETS_DIR
    custom: dict[str, GameEditPreset] = {}
    if not target_dir.exists() or not target_dir.is_dir():
        return custom

    base_fields = asdict(_GENERIC_PRESET)
    valid_keys = set(base_fields.keys())
    for json_file in sorted(target_dir.glob("*.json")):
        try:
            raw = json.loads(json_file.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                continue
            aliases = raw.pop("aliases", [])
            game_key = str(raw.get("game") or json_file.stem).strip().lower()
            merged = dict(base_fields)
            for k, v in raw.items():
                if k in valid_keys:
                    merged[k] = v
            merged["game"] = game_key
            merged.setdefault("style_name", game_key)
            preset = GameEditPreset(**merged)
            custom[game_key] = preset
            if isinstance(aliases, list):
                for alias in aliases:
                    a_key = str(alias).strip().lower()
                    if a_key:
                        custom[a_key] = preset
        except Exception as exc:
            logger.warning("Ignorando preset customizado invalido (%s): %s", json_file.name, exc)
    return custom


def get_game_preset(game: str | None, presets_dir: Path | None = None) -> GameEditPreset:
    """Retorna o preset de edicao para o jogo informado (priorizando presets/*.json)."""
    key = (game or "").strip().lower()
    if not key:
        return _GENERIC_PRESET
    custom = _load_custom_presets(presets_dir)
    if key in custom:
        return custom[key]
    return _PRESETS.get(key, _GENERIC_PRESET)
