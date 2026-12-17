"""CLI principal do vod-gaming-editor: pipeline economico e rapido para VODs de 1h-8h."""

from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from rich.console import Console
from rich.table import Table

from agents.audio_quality import (
    AUDIO_PROFILES,
    LEVELING_STRENGTHS,
    analyze_audio_quality,
    process_video_audio,
)
from agents.dead_time_cutter import (
    cut_dead_time_video,
    detect_keep_segments,
    detect_keep_segments_for_clip,
    detect_keep_segments_for_clips,
)
from agents.layout_detector import detect_vod_layout
from agents.match_splitter import split_matches
from agents.quality_verifier import verify_rendered_clip
from agents.subtitle_sync import sync_and_burn_subtitles
from agents.vertical_editor import edit_approved_clip
from agents.vod_watcher import watch_vod_and_find_clips
from config import BASE_DIR, Settings, setup_logging
from core.game_presets import get_game_preset
from core.media import probe_video
from core.prompt_registry import (
    analyze_feedback_and_improve,
    get_prompt_history,
    rollback_prompt_version,
)
from core.skill_manager import sync_skill
from db import (
    approve_clips,
    compute_vod_id,
    get_agent_run_stats,
    get_clip,
    get_token_stats,
    get_vod,
    get_vod_dead_time,
    init_db,
    insert_clip,
    list_clips,
    list_matches,
    log_clip_metrics,
    reject_clips,
    update_clip_status,
    upsert_vod,
)
from llm_client import GeminiClient

console = Console()


def _register_vod(vod_path: Path, game: str, settings: Settings) -> str:
    if not vod_path.exists():
        raise FileNotFoundError(f"Arquivo de video nao encontrado: {vod_path}")
    vod_id = compute_vod_id(vod_path)
    info = probe_video(vod_path)
    upsert_vod(
        settings.db_path,
        vod_id=vod_id,
        source_path=str(vod_path.resolve()),
        title=vod_path.stem,
        game=game,
        duration_sec=info.duration_sec,
        width=info.width,
        height=info.height,
        fps=info.fps,
    )
    return vod_id


def _produce_approved_clips(
    settings: Settings,
    *,
    vod_id: str | None = None,
    clip_ids: list[int] | None = None,
    layout_override: str = "auto",
    cut_dead_time: bool = False,
    dead_time_mode: str | None = None,
    noise_db: float | None = None,
    min_silence_sec: float | None = None,
    llm_captions: bool = False,
    skip_subtitles: bool = False,
    watermark: str | None = None,
    normalize_audio: bool = True,
    audio_profile: str = "social",
    audio_mode: str = "auto",
    audio_strength: str = "balanced",
    verify_output: bool = True,
    workers: int = 1,
    quiet: bool = False,
) -> list[Path]:
    approved = list_clips(settings.db_path, vod_id=vod_id, status="approved")
    if clip_ids is not None:
        wanted = set(clip_ids)
        approved = [c for c in approved if int(c["id"]) in wanted]
    if not approved:
        if not quiet:
            console.print("[yellow]Nenhum clipe com status 'approved' para editar.[/yellow]")
        return []

    llm: GeminiClient | None = None
    if layout_override == "auto" or (llm_captions and not skip_subtitles):
        llm = GeminiClient(settings)

    has_explicit_dt_args = (
        (dead_time_mode is not None)
        or (noise_db is not None)
        or (min_silence_sec is not None)
    )

    def _process_one(clip: dict) -> Path | None:
        c_vod_id = str(clip["vod_id"])
        vod = get_vod(settings.db_path, c_vod_id)
        if not vod or not Path(vod["source_path"]).exists():
            if not quiet:
                console.print(f"[red]VOD fonte nao encontrado para clipe #{clip['id']}.[/red]")
            return None

        vod_path = Path(vod["source_path"])
        clip_game = str(vod.get("game") or "generic")
        preset = get_game_preset(clip_game)
        effective_layout_override = (
            preset.preferred_layout
            if (layout_override == "auto" and preset.preferred_layout)
            else layout_override
        )

        clip_start = float(clip["start_sec"])
        clip_end = float(clip["end_sec"])
        layout_plan = detect_vod_layout(
            vod_path,
            c_vod_id,
            settings=settings,
            llm=llm,
            layout_override=effective_layout_override,
            sample_sec=(clip_start + clip_end) * 0.5,
        )
        if (
            layout_override == "auto"
            and layout_plan.layout_mode == "gameplay_blurred_bg"
            and preset.no_facecam_layout != "gameplay_blurred_bg"
        ):
            layout_plan = layout_plan.model_copy(update={"layout_mode": preset.no_facecam_layout})

        keep_segs: list[tuple[float, float]] | None = None
        if cut_dead_time:
            cached_keep = None if has_explicit_dt_args else get_vod_dead_time(settings.db_path, c_vod_id)
            if cached_keep and any(
                min(clip_end, ke) - max(clip_start, ks) >= 0.35 for ks, ke in cached_keep
            ):
                keep_segs = cached_keep
            else:
                keep_segs = detect_keep_segments_for_clip(
                    vod_path,
                    clip_start,
                    clip_end,
                    settings=settings,
                    noise_db=noise_db if noise_db is not None else -35.0,
                    min_silence_sec=min_silence_sec if min_silence_sec is not None else 4.0,
                    mode=dead_time_mode or "audio_visual",  # type: ignore[arg-type]
                )

        vertical_mp4 = edit_approved_clip(
            clip,
            vod_path,
            layout_plan,
            settings,
            keep_segments=keep_segs,
            game=clip_game,
            preset=preset,
            normalize_audio=False,
        )
        if normalize_audio:
            process_video_audio(
                vertical_mp4,
                settings=settings,
                profile=audio_profile,
                mode=audio_mode,
                level_strength=audio_strength,
                verify_after=False,
            )
        active_watermark = watermark if watermark is not None else settings.channel_watermark
        has_overlay = bool((preset.show_hook_banner and clip.get("hook")) or (active_watermark and active_watermark.strip()))
        if skip_subtitles and not has_overlay:
            if verify_output:
                verify_rendered_clip(vertical_mp4, settings)
            if not quiet:
                console.print(f"[green]Clipe #{clip['id']} formatado (sem legenda):[/green] {vertical_mp4}")
            return vertical_mp4

        clip["vertical_path"] = str(vertical_mp4)
        final_mp4 = sync_and_burn_subtitles(
            clip,
            settings,
            llm=llm,
            use_llm_highlights=llm_captions and not skip_subtitles,
            game=clip_game,
            layout_mode=layout_plan.layout_mode,
            suppress_spoken_subtitles=skip_subtitles,
            watermark=watermark,
        )
        if verify_output:
            vr = verify_rendered_clip(final_mp4, settings)
            if not vr.passed and not quiet:
                console.print(f"[yellow]Aviso de verificacao no clipe #{clip['id']}:[/yellow] {', '.join(vr.issues)}")
        if not quiet:
            label = "formatado (overlay sem legenda falada)" if skip_subtitles else "finalizado"
            console.print(f"[green]Clipe #{clip['id']} {label}:[/green] {final_mp4}")
        return final_mp4

    eff_workers = max(1, int(workers))
    if eff_workers > 1 and len(approved) > 1:
        # Aquece o cache de layout sequencialmente por VOD antes de paralelizar FFmpeg/Whisper
        seen_vods: set[str] = set()
        for clip in approved:
            c_vod_id = str(clip["vod_id"])
            if c_vod_id in seen_vods:
                continue
            seen_vods.add(c_vod_id)
            vod = get_vod(settings.db_path, c_vod_id)
            if vod and Path(vod["source_path"]).exists():
                clip_game = str(vod.get("game") or "generic")
                preset = get_game_preset(clip_game)
                eff_lay = preset.preferred_layout if (layout_override == "auto" and preset.preferred_layout) else layout_override
                detect_vod_layout(
                    Path(vod["source_path"]),
                    c_vod_id,
                    settings=settings,
                    llm=llm,
                    layout_override=eff_lay,
                    sample_sec=(float(clip["start_sec"]) + float(clip["end_sec"])) * 0.5,
                )
        with ThreadPoolExecutor(max_workers=eff_workers) as pool:
            results = list(pool.map(_process_one, approved))
        return [p for p in results if p is not None]

    produced: list[Path] = []
    for clip in approved:
        res = _process_one(clip)
        if res is not None:
            produced.append(res)
    return produced


def _print_clips_table(clips: list[dict]) -> None:
    table = Table(title="Clipes no Pipeline")
    table.add_column("ID", style="cyan", justify="right")
    table.add_column("Status", style="magenta")
    table.add_column("Tipo")
    table.add_column("Score", justify="right")
    table.add_column("Tempo (s)")
    table.add_column("Titulo")
    table.add_column("Final MP4")

    for c in clips:
        table.add_row(
            str(c["id"]),
            str(c["status"]),
            str(c.get("clip_type") or ""),
            str(c.get("virality_score") or 0),
            f"{c['start_sec']:.1f}-{c['end_sec']:.1f}",
            str(c.get("suggested_title") or "")[:45],
            str(Path(c["final_path"]).name if c.get("final_path") else "-"),
        )
    console.print(table)


def cmd_process(args: argparse.Namespace, settings: Settings) -> int:
    vod_path = Path(args.vod_path)
    vod_id = _register_vod(vod_path, args.game, settings)
    llm = GeminiClient(settings)

    matches: list[dict] | None = None
    if args.split_matches:
        matches = split_matches(
            vod_path,
            vod_id,
            game=args.game,
            settings=settings,
            llm=llm,
            export_matches=args.export_matches,
        )

    candidates = watch_vod_and_find_clips(
        vod_path,
        vod_id,
        game=args.game,
        max_clips=args.max_clips,
        min_score=args.min_score,
        max_clip_sec=args.max_clip_sec,
        scan_mode=args.scan_mode,
        matches=matches,
        keep_segments=None,
        verify_visual=args.verify_visual,
        preview_candidates=args.preview_candidates,
        auto_approve=args.auto_approve,
        settings=settings,
        llm=llm,
    )

    if candidates:
        _print_clips_table(candidates)

    if args.auto_approve and candidates:
        _produce_approved_clips(
            settings,
            vod_id=vod_id,
            layout_override=args.layout,
            cut_dead_time=args.cut_dead_time,
            dead_time_mode=args.dead_time_mode,
            noise_db=args.noise_db,
            min_silence_sec=args.min_silence,
            llm_captions=args.llm_captions,
            skip_subtitles=args.no_subtitles,
            watermark=args.watermark,
            normalize_audio=not args.no_loudnorm,
            audio_profile=args.audio_profile,
            audio_mode=args.audio_mode,
            audio_strength=args.audio_strength,
            verify_output=not args.no_verify,
            workers=args.workers,
        )
    elif candidates:
        if args.cut_dead_time:
            detect_keep_segments_for_clips(
                vod_path,
                candidates,
                vod_id=vod_id,
                settings=settings,
                noise_db=args.noise_db,
                min_silence_sec=args.min_silence,
                mode=args.dead_time_mode,
            )
        dt_flag = " --cut-dead-time" if args.cut_dead_time else ""
        console.print(
            f"\n[bold]Proximo passo:[/bold] aprove os clipes desejados com "
            f"`approve <ids>` e rode `produce --vod-id {vod_id}{dt_flag}` (via run_editor.ps1 ou main.py)."
        )
    return 0


def cmd_split_matches(args: argparse.Namespace, settings: Settings) -> int:
    vod_path = Path(args.vod_path)
    vod_id = _register_vod(vod_path, args.game, settings)
    llm = GeminiClient(settings)
    matches = split_matches(
        vod_path,
        vod_id,
        game=args.game,
        settings=settings,
        llm=llm,
        export_matches=args.export_matches,
    )
    console.print_json(json.dumps(matches, ensure_ascii=False))
    return 0


def cmd_cut_dead_time(args: argparse.Namespace, settings: Settings) -> int:
    vod_path = Path(args.vod_path)
    vod_id = _register_vod(vod_path, "auto", settings)
    keep_segments = detect_keep_segments(
        vod_path,
        vod_id=vod_id,
        settings=settings,
        noise_db=args.noise_db,
        min_silence_sec=args.min_silence,
        mode=args.dead_time_mode,
    )
    console.print(f"[green]{len(keep_segments)} segmento(s) ativo(s) salvo(s) para VOD {vod_id}.[/green]")
    if args.out:
        out_mp4 = Path(args.out)
        cut_dead_time_video(vod_path, keep_segments, out_mp4, use_nvenc=settings.use_nvenc)
        console.print(f"[green]Video limpo exportado em:[/green] {out_mp4}")
    return 0


def cmd_watch(args: argparse.Namespace, settings: Settings) -> int:
    vod_path = Path(args.vod_path)
    vod_id = _register_vod(vod_path, args.game, settings)
    llm = GeminiClient(settings)
    matches = list_matches(settings.db_path, vod_id) or None
    candidates = watch_vod_and_find_clips(
        vod_path,
        vod_id,
        game=args.game,
        max_clips=args.max_clips,
        min_score=args.min_score,
        max_clip_sec=args.max_clip_sec,
        scan_mode=args.scan_mode,
        matches=matches,
        keep_segments=None,
        verify_visual=args.verify_visual,
        preview_candidates=args.preview_candidates,
        auto_approve=args.auto_approve,
        settings=settings,
        llm=llm,
    )
    if getattr(args, "json_output", False):
        console.print_json(json.dumps(candidates, ensure_ascii=False))
    else:
        _print_clips_table(candidates)
    return 0


def cmd_review(args: argparse.Namespace, settings: Settings) -> int:
    if args.reject_ids:
        tags = [t.strip() for t in (args.tags or "").split(",") if t.strip()]
        count = reject_clips(settings.db_path, [int(x) for x in args.reject_ids], tags=tags, note=args.note or "")
        if getattr(args, "json_output", False):
            console.print_json(json.dumps({"rejected": count, "tags": tags}, ensure_ascii=False))
        else:
            console.print(f"[yellow]{count} clipe(s) rejeitado(s) (tags={tags or ['nenhuma']}).[/yellow]")
        return 0

    clips = list_clips(settings.db_path, vod_id=args.vod_id, status=args.status)
    if getattr(args, "json_output", False):
        console.print_json(json.dumps(clips, ensure_ascii=False))
        return 0
    if not clips:
        console.print("[yellow]Nenhum clipe encontrado para revisao.[/yellow]")
        return 0
    _print_clips_table(clips)
    if args.list_only:
        return 0

    for c in clips:
        if c["status"] != "pending_review":
            continue
        console.print(
            f"\n[cyan]Clipe #{c['id']}[/cyan] ({c['start_sec']:.1f}s - {c['end_sec']:.1f}s) "
            f"| Score: {c['virality_score']} | {c['suggested_title']}\n"
            f"Gancho: {c['hook']}\nMotivo: {c['reason']}"
        )
        ans = input("[A]provar, [R]ejeitar, [P]ular, [Q]uit: ").strip().lower()
        if ans == "a":
            update_clip_status(settings.db_path, int(c["id"]), "approved")
        elif ans == "r":
            raw_tags = input("Tags de falha (opcional, ex: gancho_fraco,legenda_ruim): ").strip()
            tags = [t.strip() for t in raw_tags.split(",") if t.strip()]
            note = input("Nota curta (opcional): ").strip()
            reject_clips(settings.db_path, [int(c["id"])], tags=tags, note=note)
        elif ans == "q":
            break
    return 0


def cmd_approve(args: argparse.Namespace, settings: Settings) -> int:
    if args.all_pending:
        pending = list_clips(settings.db_path, vod_id=args.vod_id, status="pending_review")
        ids = [int(c["id"]) for c in pending]
    else:
        ids = [int(x) for x in args.clip_ids]
    count = approve_clips(settings.db_path, ids)
    console.print(f"[green]{count} clipe(s) aprovado(s).[/green]")
    return 0


def cmd_produce(args: argparse.Namespace, settings: Settings) -> int:
    as_json = bool(getattr(args, "json_output", False))
    produced = _produce_approved_clips(
        settings,
        vod_id=args.vod_id,
        layout_override=args.layout,
        cut_dead_time=args.cut_dead_time,
        dead_time_mode=args.dead_time_mode,
        noise_db=args.noise_db,
        min_silence_sec=args.min_silence,
        llm_captions=args.llm_captions,
        skip_subtitles=args.no_subtitles,
        watermark=args.watermark,
        normalize_audio=not args.no_loudnorm,
        audio_profile=args.audio_profile,
        audio_mode=args.audio_mode,
        audio_strength=args.audio_strength,
        verify_output=not args.no_verify,
        workers=args.workers,
        quiet=as_json,
    )
    if as_json:
        console.print_json(json.dumps({"produced": [str(p) for p in produced]}, ensure_ascii=False))
    return 0


def cmd_format_clip(args: argparse.Namespace, settings: Settings) -> int:
    clip_path = Path(args.clip_path)
    vod_id = _register_vod(clip_path, args.game, settings)
    vod = get_vod(settings.db_path, vod_id)
    if not vod:
        console.print(f"[red]Falha ao registrar clipe: {clip_path}[/red]")
        return 1

    duration_sec = float(vod["duration_sec"])
    start_sec = max(0.0, float(args.start))
    end_sec = duration_sec if args.end is None else min(float(args.end), duration_sec)
    if end_sec <= start_sec:
        console.print(
            f"[red]Intervalo invalido para formatacao: start={start_sec:.2f}s >= end={end_sec:.2f}s.[/red]"
        )
        return 1

    clip_id = insert_clip(
        settings.db_path,
        vod_id=vod_id,
        start_sec=start_sec,
        end_sec=end_sec,
        clip_type="existing_clip",
        virality_score=100,
        hook=args.hook.strip(),
        suggested_title=(args.title.strip() or clip_path.stem),
        reason="Formatacao direta via format-clip",
        status="approved",
    )
    as_json = bool(getattr(args, "json_output", False))
    produced = _produce_approved_clips(
        settings,
        vod_id=vod_id,
        clip_ids=[clip_id],
        layout_override=args.layout,
        cut_dead_time=args.cut_dead_time,
        dead_time_mode=args.dead_time_mode,
        noise_db=args.noise_db,
        min_silence_sec=args.min_silence,
        llm_captions=args.llm_captions,
        skip_subtitles=args.no_subtitles,
        watermark=args.watermark,
        normalize_audio=not args.no_loudnorm,
        audio_profile=args.audio_profile,
        audio_mode=args.audio_mode,
        audio_strength=args.audio_strength,
        verify_output=not args.no_verify,
        quiet=as_json,
    )
    if as_json:
        console.print_json(
            json.dumps({"clip_id": clip_id, "produced": [str(p) for p in produced]}, ensure_ascii=False)
        )
    return 0


def cmd_subtitle_clip(args: argparse.Namespace, settings: Settings) -> int:
    clip_path = Path(args.clip_path)
    vod_id = _register_vod(clip_path, args.game, settings)
    vod = get_vod(settings.db_path, vod_id)
    if not vod:
        console.print(f"[red]Falha ao registrar clipe: {clip_path}[/red]")
        return 1

    clip_id = insert_clip(
        settings.db_path,
        vod_id=vod_id,
        start_sec=0.0,
        end_sec=float(vod["duration_sec"]),
        clip_type="subtitle_only",
        virality_score=100,
        hook=args.hook.strip(),
        suggested_title=(args.title.strip() or clip_path.stem),
        reason="Legenda direta via subtitle-clip",
        status="approved",
    )
    clip = get_clip(settings.db_path, clip_id)
    if not clip:
        console.print(f"[red]Falha ao carregar clipe #{clip_id}.[/red]")
        return 1
    clip["vertical_path"] = str(clip_path.resolve())
    llm = GeminiClient(settings) if args.llm_captions else None
    normalize_audio = not getattr(args, "no_loudnorm", False)
    final_mp4 = sync_and_burn_subtitles(
        clip,
        settings,
        llm=llm,
        use_llm_highlights=args.llm_captions,
        game=args.game,
        force_subtitles=True,
        watermark=args.watermark,
        normalize_audio=normalize_audio,
    )
    console.print(f"[green]Clipe legendado finalizado:[/green] {final_mp4}")
    return 0


def cmd_detect_layout(args: argparse.Namespace, settings: Settings) -> int:
    video_path = Path(args.video_path)
    vod_id = _register_vod(video_path, "auto", settings)
    llm = GeminiClient(settings)
    plan = detect_vod_layout(
        video_path,
        vod_id,
        settings=settings,
        llm=llm,
        layout_override="auto",
        sample_sec=args.sample_sec,
    )
    console.print_json(json.dumps(plan.model_dump(), ensure_ascii=False))
    return 0


def cmd_audio_quality(args: argparse.Namespace, settings: Settings) -> int:
    video_path = Path(args.video_path)
    as_json = bool(getattr(args, "json_output", False))

    if args.analyze_only:
        report = analyze_audio_quality(
            video_path,
            profile=args.profile,
            target_lufs=args.target_lufs,
            true_peak=args.true_peak,
            target_lra=args.target_lra,
        )
        if as_json:
            console.print_json(json.dumps(report.to_dict(), ensure_ascii=False))
        else:
            table = Table(title=f"Analise de Audio: {video_path.name}")
            table.add_column("Metrica", style="cyan")
            table.add_column("Valor")
            if report.metrics:
                table.add_row("Integrated Loudness", f"{report.metrics.input_i:.2f} LUFS (alvo {report.target_lufs:.1f})")
                table.add_row("True Peak", f"{report.metrics.input_tp:.2f} dBTP (limite {report.true_peak:.1f})")
                table.add_row("Loudness Range (LRA)", f"{report.metrics.input_lra:.2f} LU (max {report.max_lra:.1f})")
            else:
                table.add_row("Faixa de Audio", "Ausente")
            table.add_row("Problemas", ", ".join(report.issues) if report.issues else "Nenhum")
            table.add_row("Acao Recomendada", report.recommended_mode)
            console.print(table)
        return 0

    if args.in_place:
        out_path = video_path
    elif args.out:
        out_path = Path(args.out)
    else:
        out_path = video_path.with_name(f"{video_path.stem}_audio{video_path.suffix or '.mp4'}")

    result = process_video_audio(
        video_path,
        output_path=out_path,
        settings=settings,
        profile=args.profile,
        mode=args.mode,
        target_lufs=args.target_lufs,
        true_peak=args.true_peak,
        target_lra=args.target_lra,
        level_strength=args.strength,
        verify_after=not args.no_verify,
    )
    if as_json:
        console.print_json(json.dumps(result.to_dict(), ensure_ascii=False))
        return 0

    table = Table(title=f"Qualidade de Audio: {video_path.name}")
    table.add_column("Etapa", style="cyan")
    table.add_column("LUFS", justify="right")
    table.add_column("True Peak", justify="right")
    table.add_column("LRA", justify="right")
    if result.before:
        table.add_row(
            "Antes",
            f"{result.before.input_i:.2f}",
            f"{result.before.input_tp:.2f} dBTP",
            f"{result.before.input_lra:.2f} LU",
        )
    if result.after:
        table.add_row(
            "Depois",
            f"{result.after.input_i:.2f}",
            f"{result.after.input_tp:.2f} dBTP",
            f"{result.after.input_lra:.2f} LU",
        )
    console.print(table)
    console.print(
        f"[green]Status:[/green] {result.status} | [green]Saida:[/green] {result.output_path}"
    )
    return 0


def cmd_stats(args: argparse.Namespace, settings: Settings) -> int:
    rows = get_token_stats(settings.db_path)
    run_rows = get_agent_run_stats(settings.db_path)
    if getattr(args, "json_output", False):
        console.print_json(json.dumps({"tokens": rows, "runs": run_rows}, ensure_ascii=False))
        return 0
    if rows:
        table = Table(title="Consumo de Tokens por Agente")
        table.add_column("Agente", style="cyan")
        table.add_column("Modelo")
        table.add_column("Chamadas", justify="right")
        table.add_column("Tokens In", justify="right")
        table.add_column("Tokens Out", justify="right")
        for r in rows:
            table.add_row(
                str(r["agent"]),
                str(r["model"]),
                str(r["calls"]),
                str(r["total_in"] or 0),
                str(r["total_out"] or 0),
            )
        console.print(table)
    else:
        console.print("[yellow]Nenhum consumo de tokens registrado ainda.[/yellow]")

    if run_rows:
        r_table = Table(title="Performance de Execucao por Agente")
        r_table.add_column("Agente", style="cyan")
        r_table.add_column("Execucoes", justify="right")
        r_table.add_column("Sucesso", justify="right")
        r_table.add_column("Latencia Media (ms)", justify="right")
        for r in run_rows:
            r_table.add_row(
                str(r["agent"]),
                str(r["runs"]),
                str(r["ok_runs"] or 0),
                str(int(r["avg_latency_ms"] or 0)),
            )
        console.print(r_table)
    return 0


def cmd_log_metrics(args: argparse.Namespace, settings: Settings) -> int:
    row_id = log_clip_metrics(
        settings.db_path,
        clip_id=args.clip_id,
        platform=args.platform,
        views=args.views,
        likes=args.likes,
        shares=args.shares,
        completion_pct=args.completion,
    )
    console.print(f"[green]Metricas registradas (#{row_id}) para clipe #{args.clip_id} ({args.platform}).[/green]")
    return 0


def cmd_self_improve(args: argparse.Namespace, settings: Settings) -> int:
    report = analyze_feedback_and_improve(settings.db_path, settings.base_dir, apply=args.apply)
    console.print_json(json.dumps(report, ensure_ascii=False))
    return 0


def cmd_prompt_history(args: argparse.Namespace, settings: Settings) -> int:
    items = get_prompt_history(settings.base_dir, args.agent)
    console.print_json(json.dumps(items, ensure_ascii=False))
    return 0


def cmd_prompt_rollback(args: argparse.Namespace, settings: Settings) -> int:
    cfg = rollback_prompt_version(settings.base_dir, args.agent, args.version)
    console.print(f"[green]Prompt de '{args.agent}' restaurado para {cfg['version']}.[/green]")
    return 0


def cmd_skill_sync(args: argparse.Namespace) -> int:
    res = sync_skill(BASE_DIR, check_only=args.check)
    console.print_json(json.dumps(res, ensure_ascii=False))
    if args.check and not res["in_sync"]:
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vod-gaming-editor",
        description="Pipeline multi-agente economico e rapido para VODs de games (1h-8h) -> Shorts/TikTok/Reels.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_proc = sub.add_parser("process", help="Pipeline completo configuravel (opcionais + watcher + aprovacao/edicao)")
    p_proc.add_argument("vod_path", help="Caminho do arquivo MP4/MKV")
    p_proc.add_argument("--game", default="auto", help="Jogo/preset (auto, lol, valorant, deadlock, generic ou presets/<jogo>.json)")
    p_proc.add_argument("--split-matches", action="store_true", help="Ativa Agente Opcional 1 (Separador de Partidas)")
    p_proc.add_argument("--export-matches", action="store_true", help="Exporta cada partida com -c copy")
    p_proc.add_argument(
        "--cut-dead-time",
        action="store_true",
        help="Ativa Agente Opcional 2 (Removedor de Tempo Morto) apos a descoberta de clipes",
    )
    p_proc.add_argument("--dead-time-mode", default="audio_visual", choices=["audio_visual", "audio_only"])
    p_proc.add_argument("--noise-db", type=float, default=-35.0)
    p_proc.add_argument("--min-silence", type=float, default=4.0)
    p_proc.add_argument("--scan-mode", default="hybrid", choices=["hybrid", "full"])
    p_proc.add_argument("--max-clips", type=int, default=8)
    p_proc.add_argument("--min-score", type=int, default=None)
    p_proc.add_argument(
        "--max-clip-sec",
        type=float,
        default=None,
        help="Duracao maxima de cada corte em segundos (padrao: 180)",
    )
    p_proc.add_argument("--verify-visual", action="store_true")
    p_proc.add_argument("--preview-candidates", action="store_true")
    p_proc.add_argument("--auto-approve", action="store_true", help="Aprova e ja edita na vertical + legenda")
    p_proc.add_argument(
        "--layout",
        default="auto",
        choices=["auto", "gameplay_facecam_split", "gameplay_blurred_bg", "gameplay_center_crop", "talking_head"],
    )
    p_proc.add_argument("--llm-captions", action="store_true", help="Usa Gemini para escolher destaques na legenda")
    p_proc.add_argument(
        "--no-subtitles",
        action="store_true",
        help="Pula a etapa de legendas quando usado com --auto-approve",
    )
    p_proc.add_argument("--watermark", default=None, help="Texto opcional de marca d'agua (ex: 'TTV /seu_canal')")
    p_proc.add_argument("--no-loudnorm", action="store_true", help="Desativa normalizacao de audio (-14 LUFS)")
    p_proc.add_argument("--audio-profile", default="social", choices=list(AUDIO_PROFILES.keys()), help="Perfil de audio (social, youtube, podcast, broadcast)")
    p_proc.add_argument("--audio-mode", default="auto", choices=["auto", "normalize", "level"], help="Modo do agente de audio (auto, normalize, level)")
    p_proc.add_argument("--audio-strength", default="balanced", choices=list(LEVELING_STRENGTHS.keys()), help="Intensidade do nivelamento dinamico")
    p_proc.add_argument("--no-verify", action="store_true", help="Pula verificacao pos-render e contact sheet")
    p_proc.add_argument("--workers", type=int, default=1, help="Numero de workers paralelos para editar/legendar clipes")

    p_split = sub.add_parser("split-matches", help="Executa apenas o Agente Opcional 1 (Separador de Partidas)")
    p_split.add_argument("vod_path")
    p_split.add_argument("--game", default="auto", help="Jogo/preset (auto, lol, valorant, deadlock, generic ou presets/<jogo>.json)")
    p_split.add_argument("--export-matches", action="store_true")

    p_dead = sub.add_parser("cut-dead-time", help="Executa apenas o Agente Opcional 2 (0 tokens)")
    p_dead.add_argument("vod_path")
    p_dead.add_argument("--dead-time-mode", default="audio_visual", choices=["audio_visual", "audio_only"])
    p_dead.add_argument("--noise-db", type=float, default=-35.0)
    p_dead.add_argument("--min-silence", type=float, default=4.0)
    p_dead.add_argument("--out", default="", help="Se informado, exporta o video limpo sem tempo morto")

    p_watch = sub.add_parser("watch", help="Executa apenas o VOD Watcher para encontrar clipes candidatos")
    p_watch.add_argument("vod_path")
    p_watch.add_argument("--game", default="auto")
    p_watch.add_argument("--scan-mode", default="hybrid", choices=["hybrid", "full"])
    p_watch.add_argument("--max-clips", type=int, default=8)
    p_watch.add_argument("--min-score", type=int, default=None)
    p_watch.add_argument(
        "--max-clip-sec",
        type=float,
        default=None,
        help="Duracao maxima de cada corte em segundos (padrao: 180)",
    )
    p_watch.add_argument("--verify-visual", action="store_true")
    p_watch.add_argument("--preview-candidates", action="store_true")
    p_watch.add_argument("--auto-approve", action="store_true")
    p_watch.add_argument("--json", dest="json_output", action="store_true", help="Imprime resultado em JSON")

    p_rev = sub.add_parser("review", help="Lista e revisa clipes candidatos no terminal")
    p_rev.add_argument("--vod-id", default=None)
    p_rev.add_argument("--status", default=None)
    p_rev.add_argument("--list", dest="list_only", action="store_true")
    p_rev.add_argument("--reject", dest="reject_ids", nargs="+", type=int, help="Rejeita clipes por ID")
    p_rev.add_argument("--tags", default="", help="Tags de falha separadas por virgula (ex: gancho_fraco,legenda_ruim)")
    p_rev.add_argument("--note", default="", help="Observacao opcional da rejeicao")
    p_rev.add_argument("--json", dest="json_output", action="store_true", help="Imprime resultado em JSON")

    p_app = sub.add_parser("approve", help="Aprova clipes por ID para irem ao Editor Vertical + Legenda")
    p_app.add_argument("clip_ids", nargs="*", help="IDs dos clipes")
    p_app.add_argument("--all-pending", action="store_true")
    p_app.add_argument("--vod-id", default=None)

    p_prod = sub.add_parser("produce", help="Roda Editor Vertical -> Subtitle Sync nos clipes aprovados")
    p_prod.add_argument("--vod-id", default=None)
    p_prod.add_argument(
        "--layout",
        default="auto",
        choices=["auto", "gameplay_facecam_split", "gameplay_blurred_bg", "gameplay_center_crop", "talking_head"],
    )
    p_prod.add_argument("--cut-dead-time", action="store_true")
    p_prod.add_argument("--dead-time-mode", default=None, choices=["audio_visual", "audio_only"])
    p_prod.add_argument("--noise-db", type=float, default=None)
    p_prod.add_argument("--min-silence", type=float, default=None)
    p_prod.add_argument("--llm-captions", action="store_true")
    p_prod.add_argument("--no-subtitles", action="store_true", help="Pula a etapa de legendas e gera apenas *_vertical.mp4")
    p_prod.add_argument("--watermark", default=None, help="Texto opcional de marca d'agua (ex: 'TTV /seu_canal')")
    p_prod.add_argument("--no-loudnorm", action="store_true", help="Desativa normalizacao de audio (-14 LUFS)")
    p_prod.add_argument("--audio-profile", default="social", choices=list(AUDIO_PROFILES.keys()), help="Perfil de audio (social, youtube, podcast, broadcast)")
    p_prod.add_argument("--audio-mode", default="auto", choices=["auto", "normalize", "level"], help="Modo do agente de audio (auto, normalize, level)")
    p_prod.add_argument("--audio-strength", default="balanced", choices=list(LEVELING_STRENGTHS.keys()), help="Intensidade do nivelamento dinamico")
    p_prod.add_argument("--no-verify", action="store_true", help="Pula verificacao pos-render e contact sheet")
    p_prod.add_argument("--workers", type=int, default=1, help="Numero de workers paralelos para editar/legendar clipes")
    p_prod.add_argument("--json", dest="json_output", action="store_true", help="Imprime resultado em JSON")

    p_fmt = sub.add_parser(
        "format-clip",
        help="Formata um clipe ja existente para vertical 9:16 (TikTok/Reels/Shorts), pulando o VOD Watcher",
    )
    p_fmt.add_argument("clip_path", help="Caminho do clipe MP4/MKV ja existente")
    p_fmt.add_argument("--game", default="auto", help="Jogo/preset (auto, lol, valorant, deadlock, generic ou presets/<jogo>.json)")
    p_fmt.add_argument(
        "--layout",
        default="auto",
        choices=["auto", "gameplay_facecam_split", "gameplay_blurred_bg", "gameplay_center_crop", "talking_head"],
    )
    p_fmt.add_argument("--no-subtitles", action="store_true", help="Pula a etapa de legendas e gera apenas *_vertical.mp4")
    p_fmt.add_argument("--cut-dead-time", action="store_true", help="Remove silencio e tempo morto interno do clipe")
    p_fmt.add_argument("--dead-time-mode", default="audio_visual", choices=["audio_visual", "audio_only"])
    p_fmt.add_argument("--noise-db", type=float, default=-35.0)
    p_fmt.add_argument("--min-silence", type=float, default=4.0)
    p_fmt.add_argument("--llm-captions", action="store_true", help="Usa Gemini para escolher destaques na legenda")
    p_fmt.add_argument("--start", type=float, default=0.0, help="Inicio opcional dentro do clipe (segundos)")
    p_fmt.add_argument("--end", type=float, default=None, help="Fim opcional dentro do clipe (segundos)")
    p_fmt.add_argument("--hook", default="", help="Texto opcional de gancho no topo (ex: Deadlock/Valorant)")
    p_fmt.add_argument("--watermark", default=None, help="Texto opcional de marca d'agua (ex: 'TTV /seu_canal')")
    p_fmt.add_argument("--title", default="", help="Titulo opcional para nomear o arquivo de saida")
    p_fmt.add_argument("--no-loudnorm", action="store_true", help="Desativa normalizacao de audio (-14 LUFS)")
    p_fmt.add_argument("--audio-profile", default="social", choices=list(AUDIO_PROFILES.keys()), help="Perfil de audio (social, youtube, podcast, broadcast)")
    p_fmt.add_argument("--audio-mode", default="auto", choices=["auto", "normalize", "level"], help="Modo do agente de audio (auto, normalize, level)")
    p_fmt.add_argument("--audio-strength", default="balanced", choices=list(LEVELING_STRENGTHS.keys()), help="Intensidade do nivelamento dinamico")
    p_fmt.add_argument("--no-verify", action="store_true", help="Pula verificacao pos-render e contact sheet")
    p_fmt.add_argument("--json", dest="json_output", action="store_true", help="Imprime resultado em JSON")

    p_sub = sub.add_parser(
        "subtitle-clip",
        help="Gera e queima legendas sincronizadas em um clipe existente sem recorte vertical",
    )
    p_sub.add_argument("clip_path", help="Caminho do clipe MP4/MKV")
    p_sub.add_argument("--game", default="auto", help="Jogo/preset (auto, lol, valorant, deadlock, generic ou presets/<jogo>.json)")
    p_sub.add_argument("--llm-captions", action="store_true", help="Usa Gemini para escolher destaques na legenda")
    p_sub.add_argument("--hook", default="", help="Texto opcional de gancho no topo nos primeiros segundos")
    p_sub.add_argument("--watermark", default=None, help="Texto opcional de marca d'agua (ex: 'TTV /seu_canal')")
    p_sub.add_argument("--title", default="", help="Titulo opcional do clipe")
    p_sub.add_argument("--no-loudnorm", action="store_true", help="Desativa normalizacao de audio (-14 LUFS)")
    p_sub.add_argument("--loudnorm", action="store_true", help=argparse.SUPPRESS)

    p_lay = sub.add_parser(
        "detect-layout",
        help="Detecta o layout e posicao da webcam em 1 frame do video",
    )
    p_lay.add_argument("video_path", help="Caminho do video MP4/MKV")
    p_lay.add_argument("--sample-sec", type=float, default=None, help="Segundo opcional para extrair o frame")

    p_aq = sub.add_parser(
        "audio-quality",
        help="Analisa, nivela dinamicamente e normaliza o volume de um video (0 tokens)",
    )
    p_aq.add_argument("video_path", help="Caminho do video MP4/MKV")
    p_aq.add_argument("--out", default="", help="Arquivo de saida (padrao: <nome>_audio.mp4)")
    p_aq.add_argument("--in-place", action="store_true", help="Substitui o arquivo original")
    p_aq.add_argument("--profile", default="social", choices=list(AUDIO_PROFILES.keys()), help="Perfil alvo (social, youtube, podcast, broadcast)")
    p_aq.add_argument("--mode", default="auto", choices=["auto", "normalize", "level"], help="Modo: auto, normalize ou level")
    p_aq.add_argument("--strength", default="balanced", choices=list(LEVELING_STRENGTHS.keys()), help="Forca do nivelamento (gentle, balanced, aggressive)")
    p_aq.add_argument("--target-lufs", type=float, default=None, help="Alvo customizado de LUFS (ex: -14.0)")
    p_aq.add_argument("--true-peak", type=float, default=None, help="Limite customizado de True Peak em dBTP (ex: -1.5)")
    p_aq.add_argument("--target-lra", type=float, default=None, help="Alvo customizado de Loudness Range (LRA)")
    p_aq.add_argument("--analyze-only", action="store_true", help="Apenas analisa e reporta metricas sem gravar arquivo")
    p_aq.add_argument("--no-verify", action="store_true", help="Nao mede o audio apos o processamento")
    p_aq.add_argument("--json", dest="json_output", action="store_true", help="Imprime resultado em JSON")

    p_stats = sub.add_parser("stats", help="Mostra consumo de tokens e performance por agente")
    p_stats.add_argument("--json", dest="json_output", action="store_true", help="Imprime resultado em JSON")

    p_met = sub.add_parser("log-metrics", help="Registra metricas pos-publicacao de um clipe")
    p_met.add_argument("--clip-id", type=int, required=True)
    p_met.add_argument("--platform", default="tiktok")
    p_met.add_argument("--views", type=int, default=0)
    p_met.add_argument("--likes", type=int, default=0)
    p_met.add_argument("--shares", type=int, default=0)
    p_met.add_argument("--completion", type=float, default=0.0)

    p_imp = sub.add_parser("self-improve", help="Analisa rejeicoes e metricas para evoluir prompts dos agentes")
    p_imp.add_argument("--apply", action="store_true", help="Aplica novas versoes de prompts (vN+1)")

    p_ph = sub.add_parser("prompt-history", help="Lista historico de versoes de prompt de um agente")
    p_ph.add_argument("--agent", required=True)

    p_pr = sub.add_parser("prompt-rollback", help="Restaura uma versao anterior do prompt de um agente")
    p_pr.add_argument("--agent", required=True)
    p_pr.add_argument("--version", required=True)

    p_sync = sub.add_parser("skill-sync", help="Sincroniza a skill global em ~/.agents/skills/vod-gaming-editor")
    p_sync.add_argument("--check", action="store_true")

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    settings = Settings.load()
    setup_logging(settings.logs_dir)
    init_db(settings.db_path)

    if args.command == "process":
        return cmd_process(args, settings)
    if args.command == "split-matches":
        return cmd_split_matches(args, settings)
    if args.command == "cut-dead-time":
        return cmd_cut_dead_time(args, settings)
    if args.command == "watch":
        return cmd_watch(args, settings)
    if args.command == "review":
        return cmd_review(args, settings)
    if args.command == "approve":
        return cmd_approve(args, settings)
    if args.command == "produce":
        return cmd_produce(args, settings)
    if args.command == "format-clip":
        return cmd_format_clip(args, settings)
    if args.command == "subtitle-clip":
        return cmd_subtitle_clip(args, settings)
    if args.command == "detect-layout":
        return cmd_detect_layout(args, settings)
    if args.command == "audio-quality":
        return cmd_audio_quality(args, settings)
    if args.command == "stats":
        return cmd_stats(args, settings)
    if args.command == "log-metrics":
        return cmd_log_metrics(args, settings)
    if args.command == "self-improve":
        return cmd_self_improve(args, settings)
    if args.command == "prompt-history":
        return cmd_prompt_history(args, settings)
    if args.command == "prompt-rollback":
        return cmd_prompt_rollback(args, settings)
    if args.command == "skill-sync":
        return cmd_skill_sync(args)
    return 1


if __name__ == "__main__":
    sys.exit(main())
