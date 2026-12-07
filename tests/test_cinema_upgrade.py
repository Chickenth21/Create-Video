"""Comprehensive verification suite for the 5-Phase Cinema AI Drama Upgrade."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtWidgets import QApplication

from app.config import (
    AppConfig,
    load_config,
    resolve_ffmpeg_path,
    validate_engine_credentials,
)
from app.core.timeline import EditTimeline, SubtitleCue, TimelineClip, build_timeline_from_project
from app.models import (
    CharacterProfile,
    CharacterVariant,
    DramaProject,
    StoryboardShot,
    TaskStatus,
    VideoMode,
    VideoTask,
)
from app.providers.comfyui_image_provider import (
    ComfyUIImageProvider,
    _enhance_positive_prompt,
    _sdxl_aspect_to_size,
)
from app.providers.gemini_script_provider import GeminiScriptProvider
from app.providers.tts_provider import TTSProvider, _group_word_boundaries
from app.services.auto_edit_service import (
    AutoEditService,
    generate_ass_subtitles,
    render_character_intro_png,
)
from app.services.comfyui_capability import ComfyUICapabilityService
from app.services.comfyui_video_service import ComfyUIVideoService
from app.services.compilation_service import CompilationService
from app.services.fal_video_service import FalVideoService
from app.services.ffmpeg_service import FFmpegService, probe_stream_info
from app.services.lipsync_service import LipSyncService
from app.services.task_queue import TaskQueueManager
from app.ui.main_window import MainWindow


def _get_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _make_png(path: Path, size: tuple[int, int] = (360, 640), color=(35, 60, 120)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color=color).save(path, format="PNG")
    return path


def _make_dummy_cube_lut(path: Path) -> Path:
    """Create a valid 2x2x2 Adobe .cube 3D LUT slightly warming highlights."""
    lines = [
        "TITLE \"WarmCinemaTest\"",
        "LUT_3D_SIZE 2",
        "0.0 0.0 0.0",
        "0.95 0.0 0.0",
        "0.0 0.95 0.0",
        "0.95 0.95 0.0",
        "0.0 0.0 0.90",
        "0.95 0.0 0.90",
        "0.0 0.95 0.90",
        "1.0 0.98 0.92",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


class TestPhase1FaceLockAndSchema(unittest.TestCase):
    def test_capability_probe_ttl_cache_and_offline_fallback(self) -> None:
        ComfyUICapabilityService.invalidate()
        stats_resp = MagicMock(status_code=200, content=b"{}")
        stats_resp.json.return_value = {
            "devices": [{"name": "NVIDIA A10G", "vram_total": 24 * (1024 ** 3)}]
        }
        info_resp = MagicMock(status_code=200)
        info_resp.json.return_value = {
            "CheckpointLoaderSimple": {"input": {"required": {"ckpt_name": [["juggernautXL.safetensors"]]}}},
            "LoraLoader": {"input": {"required": {"lora_name": [["hanfu_v2.safetensors"]]}}},
            "IPAdapterUnifiedLoader": {},
            "IPAdapterAdvanced": {},
            "PrepImageForClipVision": {},
            "IPAdapterUnifiedLoaderFaceID": {},
            "FaceDetailer": {},
            "UltralyticsDetectorProvider": {},
            "WanImageToVideo": {},
            "WanFirstLastFrameToVideo": {},
            "LatentSyncNode": {},
            "RIFE VFI": {},
        }
        with patch("app.services.comfyui_capability.requests.Session.get", side_effect=[stats_resp, info_resp]) as m_get:
            caps1 = ComfyUICapabilityService.probe("http://127.0.0.1:9991")
            caps2 = ComfyUICapabilityService.probe("http://127.0.0.1:9991")
            self.assertEqual(m_get.call_count, 2)  # Second call hits 60s TTL cache
            self.assertTrue(caps1.reachable)
            self.assertAlmostEqual(caps1.vram_gb, 24.0, delta=0.1)
            self.assertTrue(caps1.has_ipadapter_faceid)
            self.assertTrue(caps1.has_facedetailer)
            self.assertTrue(caps1.has_wan_i2v)
            self.assertTrue(caps1.has_wan_flf2v)
            self.assertTrue(caps1.has_latentsync)
            self.assertTrue(caps1.has_rife)
            self.assertEqual(caps2.recommended_face_mode("auto"), "faceid_plus_v2")

        ComfyUICapabilityService.invalidate("http://127.0.0.1:9991")
        with patch("app.services.comfyui_capability.requests.Session.get", side_effect=OSError("down")):
            offline = ComfyUICapabilityService.probe("http://127.0.0.1:9991")
            self.assertFalse(offline.reachable)

    def test_comfyui_workflows_lora_faceid_instantid_multiref_facedetailer(self) -> None:
        wf_faceid = ComfyUIImageProvider.build_workflow(
            checkpoint="juggernaut.safetensors",
            positive_prompt="hanfu cultivator",
            negative_prompt="blurry",
            width=576,
            height=1024,
            seed=42,
            steps=20,
            cfg=6.0,
            ref_image_name="face.png",
            ipadapter_weight=0.75,
            lora_name="hanfu.safetensors",
            lora_weight=0.8,
            face_mode="faceid_plus_v2",
            extra_ref_names=["outfit.png"],
            enable_facedetailer=True,
        )
        cls_types = {n.get("class_type") for n in wf_faceid.values()}
        self.assertIn("LoraLoader", cls_types)
        self.assertIn("IPAdapterUnifiedLoaderFaceID", cls_types)
        self.assertIn("IPAdapterFaceID", cls_types)
        self.assertIn("IPAdapterAdvanced", cls_types)  # Secondary outfit ref
        self.assertIn("UltralyticsDetectorProvider", cls_types)
        self.assertIn("FaceDetailer", cls_types)

        wf_inst = ComfyUIImageProvider.build_workflow(
            checkpoint="juggernaut.safetensors",
            positive_prompt="hanfu cultivator",
            negative_prompt="blurry",
            width=640,
            height=1152,
            seed=99,
            steps=20,
            cfg=6.0,
            ref_image_name="face.png",
            ipadapter_weight=0.70,
            face_mode="instantid",
        )
        cls_inst = {n.get("class_type") for n in wf_inst.values()}
        self.assertIn("InstantIDModelLoader", cls_inst)
        self.assertIn("ApplyInstantID", cls_inst)

    def test_realistic_prompt_routing_and_vram_guard(self) -> None:
        prov = ComfyUIImageProvider(AppConfig())
        p_real = _enhance_positive_prompt("Immortal swordsman standing on cliff", style_preset_id="xianxia_liveaction")
        self.assertIn("photorealistic", p_real.lower())
        self.assertNotIn("masterpiece", p_real.lower())

        picked = prov.pick_checkpoint(
            ["animagine-xl-3.1.safetensors", "juggernautXL_v9.safetensors"],
            style_preset_id="xianxia_liveaction",
        )
        self.assertEqual(picked, "juggernautXL_v9.safetensors")
        self.assertEqual(_sdxl_aspect_to_size("9:16", low_vram=True), (576, 1024))

    def test_character_variant_face_anchors_and_backward_compat(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p_anchor = _make_png(Path(tmp) / "anchor.png")
            p_var = _make_png(Path(tmp) / "var.png")
            prof = CharacterProfile.from_dict(
                {
                    "name": "Lâm Phong",
                    "description": "Black robes",
                    "face_anchor_paths": [str(p_anchor)],
                    "face_features": "scar below left eye",
                    "variants": {
                        "thuong_tich": {
                            "label": "Thương tích",
                            "description": "torn blood-stained robes",
                            "ref_images": [str(p_var)],
                        }
                    },
                }
            )
            rt = CharacterProfile.from_dict(prof.to_dict())
            self.assertEqual(rt.effective_face_anchors(), [str(p_anchor)])
            self.assertIsNotNone(rt.get_variant("thuong_tich"))
            self.assertIsNotNone(rt.get_variant("THUONG_TICH"))
            self.assertIsNotNone(rt.get_variant("Thương tích"))
            self.assertEqual(rt.get_variant("THUONG_TICH").description, "torn blood-stained robes")

            old_proj = DramaProject.from_dict({"id": "old1", "title": "Legacy", "shots": [{"id": "s1", "index": 1}]})
            self.assertEqual(old_proj.last_compilation_path, "")
            self.assertTrue(old_proj.shots[0].lipsync_enabled)


class TestPhase2MultiEngineVideo(unittest.TestCase):
    def test_comfyui_wan_workflows_and_credentials(self) -> None:
        cfg = AppConfig(engine="comfyui_wan", comfyui_url="http://127.0.0.1:8188")
        ok, _ = validate_engine_credentials(cfg, "comfyui_wan")
        self.assertTrue(ok)
        ok_fal, _ = validate_engine_credentials(cfg, "fal_kling")
        self.assertFalse(ok_fal)
        cfg.fal_api_key = "fal_test_key"
        self.assertTrue(validate_engine_credentials(cfg, "fal_kling")[0])

        wf_i2v = ComfyUIVideoService.build_i2v_workflow(
            "start.png", "wind blows hanfu robes", "blurry", 480, 832, 81, 20, 6.0, 8.0, 123, "wan2.1.safetensors"
        )
        self.assertIn("WanImageToVideo", {n["class_type"] for n in wf_i2v.values()})
        wf_flf = ComfyUIVideoService.build_flf2v_workflow(
            "s.png", "e.png", "turn around", "blurry", 480, 832, 81, 20, 6.0, 8.0, 123, "wan2.1.safetensors"
        )
        self.assertIn("WanFirstLastFrameToVideo", {n["class_type"] for n in wf_flf.values()})

        # CR-04: Reject VIDEO_EDIT and CHARACTER_SYNC explicitly on Wan & fal.ai
        import threading
        cv = ComfyUIVideoService(cfg)
        fv = FalVideoService(cfg)
        for bad_mode in (VideoMode.VIDEO_EDIT, VideoMode.CHARACTER_SYNC):
            bad_task = VideoTask(mode=bad_mode, prompt="test")
            with self.assertRaises(ValueError):
                cv.generate_video(bad_task, Path("."), lambda _m: None, threading.Event())
            with self.assertRaises(ValueError):
                fv.generate_video(bad_task, Path("."), lambda _m: None, threading.Event())

    def test_fal_queue_mock_and_task_queue_routing_retry(self) -> None:
        _get_qapp()
        cfg = AppConfig(fal_api_key="fal_key_demo")
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            s_img = _make_png(tpath / "s.png", (128, 128))
            e_img = _make_png(tpath / "e.png", (128, 128))

            fal = FalVideoService(cfg)
            sub_resp = MagicMock(status_code=202)
            sub_resp.json.return_value = {"request_id": "req_123"}
            stat_resp = MagicMock(status_code=200)
            stat_resp.json.return_value = {"status": "COMPLETED"}
            res_resp = MagicMock(status_code=200)
            res_resp.json.return_value = {"request_id": "req_123", "video": {"url": "https://cdn.fal.run/out.mp4"}}
            dl_resp = MagicMock(status_code=200, content=b"FAKE_MP4_BYTES")

            with patch.object(fal._session, "post", return_value=sub_resp), patch.object(
                fal._session, "get", side_effect=[stat_resp, res_resp, dl_resp]
            ):
                task = VideoTask(
                    mode=VideoMode.START_END_FRAME,
                    prompt="transition",
                    engine="fal_kling",
                    start_image=str(s_img),
                    end_image=str(e_img),
                )
                saved, req_id = fal.generate_video(task, tpath / "out", lambda _m: None, __import__("threading").Event())
                self.assertEqual(req_id, "req_123")
                self.assertTrue(Path(saved).is_file())

            with patch("app.services.task_queue.load_history", return_value=[]), patch(
                "app.services.task_queue.save_history"
            ):
                qm = TaskQueueManager(AppConfig(engine="interactions"))
                t_wan = VideoTask(
                    mode=VideoMode.IMAGE_TO_VIDEO,
                    prompt="x",
                    engine="comfyui_wan",
                    model="wan2.1",
                    status=TaskStatus.FAILED,
                )
                qm._prepare_task_for_retry(t_wan)
                self.assertEqual(t_wan.engine, "comfyui_wan")
                qm.shutdown()


class TestPhase3LipSyncPipeline(unittest.TestCase):
    def test_ffmpeg_audio_wav_and_pingpong_duration_normalize(self) -> None:
        cfg = AppConfig()
        ffmpeg = resolve_ffmpeg_path(cfg)
        self.assertTrue(ffmpeg)
        ff = FFmpegService(cfg)
        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            short_vid = tp / "short.mp4"
            aud_in = tp / "voice.mp3"
            subprocess.run(
                [ffmpeg, "-y", "-f", "lavfi", "-t", "0.8", "-i", "color=c=navy:s=320x480:r=24", "-c:v", "libx264", str(short_vid)],
                check=True,
                capture_output=True,
            )
            subprocess.run(
                [ffmpeg, "-y", "-f", "lavfi", "-t", "2.1", "-i", "sine=frequency=440:sample_rate=24000", str(aud_in)],
                check=True,
                capture_output=True,
            )
            wav_out = tp / "voice_16k.wav"
            ok_w, msg_w = ff.convert_audio_to_wav(str(aud_in), str(wav_out), sample_rate=16000)
            self.assertTrue(ok_w, msg_w)
            self.assertTrue(wav_out.is_file())

            norm_out = tp / "norm_2s.mp4"
            ok_v, msg_v = ff.normalize_video_duration_for_lipsync(str(short_vid), 2.2, str(norm_out))
            self.assertTrue(ok_v, msg_v)
            info = probe_stream_info(str(norm_out), cfg)
            self.assertGreaterEqual(info["duration"], 2.0)

    def test_lipsync_workflow_stale_and_timeline_selection(self) -> None:
        wf = LipSyncService.build_comfyui_latentsync_workflow("v.mp4", "a.wav")
        self.assertIn("LatentSyncNode", {n["class_type"] for n in wf.values()})
        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            v = tp / "v.mp4"
            a = tp / "a.mp3"
            ls = tp / "ls.mp4"
            v.write_bytes(b"v")
            a.write_bytes(b"a1")
            ls.write_bytes(b"ls")
            shot = StoryboardShot(id="s1", index=1, video_path=str(v), audio_path=str(a), lipsync_video_path=str(ls), lipsync_enabled=True)
            shot.lipsync_audio_sig = shot.compute_audio_sig()
            self.assertFalse(shot.is_lipsync_stale())
            a.write_bytes(b"a2_changed_longer")
            self.assertTrue(shot.is_lipsync_stale())

            proj = DramaProject(id="p1", shots=[shot], aspect_ratio="9:16")
            tl_on = build_timeline_from_project(proj)
            self.assertTrue(tl_on.clips[0].using_lipsync)
            self.assertEqual(tl_on.clips[0].media_path, str(ls))

            shot.lipsync_enabled = False
            tl_off = build_timeline_from_project(proj)
            self.assertFalse(tl_off.clips[0].using_lipsync)
            self.assertEqual(tl_off.clips[0].media_path, str(v))


class TestPhase4CinemaPostProduction916(unittest.TestCase):
    def test_ass_karaoke_and_vertical_916_safe_zone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ass_path = Path(tmp) / "karaoke.ass"
            tl = EditTimeline(
                width=1080,
                height=1920,
                aspect_ratio="9:16",
                subtitle_style="karaoke_word",
                safe_zone_profile="vertical_social_9x16",
                clips=[
                    TimelineClip(
                        shot_id="c1",
                        index=1,
                        duration=3.0,
                        subtitle_cues=[
                            SubtitleCue(
                                start=0.2,
                                end=2.2,
                                text="Ta {bất bại} thiên hạ!",
                                words=[
                                    {"text": "Ta", "start": 0.0, "end": 0.4},
                                    {"text": "{bất", "start": 0.4, "end": 0.9},
                                    {"text": "bại}", "start": 0.9, "end": 1.3},
                                    {"text": "thiên", "start": 1.3, "end": 1.7},
                                    {"text": "hạ!", "start": 1.7, "end": 2.0},
                                ],
                            )
                        ],
                    )
                ],
            )
            self.assertTrue(generate_ass_subtitles(tl, ass_path))
            txt = ass_path.read_text(encoding="utf-8-sig")
            # MarginL = 86 (8%), MarginR = 173 (16%), MarginV = 461 (24%)
            self.assertIn(",86,173,461,1", txt)
            self.assertIn(r"{\kf40}Ta {\kf50}\{bất {\kf40}bại\}", txt)

    def test_real_ffmpeg_916_render_lut_vfx_sfx_intro_outro(self) -> None:
        cfg = AppConfig()
        ffmpeg = resolve_ffmpeg_path(cfg)
        self.assertTrue(ffmpeg)
        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            kf = _make_png(tp / "tiên_cảnh.png", (360, 640), (30, 50, 100))
            vfx_img = _make_png(tp / "aura.png", (360, 640), (60, 40, 10))
            lut = _make_dummy_cube_lut(tp / "màu_phim.cube")
            sfx = tp / "kiếm_khí.wav"
            subprocess.run(
                [ffmpeg, "-y", "-f", "lavfi", "-t", "0.5", "-i", "sine=frequency=880:sample_rate=48000", str(sfx)],
                check=True,
                capture_output=True,
            )

            intro_out, ix, iy = render_character_intro_png("Lâm Phong", "Kim Đan Kỳ", 360, 640, tp / "intro.png")
            self.assertTrue(Path(intro_out).is_file())
            self.assertGreater(iy, 300)

            tl = EditTimeline(
                project_id="ae_cinema",
                width=360,
                height=640,
                fps=24,
                aspect_ratio="9:16",
                lut_path=str(lut),
                lut_intensity=0.60,
                subtitle_style="karaoke_word",
                safe_zone_profile="vertical_social_9x16",
                outro_enabled=True,
                outro_text="Còn tiếp Tập 2...",
                outro_duration=1.2,
                clips=[
                    TimelineClip(
                        shot_id="s1",
                        index=1,
                        source_type="keyframe",
                        media_path=str(kf),
                        ken_burns="none",
                        duration=2.0,
                        dialogue="Kiếm khí phá thương khung!",
                        hud_text="ĐỘT PHÁ KIM ĐAN",
                        intro_card_name="Lâm Phong",
                        intro_card_title="Thái Cổ Kiếm Tông",
                        sfx_path=str(sfx),
                        sfx_volume=0.5,
                        vfx_overlay_path=str(vfx_img),
                        vfx_blend_mode="screen",
                        vfx_opacity=0.35,
                    )
                ],
            )
            out_mp4 = tp / "cinema_916.mp4"
            ok, msg, arts = AutoEditService(cfg).render_timeline(tl, str(out_mp4))
            self.assertTrue(ok, msg)
            self.assertTrue(out_mp4.is_file() and out_mp4.stat().st_size > 2000)
            info = probe_stream_info(str(out_mp4), cfg)
            self.assertEqual((info["width"], info["height"]), (360, 640))
            self.assertTrue(Path(arts["srt"]).is_file())


class TestPhase5LongDramaCompilationAndExpressiveTTS(unittest.TestCase):
    def test_real_ffmpeg_20_clip_chunked_stitch(self) -> None:
        cfg = AppConfig()
        ffmpeg = resolve_ffmpeg_path(cfg)
        self.assertTrue(ffmpeg)
        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            kf = _make_png(tp / "kf.png", (320, 180), (40, 80, 120))
            clips = [
                TimelineClip(
                    shot_id=f"s{i}",
                    index=i + 1,
                    source_type="keyframe",
                    media_path=str(kf),
                    ken_burns="none",
                    duration=1.0,
                    transition="fade" if i % 4 == 0 else "cut",
                    transition_duration=0.2 if i % 4 == 0 else 0.0,
                )
                for i in range(20)
            ]
            tl = EditTimeline(project_id="chunk20", width=320, height=180, fps=24, burn_subtitles=False, clips=clips)
            out = tp / "stitched_20.mp4"
            ok, msg, _ = AutoEditService(cfg).render_timeline(tl, str(out))
            self.assertTrue(ok, msg)
            info = probe_stream_info(str(out), cfg)
            self.assertGreater(info["duration"], 15.0)

    def test_compilation_service_real_merge_and_chapters(self) -> None:
        cfg = AppConfig()
        ffmpeg = resolve_ffmpeg_path(cfg)
        self.assertTrue(ffmpeg)
        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            proj_root = tp / "projects"
            proj_root.mkdir(parents=True, exist_ok=True)
            ep1 = tp / "ep1.mp4"
            ep2 = tp / "ep2.mp4"
            for vid, col in ((ep1, "blue"), (ep2, "green")):
                subprocess.run(
                    [
                        ffmpeg, "-y",
                        "-f", "lavfi", "-t", "1.2", "-i", f"color=c={col}:s=360x640:r=24",
                        "-f", "lavfi", "-t", "1.2", "-i", "anullsrc=r=48000:cl=stereo",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(vid),
                    ],
                    check=True,
                    capture_output=True,
                )
            ep1.with_suffix(".srt").write_text(
                "1\n00:00:00,000 --> 00:00:01,000\nTập một mở màn\n", encoding="utf-8"
            )
            ep2.with_suffix(".srt").write_text(
                "1\n00:00:00,100 --> 00:00:01,100\nTập hai đột phá\n", encoding="utf-8"
            )
            p1 = DramaProject(id="ep01", title="Tập 1 — Khởi Đầu", last_export_path=str(ep1))
            p2 = DramaProject(id="ep02", title="Tập 2 — Trúc Cơ", last_export_path=str(ep2))
            p3 = DramaProject(id="ep03", title="Tập 3 — Chưa Export", last_export_path="")
            for p in (p1, p2, p3):
                d = proj_root / p.id
                d.mkdir(parents=True, exist_ok=True)
                (d / "project.json").write_text(json.dumps(p.to_dict()), encoding="utf-8")

            with patch("app.core.project_store.PROJECTS_DIR", proj_root):
                ok, msg, arts = CompilationService(cfg).compile_episodes(["ep01", "ep02", "ep03"], title="TestComp", insert_episode_cards=True)
                self.assertTrue(ok, msg)
                self.assertIn("Tập 3 — Chưa Export", msg)
                self.assertTrue(Path(arts["video"]).is_file())
                self.assertIn("srt", arts)
                srt_txt = Path(arts["srt"]).read_text(encoding="utf-8")
                self.assertIn("Tập một mở màn", srt_txt)
                self.assertIn("Tập hai đột phá", srt_txt)
                ch_txt = Path(arts["chapters"]).read_text(encoding="utf-8")
                self.assertIn("00:00 Tập 1", ch_txt)
                self.assertIn("Tập 2 — Trúc Cơ", ch_txt)

    def test_gemini_60_shot_batch_chunking_mocked(self) -> None:
        cfg = AppConfig(api_key="AIza_fake_key")
        prov = GeminiScriptProvider(cfg)

        def _fake_generate(model, contents, config):
            # Parse target count from system prompt
            sys_i = getattr(config, "system_instruction", "")
            import re
            m = re.search(r"EXACTLY (\d+) shots", sys_i)
            n = int(m.group(1)) if m else 20
            resp = MagicMock()
            resp.text = json.dumps(
                {
                    "episode_title": "Trường Thiên Tiên Lộ",
                    "synopsis": "Tóm tắt",
                    "characters": [{"name": "Lâm Phong", "role": "Nam chính", "description": "man"}],
                    "locations": [{"name": "Vân Đỉnh", "time_of_day": "Hoàng hôn", "description": "cliff"}],
                    "shots": [
                        {
                            "camera": "Close-Up",
                            "characters": ["Lâm Phong"],
                            "location": "Vân Đỉnh",
                            "image_prompt": "actor close up",
                            "motion_prompt": "wind",
                            "dialogue": f"Câu thoại {i}",
                            "speaker": "Lâm Phong",
                            "emotion": "lạnh lùng",
                            "duration_seconds": 4,
                            "transition": "cut",
                            "hud_text": "",
                        }
                        for i in range(n)
                    ],
                }
            )
            return resp

        fake_client = MagicMock()
        fake_client.models.generate_content.side_effect = _fake_generate
        progress_msgs: list[str] = []
        with patch.object(prov, "_create_client", return_value=fake_client):
            res = prov.generate_storyboard(
                premise="Một thiếu niên tu tiên 60 cảnh",
                style_preset_id="xianxia_liveaction",
                num_shots=50,
                aspect_ratio="9:16",
                on_progress=progress_msgs.append,
            )
        self.assertEqual(len(res["shots"]), 50)
        self.assertEqual([s["index"] for s in res["shots"]][-1], 50)
        self.assertEqual(fake_client.models.generate_content.call_count, 3)  # 20 + 20 + 10
        self.assertGreaterEqual(len(progress_msgs), 3)

    def test_expressive_tts_edge_words_elevenlabs_and_local_mocked(self) -> None:
        cues = _group_word_boundaries([(0.0, 0.4, "Xin"), (0.4, 0.9, "chào")], max_chars=42)
        self.assertEqual(len(cues[0]["words"]), 2)
        self.assertEqual(cues[0]["words"][1]["text"], "chào")

        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            cfg = AppConfig(elevenlabs_api_key="el_test", local_tts_url="http://127.0.0.1:8000")
            tts = TTSProvider(cfg)
            ref_wav = tp / "ref.wav"
            ref_wav.write_bytes(b"RIFF_DUMMY")

            el_resp = MagicMock(status_code=200, content=b"ID3_EL_MP3")
            with patch("app.providers.tts_provider.requests.post", return_value=el_resp), patch(
                "app.providers.tts_provider.probe_audio_duration", return_value=2.0
            ):
                r_el = tts.synthesize("Lời thoại ElevenLabs", tp, "el_1", voice_id="elevenlabs:rachel")
                self.assertTrue(Path(r_el.audio_path).is_file())

            loc_resp = MagicMock(status_code=200, content=b"RIFF_LOCAL_WAV", headers={"Content-Type": "audio/wav"})
            with patch("app.providers.tts_provider.requests.post", return_value=loc_resp) as m_post, patch(
                "app.providers.tts_provider.probe_audio_duration", return_value=2.5
            ):
                r_loc = tts.synthesize(
                    "Giọng clone",
                    tp,
                    "loc_1",
                    voice_id="local_tts:clone",
                    ref_audio_path=str(ref_wav),
                    ref_audio_text="Mẫu giọng",
                )
                self.assertTrue(Path(r_loc.audio_path).suffix == ".wav")
                self.assertEqual(m_post.call_count, 1)

            # CR-07: Local TTS RequestException wraps into clean Vietnamese RuntimeError
            import requests as _req
            with patch("app.providers.tts_provider.requests.post", side_effect=_req.ConnectionError("refused")):
                with self.assertRaises(RuntimeError) as ctx:
                    tts.synthesize("Test err", tp, "loc_err", voice_id="local_tts:clone")
                self.assertIn("Local TTS", str(ctx.exception))

    def test_offscreen_gui_phase1_to_5_panels_and_lipsync_filter(self) -> None:
        _get_qapp()
        cfg = load_config()
        win = MainWindow(cfg)
        try:
            self.assertEqual(win.storyboard_panel.shots_spin.maximum(), 120)
            self.assertGreaterEqual(win.auto_edit_panel.fps_combo.findData(60), 0)
            self.assertTrue(hasattr(win.auto_edit_panel, "lipsync_all_btn"))
            self.assertTrue(hasattr(win.auto_edit_panel, "compile_eps_btn"))
            self.assertTrue(hasattr(win.settings_panel, "elevenlabs_key_edit"))
            self.assertTrue(hasattr(win.settings_panel, "local_tts_url_edit"))
            self.assertTrue(hasattr(win.settings_panel, "comfyui_video_url_edit"))
            self.assertTrue(hasattr(win.char_panel, "face_features_edit"))
            self.assertTrue(hasattr(win.char_panel, "ref_audio_edit"))

            # CR-03: _lipsync_all_shots skips Người dẫn chuyện & logs reason
            with tempfile.TemporaryDirectory() as tmp:
                tp = Path(tmp)
                v = tp / "v.mp4"
                a = tp / "a.mp3"
                v.write_bytes(b"v")
                a.write_bytes(b"a")
                win.auto_edit_panel._project = DramaProject(
                    id="ls_filt",
                    shots=[
                        StoryboardShot(id="s1", index=1, speaker="Người dẫn chuyện", video_path=str(v), audio_path=str(a)),
                        StoryboardShot(id="s2", index=2, speaker="Lâm Phong", video_path=str(v), audio_path=str(a), lipsync_enabled=True),
                    ],
                )
                launched: list[list[StoryboardShot]] = []
                with patch.object(win.auto_edit_panel, "_launch_lipsync_worker", side_effect=lambda sh: launched.append(sh)):
                    win.auto_edit_panel._lipsync_all_shots()
                self.assertEqual(len(launched), 1)
                self.assertEqual([s.id for s in launched[0]], ["s2"])
                self.assertIn("Người dẫn chuyện", win.auto_edit_panel.log_view.toPlainText())
        finally:
            win.close()


if __name__ == "__main__":
    unittest.main()
