"""Comprehensive verification suite for all audit fixes (CR-01..CR-23)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import QEvent, QRect
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication, QLabel, QWidget

from app.config import (
    AppConfig,
    DATA_DIR,
    atomic_write_text,
    backup_corrupt_file,
    load_config,
    resolve_ffmpeg_path,
)
from app.core.project_store import load_project, validate_project_id
from app.core.timeline import EditTimeline, SubtitleCue, TimelineClip
from app.models import (
    DramaProject,
    TaskStatus,
    VideoMode,
    VideoTask,
    load_characters,
    load_locations,
    safe_float,
    safe_int,
)
from app.providers.comfyui_image_provider import ComfyUIImageProvider
from app.providers.free_image_provider import PollinationsImageProvider
from app.providers.gemini_script_provider import parse_storyboard_json
from app.services.auto_edit_service import AutoEditService, generate_ass_subtitles
from app.services.capcut_export_service import CapCutExportService
from app.services.ffmpeg_service import FFmpegService, escape_concat_path
from app.services.task_queue import TaskQueueManager
from app.ui.main_window import MainWindow
from app.ui.panels.start_end_panel import StartEndPanel
from app.ui.panels.zoomable_image_dialog import ZoomableImageDialog
from app.ui.widgets.elided_label import ElidedLabel
from app.ui.widgets.flow_layout import FlowLayout
from app.ui.widgets.image_drop_box import ImageDropBox


def _get_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _make_sample_png(path: Path, size: tuple[int, int] = (320, 180), color=(40, 90, 160)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, color=color)
    img.save(path, format="PNG")
    return path


class TestCoreAndStorage(unittest.TestCase):
    def test_atomic_write_and_backup_corrupt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "cfg.json"
            atomic_write_text(p, '{"ok": 1}')
            self.assertEqual(p.read_text(encoding="utf-8"), '{"ok": 1}')
            backup_corrupt_file(p, ValueError("bad json"))
            baks = list(Path(tmp).glob("cfg.json.corrupt.*.bak"))
            self.assertEqual(len(baks), 1)
            self.assertEqual(baks[0].read_text(encoding="utf-8"), '{"ok": 1}')

    def test_validate_project_id_blocks_traversal(self) -> None:
        self.assertEqual(validate_project_id("dca6923b"), "dca6923b")
        for bad in ("", "../secret", "..\\secret", "a/b", ".hidden", "x" * 100):
            with self.assertRaises(ValueError):
                validate_project_id(bad)

    def test_safe_casts_and_duplicate_shot_reindex(self) -> None:
        self.assertEqual(safe_int("bad", 7), 7)
        self.assertEqual(safe_int("12", 7), 12)
        self.assertEqual(safe_float(None, 3.5), 3.5)
        self.assertEqual(safe_float("2.25", 3.5), 2.25)

        proj = DramaProject.from_dict(
            {
                "id": "p1",
                "shots": [
                    {"id": "s1", "index": 1, "duration_seconds": "bad"},
                    {"id": "s2", "index": 1, "duration_seconds": 5},
                ],
            }
        )
        self.assertEqual([s.index for s in proj.shots], [1, 2])
        self.assertEqual(proj.shots[0].duration_seconds, 4)

    def test_timeline_fps_duration_and_subtitle_clamping(self) -> None:
        tl = EditTimeline.from_dict(
            {
                "fps": 60,
                "clips": [
                    {
                        "shot_id": "c1",
                        "duration": 300.0,
                        "audio_duration": 10.0,
                        "subtitle_cues": [
                            {"start": -2.0, "end": 500.0, "text": "Xin chào"},
                        ],
                    }
                ],
            }
        )
        self.assertEqual(tl.fps, 60)
        self.assertEqual(tl.clips[0].duration, 300.0)
        cue = tl.clips[0].subtitle_cues[0]
        self.assertGreaterEqual(cue.start, 0.0)
        self.assertLessEqual(cue.end, 300.0)

    def test_real_data_compatibility_read_only(self) -> None:
        cfg = load_config()
        self.assertIsInstance(cfg, AppConfig)
        chars = load_characters()
        self.assertIsInstance(chars, list)
        locs = load_locations()
        self.assertIsInstance(locs, list)
        proj = load_project("dca6923b")
        if (DATA_DIR / "projects" / "dca6923b" / "project.json").is_file():
            self.assertIsNotNone(proj)


class TestProviders(unittest.TestCase):
    def test_parse_storyboard_json_fenced_and_trailing_comma(self) -> None:
        raw = '```json\n{"episode_title": "Tap 1", "shots": [{"index": 1,},],}\n```'
        parsed = parse_storyboard_json(raw)
        self.assertEqual(parsed["episode_title"], "Tap 1")
        self.assertEqual(len(parsed["shots"]), 1)

    def test_comfyui_workflow_pad_start_at_and_upload_cache(self) -> None:
        cfg = AppConfig()
        prov = ComfyUIImageProvider(cfg)
        with tempfile.TemporaryDirectory() as tmp:
            ref = _make_sample_png(Path(tmp) / "char.png")
            wf = ComfyUIImageProvider.build_workflow(
                checkpoint="model.safetensors",
                positive_prompt="hero boy",
                negative_prompt="blurry",
                width=512,
                height=512,
                seed=123,
                steps=10,
                cfg=5.0,
            )
            ksampler_nodes = [n for n in wf.values() if n.get("class_type") == "KSampler"]
            self.assertTrue(ksampler_nodes and ksampler_nodes[0]["inputs"]["seed"] == 123)

            with patch.object(prov._session, "post") as mock_post:
                resp = MagicMock()
                resp.status_code = 200
                resp.json.return_value = {"name": "uploaded_char.png"}
                resp.raise_for_status.return_value = None
                mock_post.return_value = resp
                name1 = prov._upload_reference_image(ref)
                name2 = prov._upload_reference_image(ref)
                self.assertEqual(name1, "uploaded_char.png")
                self.assertEqual(name2, "uploaded_char.png")
                self.assertEqual(mock_post.call_count, 1)

            ipa_wf = ComfyUIImageProvider.build_workflow(
                checkpoint="model.safetensors",
                positive_prompt="hero boy",
                negative_prompt="blurry",
                width=512,
                height=512,
                seed=456,
                steps=10,
                cfg=5.0,
                ref_image_name="uploaded_char.png",
                ipadapter_weight=0.65,
            )
            prep_nodes = [n for n in ipa_wf.values() if n.get("class_type") == "PrepImageForClipVision"]
            ipa_nodes = [n for n in ipa_wf.values() if n.get("class_type") == "IPAdapterAdvanced"]
            self.assertTrue(prep_nodes and prep_nodes[0]["inputs"]["crop_position"] == "pad")
            self.assertTrue(ipa_nodes and abs(ipa_nodes[0]["inputs"]["start_at"] - 0.20) < 1e-6)

    def test_pollinations_does_not_retry_on_404(self) -> None:
        cfg = AppConfig()
        prov = PollinationsImageProvider(cfg)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out.png"
            resp = MagicMock()
            resp.status_code = 404
            resp.text = "Not Found"
            with patch.object(prov._session, "get", return_value=resp) as mock_get:
                with self.assertRaises(RuntimeError):
                    prov.generate_image(prompt="test", output_path=out)
                self.assertEqual(mock_get.call_count, 1)

    def test_tts_boundary_dedup_and_none_guard(self) -> None:
        from app.providers.tts_provider import TTSProvider

        class _FakeComm:
            def __init__(self, *args, **kwargs):
                self.max_retries = kwargs.get("max_retries")

            async def stream(self):
                yield {"type": "audio", "data": b"ID3dummy"}
                yield {"type": "WordBoundary", "offset": None, "duration": 1_000_000, "text": "Xin"}
                yield {"type": "WordBoundary", "offset": 2_000_000, "duration": 1_000_000, "text": "chào"}
                yield {"type": "SentenceBoundary", "offset": 0, "duration": 3_000_000, "text": "Xin chào"}

        prov = TTSProvider(AppConfig())
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            stale_wav = out_dir / "shot_01.wav"
            stale_wav.write_bytes(b"RIFF")
            with patch("edge_tts.Communicate", _FakeComm), patch(
                "app.providers.tts_provider.probe_audio_duration", return_value=1.5
            ):
                res = prov._synthesize_edge(
                    text="Xin chào",
                    output_dir=out_dir,
                    stem="shot_01",
                    voice_id="vi-VN-NamMinhNeural",
                    voice_rate="+0%",
                )
            self.assertFalse(stale_wav.exists())
            self.assertTrue(Path(res.audio_path).is_file())
            self.assertEqual(len(res.segments), 1)
            self.assertIn("Xin chào", res.segments[0]["text"])


class TestServicesAndFFmpeg(unittest.TestCase):
    def test_escape_concat_path(self) -> None:
        escaped = escape_concat_path("D:/It's/clip'1.mp4")
        self.assertIn("'\\''", escaped)
        self.assertNotIn("\\'", escaped.replace("'\\''", ""))

    def test_capcut_non_overlapping_timerange_bgm_loop_and_meta(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            img1 = _make_sample_png(tpath / "k1.png")
            img2 = _make_sample_png(tpath / "k2.png")
            bgm = tpath / "bgm.wav"
            ffmpeg = resolve_ffmpeg_path(AppConfig())
            self.assertTrue(ffmpeg, "ffmpeg.exe required for pipeline tests")
            subprocess.run(
                [ffmpeg, "-y", "-f", "lavfi", "-t", "2.0", "-i", "anullsrc=r=44100:cl=stereo", str(bgm)],
                check=True,
                capture_output=True,
            )

            tl = EditTimeline(
                project_id="test_cc",
                project_title="CapCut Test",
                width=1280,
                height=720,
                fps=24,
                bgm_path=str(bgm),
                bgm_volume=0.25,
                clips=[
                    TimelineClip(
                        shot_id="s1",
                        index=1,
                        source_type="keyframe",
                        media_path=str(img1),
                        duration=4.0,
                        speed=2.0,
                        transition="fade",
                        transition_duration=0.5,
                        hud_text="SYSTEM READY",
                    ),
                    TimelineClip(
                        shot_id="s2",
                        index=2,
                        source_type="keyframe",
                        media_path=str(img2),
                        duration=5.0,
                        dialogue="Lời thoại thử",
                    ),
                ],
            )
            ok, msg, draft_dir = CapCutExportService().export_timeline(
                tl, target_parent_dir=str(tpath / "exports"), copy_media=True
            )
            self.assertTrue(ok, msg)
            d = Path(draft_dir)
            draft = json.loads((d / "draft_content.json").read_text(encoding="utf-8"))
            meta = json.loads((d / "draft_meta_info.json").read_text(encoding="utf-8"))

            v_tracks = [t for t in draft["tracks"] if t["type"] == "video"]
            segs = v_tracks[0]["segments"]
            self.assertEqual(len(segs), 2)
            # Non-overlapping contiguous main video track
            self.assertEqual(segs[0]["target_timerange"]["start"], 0)
            self.assertEqual(
                segs[1]["target_timerange"]["start"],
                segs[0]["target_timerange"]["duration"],
            )
            # BGM looped >= total 9s (9_000_000 us)
            a_tracks = [t for t in draft["tracks"] if t["type"] == "audio"]
            self.assertGreaterEqual(len(a_tracks[0]["segments"]), 4)
            # materials_audios populated (type == 1 in draft_meta_info)
            mats_audio = [m for m in meta["draft_materials"] if m["type"] == 1][0]["value"]
            self.assertGreaterEqual(len(mats_audio), 1)

    def test_ffmpeg_heterogeneous_merge_and_autoedit_render(self) -> None:
        cfg = AppConfig()
        ffmpeg = resolve_ffmpeg_path(cfg)
        self.assertTrue(ffmpeg, "ffmpeg.exe required for FFmpeg integration tests")
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            v1 = tpath / "v1_640x360_24.mp4"
            v2 = tpath / "v2_854x480_30.mp4"
            subprocess.run(
                [
                    ffmpeg, "-y",
                    "-f", "lavfi", "-t", "1.5", "-i", "color=c=blue:s=640x360:r=24",
                    "-f", "lavfi", "-t", "1.5", "-i", "sine=frequency=440:sample_rate=44100",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(v1),
                ],
                check=True,
                capture_output=True,
            )
            subprocess.run(
                [
                    ffmpeg, "-y",
                    "-f", "lavfi", "-t", "2.0", "-i", "color=c=red:s=854x480:r=30",
                    "-f", "lavfi", "-t", "2.0", "-i", "sine=frequency=660:sample_rate=48000",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(v2),
                ],
                check=True,
                capture_output=True,
            )

            ff = FFmpegService(cfg)
            merged_out = tpath / "merged_out.mp4"
            ok_m, msg_m = ff.merge_videos([str(v1), str(v2)], str(merged_out))
            self.assertTrue(ok_m, msg_m)
            self.assertTrue(merged_out.is_file() and merged_out.stat().st_size > 1000)

            # AutoEditService: ASS brace escape + atempo chain + 2-clip render with fade, HUD, speed & trim_end
            self.assertEqual(AutoEditService._build_atempo_chain(0.25), ["atempo=0.5", "atempo=0.5000"])
            self.assertEqual(AutoEditService._build_atempo_chain(4.0), ["atempo=2.0", "atempo=2.0000"])

            ass_path = tpath / "test.ass"
            img_kf = _make_sample_png(tpath / "kf.png")
            tl = EditTimeline(
                project_id="ae_test",
                width=640,
                height=360,
                fps=24,
                burn_subtitles=True,
                burn_hud=True,
                clips=[
                    TimelineClip(
                        shot_id="c1",
                        index=1,
                        source_type="keyframe",
                        media_path=str(img_kf),
                        ken_burns="none",
                        duration=1.5,
                        transition="fade",
                        transition_duration=0.3,
                        hud_text="HỆ THỐNG KÍCH HOẠT",
                        dialogue="Kiểm tra {ngoặc nhọn} tiếng Việt",
                    ),
                    TimelineClip(
                        shot_id="c2",
                        index=2,
                        source_type="video",
                        media_path=str(v2),
                        duration=1.2,
                        trim_start=0.2,
                        trim_end=0.3,
                        speed=1.5,
                        dialogue="Cảnh hai tốc độ nhanh",
                    ),
                ],
            )
            generate_ass_subtitles(tl, ass_path)
            ass_txt = ass_path.read_text(encoding="utf-8-sig")
            self.assertIn(r"\{ngoặc nhọn\}", ass_txt)

            final_mp4 = tpath / "ae_final.mp4"
            ok_ae, msg_ae, artifacts = AutoEditService(cfg).render_timeline(tl, str(final_mp4))
            self.assertTrue(ok_ae, msg_ae)
            self.assertTrue(final_mp4.is_file() and final_mp4.stat().st_size > 2000)
            self.assertTrue(Path(artifacts["srt"]).is_file())

    def test_task_queue_snapshot_retry_filter_and_shutdown(self) -> None:
        _get_qapp()
        cfg = AppConfig()
        with patch("app.services.task_queue.load_history", return_value=[]), patch(
            "app.services.task_queue.save_history"
        ):
            qm = TaskQueueManager(cfg)
            t_done = VideoTask(mode=VideoMode.TEXT_TO_VIDEO, prompt="done", status=TaskStatus.COMPLETED)
            t_fail = VideoTask(mode=VideoMode.TEXT_TO_VIDEO, prompt="fail", status=TaskStatus.FAILED)
            t_pend = VideoTask(mode=VideoMode.TEXT_TO_VIDEO, prompt="pend", status=TaskStatus.PENDING)
            qm.tasks = [t_done, t_fail, t_pend]

            snap = qm.list_tasks_snapshot()
            self.assertEqual(len(snap), 3)
            self.assertIsNot(snap, qm.tasks)

            with patch.object(qm, "start_pending"):
                qm.retry_tasks([t_done.id, t_fail.id])
            self.assertEqual(t_done.status, TaskStatus.COMPLETED)
            self.assertEqual(t_fail.status, TaskStatus.PENDING)

            qm.shutdown()
            self.assertEqual(t_fail.status, TaskStatus.CANCELLED)
            self.assertEqual(t_pend.status, TaskStatus.CANCELLED)


class TestOffscreenGUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _get_qapp()

    def test_widgets_behavior(self) -> None:
        lbl = ElidedLabel("Very long sample text that overflows cleanly")
        lbl.resize(60, 24)
        lbl.setToolTip("")
        self.assertIn("Very long", lbl.toolTip())

        host = QWidget()
        layout = FlowLayout(host, margin=0, h_spacing=6, v_spacing=6)
        wide = QLabel("This is a very long sample label text used to force sizeHint width > 120px")
        layout.addWidget(wide)
        h = layout.heightForWidth(120)
        self.assertGreater(h, 0)
        layout.setGeometry(QRect(0, 0, 120, h))
        self.assertLessEqual(wide.geometry().width(), 120)

        box = ImageDropBox()
        emitted: list[str] = []
        box.image_changed.connect(emitted.append)
        box.clear()  # already empty -> must not emit
        self.assertEqual(emitted, [])

    def test_zoomable_dialog_gallery_and_start_end_staged_preserve(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p1 = str(_make_sample_png(Path(tmp) / "a.png"))
            p2 = str(_make_sample_png(Path(tmp) / "b.png"))
            dlg = ZoomableImageDialog("", image_paths=[p1, p2])
            self.assertEqual(len(dlg._paths), 2)
            dlg.close()

            cfg = AppConfig(api_key="")
            panel = StartEndPanel(cfg)
            panel._staged_pairs = [(p1, p2, "Transition test")]
            panel.staged_table.insertRow(0)
            with patch.dict(os.environ, {"GEMINI_API_KEY": ""}, clear=False):
                panel._submit(auto_start=True)
            self.assertEqual(len(panel._staged_pairs), 1)
            panel.close()

    def test_main_window_init_and_close_event(self) -> None:
        with patch("app.ui.main_window.load_config", return_value=AppConfig()):
            win = MainWindow()
            ev = QCloseEvent()
            win.closeEvent(ev)
            self.assertTrue(ev.isAccepted())
            win.deleteLater()


if __name__ == "__main__":
    unittest.main()
