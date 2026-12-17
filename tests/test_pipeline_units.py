"""Testes automatizados do pipeline vod-gaming-editor sem gastar tokens de API."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import agents.vod_watcher as vod_watcher
import main as cli_main
import numpy as np

from agents.audio_quality import analyze_audio_quality, process_video_audio
from agents.dead_time_cutter import cut_dead_time_video, detect_keep_segments, remap_timestamp
from agents.layout_detector import NormalizedBox, VodLayoutPlan, detect_vod_layout
from agents.match_splitter import DetectedMatch, MatchSplitReport, split_matches
from agents.quality_verifier import verify_rendered_clip
from agents.subtitle_sync import (
    CaptionHighlightPlan,
    generate_ass_file,
    generate_srt_file,
    generate_vtt_file,
    sync_and_burn_subtitles,
)
from agents.vertical_editor import _build_vertical_graph, edit_approved_clip
from agents.vod_watcher import VodClipCandidate, VodHighlightsReport, watch_vod_and_find_clips
from config import Settings, get_ffmpeg_path
from core.game_presets import get_game_preset
from core.media import (
    VideoInfo,
    build_contact_sheet,
    compute_audio_rms_profile,
    compute_visual_activity_profile,
    find_audio_hotspots,
    probe_video,
)
from core.prompt_registry import (
    analyze_feedback_and_improve,
    format_agent_guidance,
    get_prompt_history,
    rollback_prompt_version,
    save_prompt_version,
)
from core.skill_manager import sync_skill
from db import (
    approve_clips,
    get_clip,
    get_token_stats,
    init_db,
    insert_clip,
    list_clip_metrics,
    list_clips,
    log_clip_metrics,
    log_token_usage,
    reject_clips,
    upsert_vod,
)


def _create_synthetic_vod(out_mp4: Path) -> Path:
    """Cria um MP4 16:9 de 12s com 4s alto + 4s silencio parado + 4s alto."""
    ffmpeg_exe = get_ffmpeg_path()
    # 3 segmentos concatenados:
    # [0-4s]: cor vermelha + tom 440Hz (-6dB)
    # [4-8s]: cor preta parada + silencio
    # [8-12s]: cor azul + tom 880Hz (-6dB)
    filter_complex = (
        "color=c=red:s=640x360:d=4,drawbox=x=50:y=50:w=120:h=120:color=yellow:t=fill[v0];"
        "color=c=black:s=640x360:d=4[v1];"
        "color=c=blue:s=640x360:d=4,drawbox=x=250:y=100:w=160:h=160:color=white:t=fill[v2];"
        "sine=frequency=440:duration=4,volume=0.5[a0];"
        "anullsrc=r=44100:cl=mono:d=4[a1];"
        "sine=frequency=880:duration=4,volume=0.5[a2];"
        "[v0][a0][v1][a1][v2][a2]concat=n=3:v=1:a=1[outv][outa]"
    )
    cmd = [
        ffmpeg_exe,
        "-y",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-filter_complex",
        filter_complex,
        "-map",
        "[outv]",
        "-map",
        "[outa]",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-c:a",
        "aac",
        str(out_mp4),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0 or not out_mp4.exists():
        raise RuntimeError(f"Falha ao criar video sintetico: {res.stderr}")
    return out_mp4


class TestVodGamingEditorPipeline(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory(prefix="vod_test_")
        self.root = Path(self.tmp_dir.name)
        self.settings = Settings.load(base_dir=self.root)
        init_db(self.settings.db_path)
        self.vod_path = _create_synthetic_vod(self.root / "synthetic_vod.mp4")

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_media_probe_rms_hotspots_and_contact_sheet(self) -> None:
        info = probe_video(self.vod_path)
        self.assertGreaterEqual(info.duration_sec, 11.0)
        self.assertEqual(info.width, 640)
        self.assertEqual(info.height, 360)
        self.assertTrue(info.has_audio)

        times, rms_db = compute_audio_rms_profile(self.vod_path, window_sec=0.5)
        self.assertGreater(len(times), 18)
        self.assertEqual(len(times), len(rms_db))

        spots = find_audio_hotspots(times, rms_db, info.duration_sec, max_windows=2, window_dur=12.0)
        self.assertGreaterEqual(len(spots), 1)

        m_times, m_scores = compute_visual_activity_profile(self.vod_path, sample_fps=1.0)
        self.assertGreater(len(m_times), 5)
        self.assertEqual(len(m_times), len(m_scores))

        sheet = build_contact_sheet(
            self.vod_path,
            [1.0, 5.0, 9.0, 11.0],
            self.root / "sheet.jpg",
            cols=2,
            thumb_w=160,
            thumb_h=90,
        )
        self.assertIsNotNone(sheet)
        self.assertTrue(sheet.exists())

    def test_dead_time_cutter_removes_silent_middle(self) -> None:
        keep = detect_keep_segments(
            self.vod_path,
            vod_id="vod1",
            settings=self.settings,
            noise_db=-30.0,
            min_silence_sec=2.0,
            padding_sec=0.2,
            mode="audio_visual",
        )
        # Deve detectar 2 blocos ativos (0-4s e 8-12s), pulando o silencio de 4-8s
        self.assertEqual(len(keep), 2)
        remapped = remap_timestamp(9.0, keep)
        self.assertGreater(remapped, 4.0)
        self.assertLess(remapped, 7.8)

        clean_mp4 = cut_dead_time_video(self.vod_path, keep, self.root / "clean.mp4", use_nvenc=False)
        self.assertTrue(clean_mp4.exists())
        clean_info = probe_video(clean_mp4)
        self.assertLess(clean_info.duration_sec, 10.5)

    def test_db_lifecycle_vertical_editor_and_subtitle_sync(self) -> None:
        vod_id = "vod_test_1"
        upsert_vod(
            self.settings.db_path,
            vod_id=vod_id,
            source_path=str(self.vod_path),
            title="Synthetic",
            game="valorant",
            duration_sec=12.0,
            width=640,
            height=360,
            fps=25.0,
        )
        clip_id = insert_clip(
            self.settings.db_path,
            vod_id=vod_id,
            start_sec=0.0,
            end_sec=4.0,
            clip_type="jogada_boa",
            virality_score=92,
            hook="OLHA ESSA JOGADA INSANA!",
            suggested_title="Ace insano no round",
            reason="Teste unitario",
            status="pending_review",
        )
        self.assertEqual(approve_clips(self.settings.db_path, [clip_id]), 1)

        clip = get_clip(self.settings.db_path, clip_id)
        assert clip is not None
        self.assertEqual(clip["status"], "approved")

        layout = VodLayoutPlan(layout_mode="gameplay_blurred_bg", summary="Test")
        vertical_mp4 = edit_approved_clip(clip, self.vod_path, layout, self.settings)
        self.assertTrue(vertical_mp4.exists())
        v_info = probe_video(vertical_mp4)
        self.assertEqual((v_info.width, v_info.height), (1080, 1920))

        clip_edited = get_clip(self.settings.db_path, clip_id)
        assert clip_edited is not None
        self.assertEqual(clip_edited["status"], "edited")

        mock_words = [
            {"word": "Olha", "start": 0.2, "end": 0.5},
            {"word": "essa", "start": 0.55, "end": 0.8},
            {"word": "jogada", "start": 0.85, "end": 1.3},
            {"word": "insana!", "start": 1.35, "end": 1.9},
        ]
        final_mp4 = sync_and_burn_subtitles(clip_edited, self.settings, words_override=mock_words)
        self.assertTrue(final_mp4.exists())
        f_info = probe_video(final_mp4)
        self.assertEqual((f_info.width, f_info.height), (1080, 1920))

        clip_final = get_clip(self.settings.db_path, clip_id)
        assert clip_final is not None
        self.assertEqual(clip_final["status"], "subtitled")
        self.assertTrue(Path(clip_final["ass_path"]).exists())

        log_token_usage(
            self.settings.db_path,
            agent="vod_watcher",
            model="gemini-3.5-flash-lite",
            input_tokens=500,
            output_tokens=120,
            vod_id=vod_id,
        )
        stats = get_token_stats(self.settings.db_path)
        self.assertEqual(len(stats), 1)
        self.assertEqual(stats[0]["total_in"], 500)

    def test_skill_sync_in_sync(self) -> None:
        project_root = Path(__file__).resolve().parent.parent
        res = sync_skill(project_root, check_only=True)
        self.assertTrue(res["in_sync"], f"Skill fora de sincronia: {res['out_of_sync']}")

    def test_process_runs_cut_dead_time_after_clip_discovery(self) -> None:
        call_order: list[str] = []
        observed_keep_segments: list[object] = []

        def fake_watch(*args, **kwargs):
            call_order.append("watch")
            observed_keep_segments.append(kwargs.get("keep_segments"))
            return [
                {
                    "id": 1,
                    "vod_id": args[1],
                    "start_sec": 0.0,
                    "end_sec": 12.0,
                    "clip_type": "jogada_boa",
                    "virality_score": 90,
                    "suggested_title": "Teste",
                    "status": "approved" if kwargs.get("auto_approve") else "pending_review",
                }
            ]

        def fake_detect_clips(*args, **kwargs):
            call_order.append("cut_dead_time_clips")
            return [(0.0, 4.0), (8.0, 12.0)]

        def fake_produce(*args, **kwargs):
            call_order.append("produce")

        parser = cli_main.build_parser()

        # 1. Sem --auto-approve: watch roda primeiro com keep_segments=None, depois cut_dead_time nos clipes
        args_manual = parser.parse_args(
            ["process", str(self.vod_path), "--cut-dead-time", "--noise-db", "-30", "--min-silence", "2"]
        )
        with (
            patch.object(cli_main, "GeminiClient", return_value=object()),
            patch.object(cli_main, "watch_vod_and_find_clips", side_effect=fake_watch),
            patch.object(cli_main, "detect_keep_segments_for_clips", side_effect=fake_detect_clips),
        ):
            rc = cli_main.cmd_process(args_manual, self.settings)
        self.assertEqual(rc, 0)
        self.assertEqual(call_order, ["watch", "cut_dead_time_clips"])
        self.assertEqual(observed_keep_segments, [None])

        # 2. Com --auto-approve: watch roda primeiro com keep_segments=None, depois produce com cut_dead_time=True
        call_order.clear()
        observed_keep_segments.clear()
        args_auto = parser.parse_args(
            [
                "process",
                str(self.vod_path),
                "--cut-dead-time",
                "--auto-approve",
                "--noise-db",
                "-30",
                "--min-silence",
                "2",
            ]
        )
        with (
            patch.object(cli_main, "GeminiClient", return_value=object()),
            patch.object(cli_main, "watch_vod_and_find_clips", side_effect=fake_watch),
            patch.object(cli_main, "_produce_approved_clips", side_effect=fake_produce) as prod_mock,
        ):
            rc = cli_main.cmd_process(args_auto, self.settings)
        self.assertEqual(rc, 0)
        self.assertEqual(call_order, ["watch", "produce"])
        self.assertEqual(observed_keep_segments, [None])
        self.assertTrue(prod_mock.call_args.kwargs["cut_dead_time"])
        self.assertEqual(prod_mock.call_args.kwargs["noise_db"], -30.0)
        self.assertEqual(prod_mock.call_args.kwargs["min_silence_sec"], 2.0)

    def test_produce_with_cut_dead_time_without_prior_vod_cache(self) -> None:
        vod_id = "vod_dt_post"
        upsert_vod(
            self.settings.db_path,
            vod_id=vod_id,
            source_path=str(self.vod_path),
            title="Synthetic DT",
            game="valorant",
            duration_sec=12.0,
            width=640,
            height=360,
            fps=25.0,
        )
        clip_id = insert_clip(
            self.settings.db_path,
            vod_id=vod_id,
            start_sec=0.0,
            end_sec=12.0,
            clip_type="jogada_boa",
            virality_score=95,
            hook="CLUTCH",
            suggested_title="Clutch sem tempo morto",
            reason="Teste post-discovery cut_dead_time",
            status="approved",
        )

        def fake_sync(clip: dict, settings: Settings, **kwargs) -> Path:
            out = settings.final_dir / str(clip["vod_id"]) / f"clip_{clip['id']}_final.mp4"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(Path(clip["vertical_path"]).read_bytes())
            return out

        with patch.object(cli_main, "sync_and_burn_subtitles", side_effect=fake_sync):
            cli_main._produce_approved_clips(
                self.settings,
                vod_id=vod_id,
                layout_override="gameplay_blurred_bg",
                cut_dead_time=True,
                dead_time_mode="audio_visual",
                noise_db=-30.0,
                min_silence_sec=2.0,
            )

        clip_after = get_clip(self.settings.db_path, clip_id)
        assert clip_after is not None
        self.assertEqual(clip_after["status"], "edited")
        vertical_mp4 = Path(clip_after["vertical_path"])
        self.assertTrue(vertical_mp4.exists())
        v_info = probe_video(vertical_mp4)
        self.assertEqual((v_info.width, v_info.height), (1080, 1920))
        self.assertLess(v_info.duration_sec, 10.5)

    def test_vod_watcher_supports_clips_up_to_3_minutes(self) -> None:
        self.assertEqual(self.settings.max_clip_sec, 180)

        vod_id = "vod_3min"
        upsert_vod(
            self.settings.db_path,
            vod_id=vod_id,
            source_path=str(self.vod_path),
            title="Long VOD",
            game="valorant",
            duration_sec=600.0,
            width=1920,
            height=1080,
            fps=60.0,
        )

        observed_window_durs: list[float] = []
        observed_prompts: list[str] = []

        def fake_find_hotspots(times, rms_db, duration_sec, **kwargs):
            observed_window_durs.append(float(kwargs["window_dur"]))
            return [(10.0, 190.0, -12.0), (250.0, 430.0, -10.0)]

        class FakeLlm:
            def generate_structured(self, *, prompt: str, **kwargs):
                observed_prompts.append(prompt)
                return VodHighlightsReport(
                    clips=[
                        VodClipCandidate(
                            start_sec=20.0,
                            end_sec=170.0,
                            clip_type="clutch",
                            virality_score=95,
                            hook="OLHA ESSE CLUTCH",
                            suggested_title="Clutch de 150s",
                            reason="150s dentro do limite",
                        ),
                        VodClipCandidate(
                            start_sec=250.0,
                            end_sec=430.0,
                            clip_type="jogada_boa",
                            virality_score=92,
                            hook="JOGADA COMPLETA",
                            suggested_title="Jogada de 180s",
                            reason="Exatamente 3 minutos",
                        ),
                        VodClipCandidate(
                            start_sec=400.0,
                            end_sec=595.0,
                            clip_type="viral",
                            virality_score=99,
                            hook="MUITO LONGO",
                            suggested_title="Acima de 180s",
                            reason="195s deve ser descartado",
                        ),
                    ]
                )

        with (
            patch.object(
                vod_watcher,
                "probe_video",
                return_value=VideoInfo(duration_sec=600.0, width=1920, height=1080, fps=60.0, has_audio=True),
            ),
            patch.object(
                vod_watcher,
                "compute_audio_rms_profile",
                return_value=(np.array([0.0, 1.0]), np.array([-20.0, -12.0])),
            ),
            patch.object(vod_watcher, "find_audio_hotspots", side_effect=fake_find_hotspots),
            patch.object(
                vod_watcher,
                "transcribe_window",
                return_value=[{"start": 25.0, "end": 30.0, "text": "Fala de teste"}],
            ),
        ):
            accepted = watch_vod_and_find_clips(
                self.vod_path,
                vod_id,
                settings=self.settings,
                llm=FakeLlm(),  # type: ignore[arg-type]
            )

        self.assertEqual(observed_window_durs, [180.0])
        self.assertEqual(len(observed_prompts), 1)
        self.assertIn("podendo ir ate 180s", observed_prompts[0])
        self.assertIn("[25s] Fala de teste", observed_prompts[0])
        self.assertEqual(len(accepted), 2)
        self.assertEqual([c["suggested_title"] for c in accepted], ["Clutch de 150s", "Jogada de 180s"])

        parser = cli_main.build_parser()
        args_proc = parser.parse_args(["process", str(self.vod_path), "--max-clip-sec", "180"])
        self.assertEqual(args_proc.max_clip_sec, 180.0)
        args_watch = parser.parse_args(["watch", str(self.vod_path), "--max-clip-sec", "120"])
        self.assertEqual(args_watch.max_clip_sec, 120.0)

    def test_format_clip_command(self) -> None:
        parser = cli_main.build_parser()

        # 1. Sem legendas (--no-subtitles) e layout manual: nao deve chamar sync_and_burn_subtitles
        args_no_subs = parser.parse_args(
            ["format-clip", str(self.vod_path), "--layout", "gameplay_blurred_bg", "--no-subtitles"]
        )
        with patch.object(
            cli_main,
            "sync_and_burn_subtitles",
            side_effect=AssertionError("sync_and_burn_subtitles nao deveria ser chamado com --no-subtitles"),
        ):
            rc = cli_main.cmd_format_clip(args_no_subs, self.settings)
        self.assertEqual(rc, 0)

        clips = list_clips(self.settings.db_path)
        self.assertEqual(len(clips), 1)
        first_clip = clips[0]
        self.assertEqual(first_clip["clip_type"], "existing_clip")
        self.assertEqual(first_clip["status"], "edited")
        v_path = Path(first_clip["vertical_path"])
        self.assertTrue(v_path.exists())
        v_info = probe_video(v_path)
        self.assertEqual((v_info.width, v_info.height), (1080, 1920))

        # 2. Com recorte (--start/--end/--title) e legendas: deve processar apenas o novo clipe
        called_ids: list[int] = []

        def fake_sync(clip: dict, settings: Settings, **kwargs) -> Path:
            called_ids.append(int(clip["id"]))
            out = settings.final_dir / str(clip["vod_id"]) / f"clip_{clip['id']}_final.mp4"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(Path(clip["vertical_path"]).read_bytes())
            return out

        args_with_subs = parser.parse_args(
            [
                "format-clip",
                str(self.vod_path),
                "--layout",
                "gameplay_blurred_bg",
                "--start",
                "0",
                "--end",
                "4",
                "--title",
                "Clipe Curto",
            ]
        )
        with patch.object(cli_main, "sync_and_burn_subtitles", side_effect=fake_sync):
            rc2 = cli_main.cmd_format_clip(args_with_subs, self.settings)
        self.assertEqual(rc2, 0)

        clips_after = list_clips(self.settings.db_path)
        self.assertEqual(len(clips_after), 2)
        second_clip = max(clips_after, key=lambda c: int(c["id"]))
        self.assertEqual(called_ids, [int(second_clip["id"])])
        v_info2 = probe_video(Path(second_clip["vertical_path"]))
        self.assertLessEqual(v_info2.duration_sec, 5.0)

    def test_standalone_subtitle_clip_detect_layout_and_process_no_subtitles(self) -> None:
        parser = cli_main.build_parser()

        args_sub = parser.parse_args(
            ["subtitle-clip", str(self.vod_path), "--llm-captions", "--hook", "OLHA ISSO", "--title", "Legenda"]
        )
        self.assertEqual(args_sub.command, "subtitle-clip")
        self.assertTrue(args_sub.llm_captions)
        self.assertEqual(args_sub.hook, "OLHA ISSO")

        args_lay = parser.parse_args(["detect-layout", str(self.vod_path), "--sample-sec", "2.5"])
        self.assertEqual(args_lay.command, "detect-layout")
        self.assertEqual(args_lay.sample_sec, 2.5)

        args_proc = parser.parse_args(["process", str(self.vod_path), "--auto-approve", "--no-subtitles"])
        self.assertTrue(args_proc.no_subtitles)

        captured: dict = {}

        def fake_sync(clip: dict, settings: Settings, **kwargs) -> Path:
            captured["clip"] = clip
            captured["use_llm"] = kwargs.get("use_llm_highlights")
            out = settings.final_dir / str(clip["vod_id"]) / "sub_only_final.mp4"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"mp4")
            return out

        args_sub_local = parser.parse_args(["subtitle-clip", str(self.vod_path), "--hook", "TOP"])
        with patch.object(cli_main, "sync_and_burn_subtitles", side_effect=fake_sync):
            rc = cli_main.cmd_subtitle_clip(args_sub_local, self.settings)
        self.assertEqual(rc, 0)
        self.assertEqual(Path(captured["clip"]["vertical_path"]), self.vod_path.resolve())
        self.assertFalse(captured["use_llm"])

    def test_game_presets_and_vertical_rendering(self) -> None:
        lol = get_game_preset("lol")
        val = get_game_preset("valorant")
        dlk = get_game_preset("deadlock")
        gen = get_game_preset("auto")

        self.assertEqual(lol.style_name, "ilha_das_lendas")
        self.assertEqual(lol.facecam_position, "top")
        self.assertEqual(lol.facecam_height_px, 768)
        self.assertEqual(lol.divider_color, "#7B3FE4")
        self.assertFalse(lol.show_hook_banner)
        self.assertFalse(hasattr(lol, "default_max_clip_sec"))

        self.assertEqual(val.style_name, "tck10")
        self.assertEqual(val.facecam_position, "top")
        self.assertEqual(val.facecam_height_px, 820)
        self.assertEqual(val.subtitle_margin_v, 760)
        self.assertTrue(val.subtitle_highlight_italic)
        self.assertFalse(hasattr(val, "default_max_clip_sec"))

        self.assertEqual(dlk.style_name, "pinnkpawz")
        self.assertEqual(dlk.preferred_layout, "gameplay_blurred_bg")
        self.assertEqual((dlk.blur_fg_aspect_num, dlk.blur_fg_aspect_den), (1, 1))
        self.assertFalse(dlk.burn_spoken_subtitles)
        self.assertFalse(hasattr(dlk, "default_max_clip_sec"))

        self.assertEqual(gen.style_name, "default")
        self.assertFalse(hasattr(gen, "default_max_clip_sec"))

        cam_layout = VodLayoutPlan(
            layout_mode="gameplay_facecam_split",
            webcam_box=NormalizedBox(x=0.72, y=0.68, w=0.25, h=0.28),
            summary="Cam split",
        )

        # 1. LoL (Ilha das Lendas): facecam topo 768px + divisoria roxa 4px + gameplay 1148px
        lol_graph = _build_vertical_graph("0:v", cam_layout, 1920, 1080, preset=lol)
        self.assertIn("pad=1080:772:0:0:color=#7B3FE4[top]", lol_graph)
        self.assertIn("scale=1080:1148", lol_graph)
        self.assertIn("[top][game]vstack=inputs=2[outv]", lol_graph)

        upsert_vod(
            self.settings.db_path,
            vod_id="vod_presets",
            source_path=str(self.vod_path),
            title="Preset Test",
            game="lol",
            duration_sec=12.0,
            width=640,
            height=360,
            fps=25.0,
        )
        lol_clip_id = insert_clip(
            self.settings.db_path,
            vod_id="vod_presets",
            start_sec=0.0,
            end_sec=3.0,
            clip_type="jogada_boa",
            virality_score=95,
            suggested_title="LoL Fight",
            status="approved",
        )
        lol_clip = get_clip(self.settings.db_path, lol_clip_id)
        assert lol_clip is not None
        lol_mp4 = edit_approved_clip(lol_clip, self.vod_path, cam_layout, self.settings, game="lol")
        self.assertEqual((probe_video(lol_mp4).width, probe_video(lol_mp4).height), (1080, 1920))

        # 2. Valorant (TcK10): facecam topo 820px + gameplay 1100px + legenda na divisoria
        val_graph = _build_vertical_graph("0:v", cam_layout, 1920, 1080, preset=val)
        self.assertIn("scale=1080:820", val_graph)
        self.assertIn("scale=1080:1100", val_graph)
        self.assertIn("[top][game]vstack=inputs=2[outv]", val_graph)

        val_ass = self.root / "val_test.ass"
        generate_ass_file(
            [
                {"word": "Olha", "start": 0.1, "end": 0.4},
                {"word": "esse", "start": 0.45, "end": 0.7},
                {"word": "clutch!", "start": 0.75, "end": 1.2},
            ],
            val_ass,
            preset=val,
            layout_mode="gameplay_facecam_split",
        )
        ass_text = val_ass.read_text(encoding="utf-8")
        self.assertIn(",8,80,80,760,1", ass_text)
        self.assertIn(r"{\i1}{\c&H0044FF00&}CLUTCH!{\c&H00FFFFFF&}{\i0}", ass_text)

        # 3. Deadlock (Pinnkpawz): blur 1:1 + pula Whisper + queima hook/watermark opcionais
        dlk_layout = VodLayoutPlan(layout_mode="gameplay_blurred_bg", summary="Deadlock blur")
        dlk_graph = _build_vertical_graph("0:v", dlk_layout, 1920, 1080, preset=dlk)
        self.assertIn("overlay=(W-w)/2:(H-h)/2+36[outv]", dlk_graph)

        dlk_clip_id = insert_clip(
            self.settings.db_path,
            vod_id="vod_presets",
            start_sec=0.0,
            end_sec=3.0,
            clip_type="jogada_boa",
            virality_score=90,
            hook="movement insano",
            suggested_title="Deadlock Movement",
            status="approved",
        )
        dlk_clip = get_clip(self.settings.db_path, dlk_clip_id)
        assert dlk_clip is not None
        dlk_vert = edit_approved_clip(dlk_clip, self.vod_path, dlk_layout, self.settings, game="deadlock")
        dlk_clip["vertical_path"] = str(dlk_vert)

        with patch("agents.subtitle_sync.transcribe_window", side_effect=AssertionError("Nao deveria chamar Whisper")):
            dlk_final = sync_and_burn_subtitles(
                dlk_clip,
                self.settings,
                game="deadlock",
                layout_mode="gameplay_blurred_bg",
                watermark="TTV /canal_teste",
            )
        self.assertTrue(dlk_final.exists())
        self.assertEqual((probe_video(dlk_final).width, probe_video(dlk_final).height), (1080, 1920))

    def test_sidecar_srt_vtt_filler_drop_and_quality_verifier(self) -> None:
        words = [
            {"word": "um", "start": 0.1, "end": 0.25},
            {"word": "clutch", "start": 0.3, "end": 0.7},
            {"word": "insano", "start": 0.72, "end": 1.2},
        ]
        srt_path = self.root / "out.srt"
        vtt_path = self.root / "out.vtt"
        generate_srt_file(words, srt_path)
        generate_vtt_file(words, vtt_path)

        srt_txt = srt_path.read_text(encoding="utf-8")
        vtt_txt = vtt_path.read_text(encoding="utf-8")
        self.assertIn("clutch insano", srt_txt)
        self.assertNotIn("um ", srt_txt)
        self.assertTrue(vtt_txt.startswith("WEBVTT"))
        self.assertIn("00:00:00.300 --> 00:00:01.200", vtt_txt)

        # Verifica pos-render em um video vertical sintetico
        clip_id = insert_clip(
            self.settings.db_path,
            vod_id="vod_verify",
            start_sec=0.0,
            end_sec=2.5,
            suggested_title="Verify Test",
            status="approved",
        )
        clip = get_clip(self.settings.db_path, clip_id)
        assert clip is not None
        layout = VodLayoutPlan(layout_mode="gameplay_blurred_bg", summary="Verify")
        vert = edit_approved_clip(clip, self.vod_path, layout, self.settings, game="generic")
        vr = verify_rendered_clip(vert, self.settings)
        self.assertTrue(vr.passed)
        self.assertEqual((vr.width, vr.height), (1080, 1920))
        self.assertTrue(vr.has_audio)
        self.assertIsNotNone(vr.contact_sheet_path)
        assert vr.contact_sheet_path is not None
        self.assertTrue(vr.contact_sheet_path.exists())

    def test_review_tags_metrics_and_prompt_self_improvement(self) -> None:
        cid = insert_clip(
            self.settings.db_path,
            vod_id="vod_imp",
            start_sec=1.0,
            end_sec=15.0,
            suggested_title="Fraco",
            status="pending_review",
        )
        rejected = reject_clips(
            self.settings.db_path,
            [cid],
            tags=["gancho_fraco", "legenda_ruim"],
            note="Demorou para acontecer",
        )
        self.assertEqual(rejected, 1)
        row = get_clip(self.settings.db_path, cid)
        assert row is not None
        self.assertEqual(row["status"], "rejected")
        self.assertIn("gancho_fraco", row["review_tags"])

        log_clip_metrics(
            self.settings.db_path,
            clip_id=cid,
            platform="tiktok",
            views=500,
            likes=20,
            shares=2,
            completion_pct=22.0,
        )
        self.assertEqual(len(list_clip_metrics(self.settings.db_path, clip_id=cid)), 1)

        report = analyze_feedback_and_improve(self.settings.db_path, self.root, apply=True)
        self.assertEqual(report["applied_versions"].get("vod_watcher"), "v2")
        self.assertEqual(report["applied_versions"].get("subtitle_sync"), "v2")

        guidance = format_agent_guidance(self.root, "vod_watcher")
        self.assertIn("[REGRA]", guidance)
        hist = get_prompt_history(self.root, "vod_watcher")
        self.assertTrue(any(h.get("version") == "v2" for h in hist))
        restored = rollback_prompt_version(self.root, "vod_watcher", "v2")
        self.assertEqual(restored["version"], "v2")

    def test_hook_wrap_and_suppress_spoken_subtitles_with_watermark(self) -> None:
        ass_path = self.root / "hook_wrap.ass"
        generate_ass_file(
            [{"word": "teste", "start": 0.1, "end": 0.5}],
            ass_path,
            hook_title="ESSE TITULO DE GANCHO E MUITO LONGO PARA UMA LINHA",
            preset=get_game_preset("valorant"),
            clip_duration_sec=8.0,
            watermark="@meu_canal",
            force_subtitles=False,
        )
        content = ass_path.read_text(encoding="utf-8")
        self.assertIn(r"\N", content)
        self.assertIn("@meu_canal", content)

        # suppress_spoken_subtitles=True deve queimar watermark sem transcrever fala
        upsert_vod(
            self.settings.db_path,
            vod_id="vod_wm",
            source_path=str(self.vod_path),
            title="WM VOD",
            game="lol",
            duration_sec=12.0,
            width=1920,
            height=1080,
            fps=30.0,
        )
        cid = insert_clip(
            self.settings.db_path,
            vod_id="vod_wm",
            start_sec=0.0,
            end_sec=6.0,
            suggested_title="WM Test",
            status="approved",
        )
        clip = get_clip(self.settings.db_path, cid)
        assert clip is not None
        vert = edit_approved_clip(clip, self.vod_path, VodLayoutPlan(layout_mode="gameplay_center_crop"), self.settings, game="lol")
        clip["vertical_path"] = str(vert)
        final_mp4 = sync_and_burn_subtitles(
            clip,
            self.settings,
            game="lol",
            suppress_spoken_subtitles=True,
            watermark="@canal_teste",
        )
        self.assertTrue(final_mp4.exists())
        ass_out = final_mp4.with_name(final_mp4.stem.removesuffix("_final") + ".ass")
        self.assertTrue(ass_out.exists())
        ass_txt = ass_out.read_text(encoding="utf-8")
        self.assertIn("@canal_teste", ass_txt)
        self.assertNotIn(r"\k", ass_txt)

    def test_custom_json_game_preset_with_aliases(self) -> None:
        presets_dir = self.root / "presets"
        presets_dir.mkdir(parents=True, exist_ok=True)
        (presets_dir / "cs2.json").write_text(
            '{"game":"cs2","style_name":"cs2_custom","aliases":["counter-strike"],"divider_color":"#FF5500","burn_spoken_subtitles":true}',
            encoding="utf-8",
        )
        p1 = get_game_preset("cs2", presets_dir=presets_dir)
        p2 = get_game_preset("counter-strike", presets_dir=presets_dir)
        self.assertEqual(p1.style_name, "cs2_custom")
        self.assertEqual(p2.divider_color, "#FF5500")

    def test_prompt_guidance_injected_into_all_llm_agents(self) -> None:
        for agent in ("layout_detector", "match_splitter", "subtitle_sync", "vod_watcher"):
            save_prompt_version(
                self.settings.base_dir,
                agent,
                learned_rules=[f"regra_{agent}"],
                anti_patterns=[f"evitar_{agent}"],
                reason="teste",
            )

        captured: dict[str, str] = {}

        class FakeLlm:
            def generate_multimodal_structured(self, *, agent_name: str, parts: list, **kwargs):
                text_parts = [getattr(p, "text", "") or "" for p in parts]
                captured[agent_name] = "\n".join(text_parts)
                if agent_name == "layout_detector":
                    return VodLayoutPlan(layout_mode="gameplay_blurred_bg")
                return MatchSplitReport(
                    detected_game="lol",
                    matches=[DetectedMatch(match_index=1, game="lol", start_sec=0.0, end_sec=12.0, label="P1", confidence=0.9)],
                )

            def generate_structured(self, *, agent_name: str, prompt: str, **kwargs):
                captured[agent_name] = prompt
                if agent_name == "subtitle_sync":
                    return CaptionHighlightPlan(highlight_words=["ace"])
                return VodHighlightsReport(clips=[])

        llm = FakeLlm()
        detect_vod_layout(self.vod_path, "vod_g1", settings=self.settings, llm=llm)  # type: ignore[arg-type]
        self.assertIn("regra_layout_detector", captured["layout_detector"])

        with patch("agents.match_splitter.compute_visual_activity_profile", return_value=(np.array([0.0]), np.array([0.5]))):
            split_matches(self.vod_path, "vod_g2", game="lol", settings=self.settings, llm=llm)  # type: ignore[arg-type]
        self.assertIn("regra_match_splitter", captured["match_splitter"])

        upsert_vod(
            self.settings.db_path,
            vod_id="vod_g3",
            source_path=str(self.vod_path),
            title="Sub Guidance",
            game="lol",
            duration_sec=12.0,
            width=1920,
            height=1080,
            fps=30.0,
        )
        cid = insert_clip(
            self.settings.db_path,
            vod_id="vod_g3",
            start_sec=0.0,
            end_sec=6.0,
            suggested_title="Sub Guidance",
            status="approved",
        )
        clip = get_clip(self.settings.db_path, cid)
        assert clip is not None
        vert = edit_approved_clip(clip, self.vod_path, VodLayoutPlan(layout_mode="gameplay_center_crop"), self.settings, game="lol")
        clip["vertical_path"] = str(vert)
        sync_and_burn_subtitles(
            clip,
            self.settings,
            llm=llm,  # type: ignore[arg-type]
            use_llm_highlights=True,
            words_override=[{"word": "ace", "start": 0.1, "end": 0.4}],
            game="lol",
        )
        self.assertIn("regra_subtitle_sync", captured["subtitle_sync"])

        with patch.object(vod_watcher, "find_audio_hotspots", return_value=[(0.0, 12.0, -10.0)]):
            with patch.object(vod_watcher, "transcribe_window", return_value=[{"start": 0.0, "end": 5.0, "text": "ace"}]):
                watch_vod_and_find_clips(
                    self.vod_path,
                    "vod_g4",
                    game="lol",
                    scan_mode="hybrid",
                    settings=self.settings,
                    llm=llm,  # type: ignore[arg-type]
                )
        self.assertIn("regra_vod_watcher", captured["vod_watcher"])

    def test_cli_json_outputs_open_game_workers_and_subtitle_no_loudnorm(self) -> None:
        import json as _json

        parser = cli_main.build_parser()
        # 1. --game aberto aceita preset customizado
        parsed = parser.parse_args(["format-clip", str(self.vod_path), "--game", "cs2", "--json"])
        self.assertEqual(parsed.game, "cs2")
        self.assertTrue(parsed.json_output)

        # 2. --no-loudnorm em subtitle-clip passa normalize_audio=False
        sub_args = parser.parse_args(["subtitle-clip", str(self.vod_path), "--game", "cs2", "--no-loudnorm"])
        with patch.object(cli_main, "sync_and_burn_subtitles", return_value=self.vod_path) as mock_sync:
            rc = cli_main.cmd_subtitle_clip(sub_args, self.settings)
        self.assertEqual(rc, 0)
        self.assertFalse(mock_sync.call_args.kwargs["normalize_audio"])

        # 3. --workers > 1 em _produce_approved_clips produz todos os clipes aprovados
        upsert_vod(
            self.settings.db_path,
            vod_id="vod_par",
            source_path=str(self.vod_path),
            title="Par VOD",
            game="deadlock",
            duration_sec=12.0,
            width=1920,
            height=1080,
            fps=30.0,
        )
        c1 = insert_clip(self.settings.db_path, vod_id="vod_par", start_sec=0.0, end_sec=4.0, suggested_title="C1", status="approved")
        c2 = insert_clip(self.settings.db_path, vod_id="vod_par", start_sec=4.0, end_sec=8.0, suggested_title="C2", status="approved")
        self.assertNotEqual(c1, c2)

        produced = cli_main._produce_approved_clips(
            self.settings,
            vod_id="vod_par",
            layout_override="gameplay_center_crop",
            skip_subtitles=True,
            verify_output=False,
            workers=2,
            quiet=True,
        )
        self.assertEqual(len(produced), 2)
        self.assertTrue(all(p.exists() for p in produced))

        # 4. --json em watch, review, produce, format-clip e stats
        json_outputs: list[str] = []

        def _capture_json(payload: str) -> None:
            json_outputs.append(payload)

        with patch.object(cli_main.console, "print_json", side_effect=_capture_json):
            with patch.object(cli_main, "GeminiClient", return_value=object()):
                with patch.object(
                    cli_main,
                    "watch_vod_and_find_clips",
                    return_value=[{"id": 99, "title": "clip"}],
                ):
                    cli_main.cmd_watch(parser.parse_args(["watch", str(self.vod_path), "--json"]), self.settings)
            cli_main.cmd_review(parser.parse_args(["review", "--list", "--json"]), self.settings)
            cli_main.cmd_stats(parser.parse_args(["stats", "--json"]), self.settings)
            with patch.object(cli_main, "_produce_approved_clips", return_value=[Path("out.mp4")]):
                cli_main.cmd_produce(parser.parse_args(["produce", "--json"]), self.settings)
                cli_main.cmd_format_clip(parser.parse_args(["format-clip", str(self.vod_path), "--json"]), self.settings)

        self.assertEqual(len(json_outputs), 5)
        parsed_payloads = [_json.loads(item) for item in json_outputs]
        self.assertIsInstance(parsed_payloads[0], list)  # watch
        self.assertIsInstance(parsed_payloads[1], list)  # review
        self.assertIn("tokens", parsed_payloads[2])      # stats
        self.assertIn("produced", parsed_payloads[3])    # produce
        self.assertIn("clip_id", parsed_payloads[4])     # format-clip

    def test_audio_quality_agent_analyze_level_normalize_and_cli(self) -> None:
        import json as _json

        ffmpeg_exe = get_ffmpeg_path()

        def _make_audio_test_clip(name: str, filter_complex: str, *, with_audio: bool = True) -> Path:
            out_path = self.root / name
            cmd = [
                ffmpeg_exe,
                "-y",
                "-nostdin",
                "-hide_banner",
                "-loglevel",
                "error",
                "-filter_complex",
                filter_complex,
                "-map",
                "[v]",
            ]
            if with_audio:
                cmd.extend(["-map", "[a]", "-c:a", "aac"])
            cmd.extend(["-c:v", "libx264", "-preset", "ultrafast", str(out_path)])
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode != 0 or not out_path.exists():
                raise RuntimeError(f"Falha ao criar video de audio sintetico ({name}): {res.stderr}")
            return out_path

        # 1. Video muito baixo (~-37 LUFS): deve detectar too_quiet e normalizar para ~-14 LUFS
        quiet_mp4 = _make_audio_test_clip(
            "quiet.mp4",
            "color=c=blue:s=320x240:d=4[v];sine=frequency=440:duration=4,volume=0.02[a]",
        )
        q_report = analyze_audio_quality(quiet_mp4, profile="social")
        self.assertTrue(q_report.has_audio)
        self.assertIn("too_quiet", q_report.issues)
        self.assertTrue(q_report.needs_processing)

        q_out = self.root / "quiet_norm.mp4"
        q_res = process_video_audio(quiet_mp4, output_path=q_out, settings=self.settings, profile="social")
        self.assertTrue(q_res.processed)
        self.assertTrue(q_res.normalized)
        self.assertTrue(q_out.exists())
        self.assertIsNotNone(q_res.after)
        assert q_res.after is not None
        self.assertGreaterEqual(q_res.after.input_i, -16.5)
        self.assertLessEqual(q_res.after.input_i, -11.5)
        q_info = probe_video(q_out)
        self.assertEqual((q_info.width, q_info.height), (320, 240))
        self.assertGreaterEqual(q_info.duration_sec, 3.5)

        # 2. Video ja normalizado em mode='auto': deve pular sem reprocessar
        skip_res = process_video_audio(q_out, output_path=self.root / "quiet_skip.mp4", profile="social", mode="auto")
        self.assertFalse(skip_res.processed)
        self.assertEqual(skip_res.status, "skipped")

        # 3. Video com grande variacao dinamica (4s baixo + 4s alto): deve nivelar e normalizar
        dyn_mp4 = _make_audio_test_clip(
            "dynamic.mp4",
            "color=c=green:s=320x240:d=8[v];"
            "sine=frequency=440:duration=4,volume=0.12[a0];"
            "sine=frequency=440:duration=4,volume=0.85[a1];"
            "[a0][a1]concat=n=2:v=0:a=1[a]",
        )
        d_report = analyze_audio_quality(dyn_mp4, profile="social")
        self.assertIn("high_dynamics", d_report.issues)
        self.assertEqual(d_report.recommended_mode, "level_and_normalize")

        d_out = self.root / "dynamic_leveled.mp4"
        d_res = process_video_audio(dyn_mp4, output_path=d_out, settings=self.settings, profile="social", mode="auto")
        self.assertTrue(d_res.processed)
        self.assertTrue(d_res.leveled)
        self.assertTrue(d_res.normalized)
        self.assertEqual(d_res.status, "leveled_and_normalized")
        self.assertIsNotNone(d_res.after)
        assert d_res.after is not None
        assert d_res.before is not None
        self.assertLess(d_res.after.input_lra, d_res.before.input_lra)
        self.assertGreaterEqual(d_res.after.input_i, -16.5)
        self.assertLessEqual(d_res.after.input_i, -11.5)

        # 4. Video sem audio: nao deve falhar
        silent_vid = _make_audio_test_clip("no_audio.mp4", "color=c=black:s=320x240:d=2[v]", with_audio=False)
        no_audio_res = process_video_audio(silent_vid, output_path=self.root / "no_audio_out.mp4")
        self.assertFalse(no_audio_res.processed)
        self.assertEqual(no_audio_res.status, "no_audio")

        # 5. CLI audio-quality (--analyze-only --json e --out)
        parser = cli_main.build_parser()
        json_outputs: list[str] = []
        with patch.object(cli_main.console, "print_json", side_effect=json_outputs.append):
            rc1 = cli_main.cmd_audio_quality(
                parser.parse_args(["audio-quality", str(quiet_mp4), "--analyze-only", "--json"]),
                self.settings,
            )
            cli_out = self.root / "cli_audio_out.mp4"
            rc2 = cli_main.cmd_audio_quality(
                parser.parse_args(["audio-quality", str(quiet_mp4), "--out", str(cli_out), "--json"]),
                self.settings,
            )
        self.assertEqual(rc1, 0)
        self.assertEqual(rc2, 0)
        self.assertTrue(cli_out.exists())
        analyze_payload = _json.loads(json_outputs[0])
        proc_payload = _json.loads(json_outputs[1])
        self.assertEqual(analyze_payload["profile"], "social")
        self.assertTrue(proc_payload["processed"])

    def test_gaming_vocab_normalization_prompts_and_subtitle_sync(self) -> None:
        from agents.subtitle_sync import _local_highlight_words
        from core.gaming_vocab import (
            get_impact_words,
            get_whisper_hotwords,
            get_whisper_prompt,
            normalize_gaming_words,
            normalize_token,
        )

        # 1. Normalizacao com acentos e caixa alta
        self.assertEqual(normalize_token("IMPOSSÍVEL!"), "impossivel")
        self.assertEqual(normalize_token("Barão"), "barao")
        self.assertEqual(normalize_token("ÉPICO?"), "epico")

        # 2. Vocabulario por jogo/genero
        self.assertIn("smite", get_impact_words("lol"))
        self.assertIn("zhonya", get_impact_words("league"))
        self.assertIn("vandal", get_impact_words("valorant"))
        self.assertIn("spike", get_impact_words("val"))
        self.assertIn("midboss", get_impact_words("deadlock"))
        self.assertIn("rejuvenator", get_impact_words("deadlock"))
        self.assertIn("wallbang", get_impact_words("fps"))
        self.assertIn("splitpush", get_impact_words("moba"))
        self.assertIn("pentakill", get_impact_words("generic"))

        # 3. Prompts e hotwords concisos (< 150 palavras)
        for game_key in ("lol", "valorant", "deadlock", "fps", "moba", "generic"):
            prompt = get_whisper_prompt(game_key)
            hotwords = get_whisper_hotwords(game_key)
            self.assertTrue(prompt)
            self.assertTrue(hotwords)
            self.assertLess(len(prompt.split()), 150)

        # 4. Correcao fonetica preservando timestamps, pontuacao e palavras comuns
        raw_words = [
            {"word": "Roubou", "start": 0.1, "end": 0.4},
            {"word": "no", "start": 0.4, "end": 0.5},
            {"word": "esmaite!", "start": 0.5, "end": 0.9},
            {"word": "Depois", "start": 1.0, "end": 1.3},
            {"word": "deu", "start": 1.3, "end": 1.5},
            {"word": "ispaike?", "start": 1.5, "end": 1.9},
            {"word": "e", "start": 1.9, "end": 2.0},
            {"word": "rejuveneitor", "start": 2.0, "end": 2.5},
        ]
        fixed = normalize_gaming_words(raw_words, game="generic")
        self.assertEqual([w["word"] for w in fixed], ["Roubou", "no", "smite!", "Depois", "deu", "spike?", "e", "rejuvenator"])
        self.assertEqual(fixed[2]["start"], 0.5)
        self.assertEqual(fixed[2]["end"], 0.9)
        self.assertEqual(raw_words[2]["word"], "esmaite!")

        # 5. Deduplicacao em _local_highlight_words + reconhecimento de acentos
        dup_words = [
            {"word": "IMPOSSÍVEL!", "start": 0.1, "end": 0.4},
            {"word": "impossivel!", "start": 0.5, "end": 0.8},
            {"word": "IMPOSSÍVEL!", "start": 0.9, "end": 1.2},
            {"word": "Barão", "start": 1.3, "end": 1.6},
            {"word": "smite", "start": 1.7, "end": 2.0},
            {"word": "ace", "start": 2.1, "end": 2.4},
        ]
        hl = _local_highlight_words(dup_words, max_highlights=3, game="lol")
        self.assertEqual(hl, {"impossivel", "barao", "smite"})

        # 6. Integracao em sync_and_burn_subtitles passando initial_prompt/hotwords e normalizando tokens
        upsert_vod(
            self.settings.db_path,
            vod_id="vod_vocab",
            source_path=str(self.vod_path),
            title="Vocab Test",
            game="lol",
            duration_sec=12.0,
            width=640,
            height=360,
            fps=25.0,
        )
        clip_id = insert_clip(
            self.settings.db_path,
            vod_id="vod_vocab",
            start_sec=0.0,
            end_sec=3.0,
            clip_type="jogada_boa",
            virality_score=95,
            hook="ROUBO INSANO",
            suggested_title="Roubo no smite",
            status="approved",
        )
        clip = get_clip(self.settings.db_path, clip_id)
        assert clip is not None
        layout = VodLayoutPlan(layout_mode="gameplay_blurred_bg", summary="Test")
        vert = edit_approved_clip(clip, self.vod_path, layout, self.settings, game="lol")
        clip["vertical_path"] = str(vert)

        captured_kwargs: dict[str, object] = {}

        def fake_transcribe_window(*args, **kwargs):
            captured_kwargs.update(kwargs)
            return [
                {
                    "start": 0.1,
                    "end": 1.5,
                    "text": "Roubou no esmaite!",
                    "words": [
                        {"word": "Roubou", "start": 0.1, "end": 0.5},
                        {"word": "no", "start": 0.5, "end": 0.7},
                        {"word": "esmaite!", "start": 0.7, "end": 1.4},
                    ],
                }
            ]

        with patch("agents.subtitle_sync.transcribe_window", side_effect=fake_transcribe_window):
            final_mp4 = sync_and_burn_subtitles(clip, self.settings, game="lol")

        self.assertTrue(final_mp4.exists())
        self.assertIn("Baron", str(captured_kwargs.get("initial_prompt") or ""))
        self.assertIn("Smite", str(captured_kwargs.get("hotwords") or ""))
        clip_after = get_clip(self.settings.db_path, clip_id)
        assert clip_after is not None
        ass_text = Path(clip_after["ass_path"]).read_text(encoding="utf-8")
        self.assertIn("smite!", ass_text.lower())
        self.assertNotIn("esmaite", ass_text.lower())


if __name__ == "__main__":
    unittest.main()
