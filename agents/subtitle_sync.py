"""Agente Principal 3 (Subtitle Sync): roda POS-EDICAO vertical para sincronia 100% exata."""

from __future__ import annotations

import logging
import subprocess
import textwrap
import time
from pathlib import Path

from pydantic import BaseModel, Field

from config import Settings, get_ffmpeg_path, log_step
from core.game_presets import GameEditPreset, get_game_preset
from core.gaming_vocab import (
    ALL_GAMING_IMPACT_WORDS,
    get_impact_words,
    get_whisper_hotwords,
    get_whisper_prompt,
    normalize_gaming_words,
    normalize_token,
)
from core.media import probe_video
from core.prompt_registry import format_agent_guidance
from core.whisper_engine import transcribe_window
from db import update_clip_status
from llm_client import GeminiClient

logger = logging.getLogger("vod_editor.subtitle_sync")

_GAMING_IMPACT_WORDS = set(ALL_GAMING_IMPACT_WORDS)


_FILLER_WORDS = {
    "um",
    "uh",
    "uhh",
    "umm",
    "er",
    "ah",
    "hm",
    "hmm",
    "uhum",
}


class CaptionHighlightPlan(BaseModel):
    highlight_words: list[str] = Field(default_factory=list)


def _escape_ass_path_for_ffmpeg(ass_path: Path) -> str:
    """Escapa caminho Windows (C:\\...) para o filtro ass='...' do FFmpeg."""
    posix = ass_path.resolve().as_posix()
    return posix.replace(":", "\\:")


def _ass_time(seconds: float) -> str:
    cs_total = max(0, int(round(seconds * 100)))
    hours, rem = divmod(cs_total, 360000)
    minutes, rem = divmod(rem, 6000)
    secs, cs = divmod(rem, 100)
    return f"{hours}:{minutes:02d}:{secs:02d}.{cs:02d}"


def _srt_time(seconds: float) -> str:
    ms_total = max(0, int(round(seconds * 1000)))
    hours, rem = divmod(ms_total, 3600000)
    minutes, rem = divmod(rem, 60000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def _vtt_time(seconds: float) -> str:
    ms_total = max(0, int(round(seconds * 1000)))
    hours, rem = divmod(ms_total, 3600000)
    minutes, rem = divmod(rem, 60000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{ms:03d}"


def _build_chunks(
    words: list[dict],
    max_words: int = 3,
    max_chars: int = 20,
    drop_fillers: bool = True,
) -> list[dict]:
    chunks: list[dict] = []
    current: list[dict] = []
    current_chars = 0

    for w in words:
        token = str(w["word"]).strip()
        if not token:
            continue
        if drop_fillers:
            clean_tok = normalize_token(token)
            if clean_tok in _FILLER_WORDS:
                continue
        w_len = len(token)
        if current:
            gap = float(w["start"]) - float(current[-1]["end"])
            ends_sentence = current[-1]["word"].endswith((".", "!", "?", ","))
            if len(current) >= max_words or (current_chars + 1 + w_len) > max_chars or gap > 0.42 or ends_sentence:
                chunks.append({"words": current, "start": current[0]["start"], "end": current[-1]["end"]})
                current = []
                current_chars = 0
        current.append({"word": token, "start": float(w["start"]), "end": float(w["end"])})
        current_chars += w_len if len(current) == 1 else (1 + w_len)

    if current:
        chunks.append({"words": current, "start": current[0]["start"], "end": current[-1]["end"]})
    return chunks


def _local_highlight_words(
    words: list[dict],
    max_highlights: int = 10,
    *,
    game: str | None = None,
) -> set[str]:
    """Heuristica 0-tokens para destacar palavras de impacto e exclamacoes."""
    impact_words = get_impact_words(game)
    best_scores: dict[str, int] = {}
    for w in words:
        raw = str(w["word"]).strip()
        clean = normalize_token(raw)
        if len(clean) < 3 and clean not in impact_words:
            continue
        score = 0
        if clean in impact_words:
            score += 5
        if raw.endswith(("!", "?")):
            score += 3
        if len(clean) >= 7:
            score += 2
        if score > best_scores.get(clean, 0):
            best_scores[clean] = score
    ordered = sorted(best_scores.items(), key=lambda item: item[1], reverse=True)
    return {w for w, _ in ordered[:max_highlights]}


def _wrap_hook_text(text: str, max_chars_per_line: int = 24) -> str:
    """Quebra textos longos de Hook em linhas para caber com folga em 1080px."""
    lines = textwrap.wrap(text.strip(), width=max(12, max_chars_per_line), break_long_words=False)
    return r"\N".join(lines) if lines else text.strip()


def generate_ass_file(
    words: list[dict],
    output_ass_path: Path,
    *,
    hook_title: str | None = None,
    highlight_words: set[str] | None = None,
    margin_v: int | None = None,
    font_family: str | None = None,
    font_size: int | None = None,
    preset: GameEditPreset | None = None,
    layout_mode: str = "gameplay_blurred_bg",
    clip_duration_sec: float | None = None,
    watermark: str | None = None,
    force_subtitles: bool = False,
    karaoke: bool = True,
) -> Path:
    """Gera arquivo .ass estilizado (1080x1920) conforme o preset do jogo."""
    output_ass_path.parent.mkdir(parents=True, exist_ok=True)
    active_preset = preset or get_game_preset("generic")
    raw_highlights = (
        highlight_words
        if highlight_words is not None
        else _local_highlight_words(words, game=active_preset.game)
    )
    highlights = {normalize_token(h) for h in raw_highlights if normalize_token(h)}

    eff_font = font_family or active_preset.subtitle_font
    eff_size = font_size or active_preset.subtitle_font_size
    if active_preset.game == "valorant" and layout_mode != "gameplay_facecam_split":
        eff_align = active_preset.subtitle_fallback_alignment
        eff_margin_v = margin_v if margin_v is not None else active_preset.subtitle_fallback_margin_v
    else:
        eff_align = active_preset.subtitle_alignment
        eff_margin_v = margin_v if margin_v is not None else active_preset.subtitle_margin_v

    h_italic = -1 if active_preset.hook_italic else 0

    header = "\n".join(
        [
            "[Script Info]",
            "ScriptType: v4.00+",
            "PlayResX: 1080",
            "PlayResY: 1920",
            "WrapStyle: 0",
            "ScaledBorderAndShadow: yes",
            "",
            "[V4+ Styles]",
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
            "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
            "Alignment, MarginL, MarginR, MarginV, Encoding",
            f"Style: Default,{eff_font},{eff_size},&H00FFFFFF,&H0000FFFF,&H00000000,&H64000000,"
            f"-1,0,0,0,100,100,0,0,1,{active_preset.subtitle_outline},{active_preset.subtitle_shadow},"
            f"{eff_align},80,80,{eff_margin_v},1",
            f"Style: Hook,{active_preset.hook_font},{active_preset.hook_font_size},{active_preset.hook_color},"
            f"&H00FFFFFF,&H00000000,&H80000000,-1,{h_italic},0,0,100,100,0,0,1,4,3,8,60,60,"
            f"{active_preset.hook_margin_v},1",
            f"Style: Watermark,Arial,36,&H33FFFFFF,&H00FFFFFF,&H00000000,&H64000000,"
            f"-1,0,0,0,100,100,0,0,1,2,1,2,60,60,{active_preset.watermark_margin_v},1",
            "",
            "[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        ]
    )

    events: list[str] = []
    if active_preset.show_hook_banner and hook_title:
        clean_hook = hook_title.replace("{", "").replace("}", "").strip()
        if active_preset.hook_uppercase:
            clean_hook = clean_hook.upper()
        if clean_hook:
            wrapped_hook = _wrap_hook_text(clean_hook, max_chars_per_line=22 if active_preset.hook_font_size >= 60 else 28)
            hook_end = (
                active_preset.hook_duration_sec
                if active_preset.hook_duration_sec is not None
                else (clip_duration_sec or 30.0)
            )
            events.append(f"Dialogue: 1,{_ass_time(0.0)},{_ass_time(hook_end)},Hook,,0,0,0,,{wrapped_hook}")

    if watermark and watermark.strip():
        clean_wm = watermark.replace("{", "").replace("}", "").strip()
        wm_end = clip_duration_sec or 60.0
        events.append(f"Dialogue: 1,{_ass_time(0.0)},{_ass_time(wm_end)},Watermark,,0,0,0,,{clean_wm}")

    if words and (active_preset.burn_spoken_subtitles or force_subtitles):
        chunks = _build_chunks(
            words,
            max_words=active_preset.subtitle_max_words,
            max_chars=active_preset.subtitle_max_chars,
        )
        for chunk in chunks:
            c_words = chunk["words"]
            if karaoke and len(c_words) > 0:
                for idx_w, active_w in enumerate(c_words):
                    w_start = float(active_w["start"])
                    next_start = (
                        float(c_words[idx_w + 1]["start"])
                        if idx_w + 1 < len(c_words)
                        else float(chunk["end"])
                    )
                    w_end = max(w_start + 0.04, next_start, float(active_w["end"]))
                    tokens_fmt: list[str] = []
                    for j_w, w in enumerate(c_words):
                        tok = w["word"].replace("{", "").replace("}", "")
                        clean = normalize_token(tok)
                        is_active = j_w == idx_w
                        is_impact = clean in highlights
                        if is_active or is_impact:
                            disp = tok.upper() if (is_impact or active_preset.subtitle_all_caps) else tok
                            scale_tag = r"{\fscx108\fscy108}" if is_active else ""
                            italic_open = r"{\i1}" if active_preset.subtitle_highlight_italic else ""
                            italic_close = r"{\i0}" if active_preset.subtitle_highlight_italic else ""
                            scale_reset = r"{\fscx100\fscy100}" if is_active else ""
                            tokens_fmt.append(
                                f"{scale_tag}{italic_open}{{\\c{active_preset.subtitle_highlight_color}}}"
                                f"{disp}"
                                f"{{\\c&H00FFFFFF&}}{italic_close}{scale_reset}"
                            )
                        else:
                            tokens_fmt.append(tok.upper() if active_preset.subtitle_all_caps else tok)
                    line_text = " ".join(tokens_fmt)
                    events.append(
                        f"Dialogue: 0,{_ass_time(w_start)},{_ass_time(w_end)},Default,,0,0,0,,{line_text}"
                    )
            else:
                tokens_fmt = []
                for w in c_words:
                    tok = w["word"].replace("{", "").replace("}", "")
                    clean = normalize_token(tok)
                    if clean in highlights:
                        hl_tok = tok.upper()
                        if active_preset.subtitle_highlight_italic:
                            tokens_fmt.append(
                                f"{{\\i1}}{{\\c{active_preset.subtitle_highlight_color}}}{hl_tok}{{\\c&H00FFFFFF&}}{{\\i0}}"
                            )
                        else:
                            tokens_fmt.append(
                                f"{{\\c{active_preset.subtitle_highlight_color}}}{hl_tok}{{\\c&H00FFFFFF&}}"
                            )
                    else:
                        tokens_fmt.append(tok.upper() if active_preset.subtitle_all_caps else tok)
                line_text = " ".join(tokens_fmt)
                events.append(
                    f"Dialogue: 0,{_ass_time(chunk['start'])},{_ass_time(chunk['end'])},Default,,0,0,0,,{line_text}"
                )

    output_ass_path.write_text(header + "\n" + "\n".join(events) + "\n", encoding="utf-8")
    return output_ass_path


def generate_srt_file(
    words: list[dict],
    output_srt_path: Path,
    *,
    max_words: int = 4,
    max_chars: int = 24,
) -> Path:
    """Exporta legenda sidecar .srt a partir dos tokens word-level."""
    output_srt_path.parent.mkdir(parents=True, exist_ok=True)
    chunks = _build_chunks(words, max_words=max_words, max_chars=max_chars)
    blocks: list[str] = []
    for idx, ch in enumerate(chunks, start=1):
        text = " ".join(str(w["word"]).strip() for w in ch["words"] if str(w["word"]).strip())
        if not text:
            continue
        blocks.append(f"{idx}\n{_srt_time(ch['start'])} --> {_srt_time(ch['end'])}\n{text}")
    output_srt_path.write_text("\n\n".join(blocks) + ("\n" if blocks else ""), encoding="utf-8")
    return output_srt_path


def generate_vtt_file(
    words: list[dict],
    output_vtt_path: Path,
    *,
    max_words: int = 4,
    max_chars: int = 24,
) -> Path:
    """Exporta legenda sidecar .vtt (WebVTT) a partir dos tokens word-level."""
    output_vtt_path.parent.mkdir(parents=True, exist_ok=True)
    chunks = _build_chunks(words, max_words=max_words, max_chars=max_chars)
    blocks: list[str] = ["WEBVTT"]
    for ch in chunks:
        text = " ".join(str(w["word"]).strip() for w in ch["words"] if str(w["word"]).strip())
        if not text:
            continue
        blocks.append(f"{_vtt_time(ch['start'])} --> {_vtt_time(ch['end'])}\n{text}")
    output_vtt_path.write_text("\n\n".join(blocks) + "\n", encoding="utf-8")
    return output_vtt_path


def burn_ass_onto_vertical(
    vertical_mp4: Path,
    ass_path: Path,
    final_mp4: Path,
    *,
    use_nvenc: bool = True,
    normalize_audio: bool = False,
) -> Path:
    """Queima a legenda .ass no MP4 vertical copiando o audio (-c:a copy) ou normalizando (-14 LUFS)."""
    final_mp4.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg_exe = get_ffmpeg_path()
    escaped_ass = _escape_ass_path_for_ffmpeg(ass_path)
    audio_args = (
        ["-af", "loudnorm=I=-14:TP=-1.5:LRA=11", "-c:a", "aac", "-b:a", "192k"]
        if normalize_audio
        else ["-c:a", "copy"]
    )

    def _run(codec_args: list[str]) -> subprocess.CompletedProcess[str]:
        cmd = [
            ffmpeg_exe,
            "-y",
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(vertical_mp4),
            "-vf",
            f"ass='{escaped_ass}'",
            *codec_args,
            *audio_args,
            "-movflags",
            "+faststart",
            str(final_mp4),
        ]
        return subprocess.run(cmd, capture_output=True, text=True)

    res = _run(["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "23"]) if use_nvenc else None
    if res is None or res.returncode != 0:
        res = _run(["-c:v", "libx264", "-preset", "veryfast", "-crf", "21"])
    if res.returncode != 0 or not final_mp4.exists():
        raise RuntimeError(f"SubtitleSync falhou ao queimar legenda em {final_mp4.name}: {res.stderr[-400:]}")
    return final_mp4


def sync_and_burn_subtitles(
    clip: dict,
    settings: Settings,
    *,
    llm: GeminiClient | None = None,
    use_llm_highlights: bool = False,
    words_override: list[dict] | None = None,
    game: str = "generic",
    layout_mode: str = "gameplay_blurred_bg",
    force_subtitles: bool = False,
    suppress_spoken_subtitles: bool = False,
    watermark: str | None = None,
    normalize_audio: bool = False,
) -> Path:
    """Transcreve o video ja editado na vertical, gera .ass sincronizado e renderiza *_final.mp4."""
    clip_id = int(clip["id"])
    vertical_path_str = clip.get("vertical_path") or ""
    if not vertical_path_str or not Path(vertical_path_str).exists():
        raise FileNotFoundError(
            f"Clipe #{clip_id} precisa passar pelo Vertical Editor antes do Subtitle Sync."
        )
    vertical_mp4 = Path(vertical_path_str)
    preset = get_game_preset(game)
    active_watermark = watermark if watermark is not None else settings.channel_watermark
    clip_dur = probe_video(vertical_mp4).duration_sec

    final_dir = settings.final_dir / str(clip["vod_id"])
    final_dir.mkdir(parents=True, exist_ok=True)
    stem = vertical_mp4.stem.replace("_vertical", "")
    ass_path = final_dir / f"{stem}.ass"
    final_mp4 = final_dir / f"{stem}_final.mp4"

    t0 = time.monotonic()
    should_burn_spoken = (preset.burn_spoken_subtitles or force_subtitles) and not suppress_spoken_subtitles
    has_overlay = bool((preset.show_hook_banner and clip.get("hook")) or (active_watermark and active_watermark.strip()))
    if not should_burn_spoken:
        if has_overlay:
            log_step(
                "3/4 Subtitle Sync",
                f"Aplicando overlay do preset '{preset.style_name}' no clipe #{clip_id} (sem legenda falada)...",
                settings.logs_dir,
            )
            generate_ass_file(
                [],
                ass_path,
                hook_title=clip.get("hook") or None,
                preset=preset,
                layout_mode=layout_mode,
                clip_duration_sec=clip_dur,
                watermark=active_watermark,
                force_subtitles=False,
            )
            burn_ass_onto_vertical(
                vertical_mp4,
                ass_path,
                final_mp4,
                use_nvenc=settings.use_nvenc,
                normalize_audio=normalize_audio,
            )
            update_clip_status(
                settings.db_path,
                clip_id,
                "subtitled",
                ass_path=str(ass_path),
                final_path=str(final_mp4),
            )
            return final_mp4

        log_step(
            "3/4 Subtitle Sync",
            f"Preset '{preset.style_name}' dispensa legenda falada no clipe #{clip_id}; finalizando rapido.",
            settings.logs_dir,
        )
        final_mp4.write_bytes(vertical_mp4.read_bytes())
        update_clip_status(settings.db_path, clip_id, "subtitled", final_path=str(final_mp4))
        return final_mp4

    if words_override is not None:
        words = words_override
    else:
        log_step(
            "3/4 Subtitle Sync",
            f"Transcrevendo clipe vertical #{clip_id} para sincronia exata (0 tokens)...",
            settings.logs_dir,
        )
        segs = transcribe_window(
            vertical_mp4,
            start_sec=0.0,
            duration_sec=None,
            model_size=settings.whisper_model,
            language=settings.language,
            word_timestamps=True,
            offset_to_vod=False,
            initial_prompt=get_whisper_prompt(game, language=settings.language),
            hotwords=get_whisper_hotwords(game),
        )
        words = normalize_gaming_words(
            [w for seg in segs for w in (seg.get("words") or [])],
            game=game,
        )

    if not words:
        if has_overlay:
            generate_ass_file(
                [],
                ass_path,
                hook_title=clip.get("hook") or None,
                preset=preset,
                layout_mode=layout_mode,
                clip_duration_sec=clip_dur,
                watermark=active_watermark,
                force_subtitles=False,
            )
            burn_ass_onto_vertical(
                vertical_mp4,
                ass_path,
                final_mp4,
                use_nvenc=settings.use_nvenc,
                normalize_audio=normalize_audio,
            )
            update_clip_status(
                settings.db_path,
                clip_id,
                "subtitled",
                ass_path=str(ass_path),
                final_path=str(final_mp4),
            )
            return final_mp4

        # Se nao houver fala no clipe (ex: highlight puramente visual/musica), copia sem erro
        log_step(
            "3/4 Subtitle Sync",
            f"Nenhuma fala detectada no clipe #{clip_id}; finalizando sem legenda.",
            settings.logs_dir,
        )
        final_mp4.write_bytes(vertical_mp4.read_bytes())
        update_clip_status(settings.db_path, clip_id, "subtitled", final_path=str(final_mp4))
        return final_mp4

    highlights = _local_highlight_words(words, game=game)
    if use_llm_highlights and llm is not None:
        text = " ".join(str(w["word"]) for w in words)
        guidance = format_agent_guidance(settings.base_dir, "subtitle_sync")
        sub_prompt = (
            f"Jogo/contexto: {game}. Escolha ate 10 palavras de maior impacto (girias, calls, habilidades, "
            f"abates ou reacoes) para destacar:\n{text}"
        )
        if guidance:
            sub_prompt = f"{sub_prompt}\n\n{guidance}"
        plan = llm.generate_structured(
            agent_name="subtitle_sync",
            model=settings.model_fast,
            prompt=sub_prompt,
            response_schema=CaptionHighlightPlan,
            temperature=0.1,
            vod_id=clip.get("vod_id"),
            clip_id=clip_id,
        )
        highlights.update(normalize_token(w) for w in plan.highlight_words if normalize_token(w))

    generate_ass_file(
        words,
        ass_path,
        hook_title=clip.get("hook") or None,
        highlight_words=highlights,
        preset=preset,
        layout_mode=layout_mode,
        clip_duration_sec=clip_dur,
        watermark=active_watermark,
        force_subtitles=force_subtitles,
    )
    srt_path = final_dir / f"{stem}.srt"
    vtt_path = final_dir / f"{stem}.vtt"
    generate_srt_file(
        words,
        srt_path,
        max_words=preset.subtitle_max_words,
        max_chars=preset.subtitle_max_chars,
    )
    generate_vtt_file(
        words,
        vtt_path,
        max_words=preset.subtitle_max_words,
        max_chars=preset.subtitle_max_chars,
    )
    burn_ass_onto_vertical(
        vertical_mp4,
        ass_path,
        final_mp4,
        use_nvenc=settings.use_nvenc,
        normalize_audio=normalize_audio,
    )

    elapsed = time.monotonic() - t0
    update_clip_status(
        settings.db_path,
        clip_id,
        "subtitled",
        ass_path=str(ass_path),
        final_path=str(final_mp4),
    )
    log_step(
        "3/4 Subtitle Sync",
        f"Clipe #{clip_id} legendado em {elapsed:.1f}s -> {final_mp4.name}",
        settings.logs_dir,
    )
    return final_mp4
