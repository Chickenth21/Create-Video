"""TDD regression tests for ComfyUI CPU OOM recovery, error formatting, and CharacterSyncPanel layout."""

from __future__ import annotations

import logging
import os
import tempfile
import threading
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtWidgets import QApplication, QScrollArea, QSplitter

from app.config import AppConfig
from app.providers.comfyui_image_provider import ComfyUIImageProvider
from app.services.comfyui_capability import ComfyUICapabilities
from app.ui.panels.character_sync_panel import CharacterSyncPanel


def _make_png_bytes() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (64, 64), (100, 140, 220)).save(buf, format="PNG")
    return buf.getvalue()


class TestComfyUIErrorFormattingAndOOM(unittest.TestCase):
    """AC-01, AC-02, AC-03 verification for OOM guard and error summarization."""

    def test_start_comfyui_bat_has_memory_saving_flags_and_crlf(self) -> None:
        bat_path = Path(r"d:\Render Video\start_comfyui.bat")
        raw = bat_path.read_bytes()
        self.assertIn(b"\r\n", raw, "start_comfyui.bat must use Windows CRLF")
        txt = raw.decode("utf-8", errors="replace")
        for flag in (
            "--windows-standalone-build",
            "--lowvram",
            "--fp8_e4m3fn-unet",
            "--disable-pinned-memory",
            "--cache-none",
            "--listen 127.0.0.1",
            "--port %COMFY_PORT%",
        ):
            self.assertIn(flag, txt)

    def test_format_comfyui_error_cpu_oom_cuda_oom_missing_and_malformed(self) -> None:
        from app.services.comfyui_capability import format_comfyui_error, is_comfyui_oom_error

        tb_lines = [f'  File "C:/ComfyUI/comfy/samplers.py", line {100 + i}, in sample\n' for i in range(45)]
        cpu_messages = [
            ["execution_start", {"prompt_id": "abc", "timestamp": 123}],
            [
                "execution_error",
                {
                    "prompt_id": "abc",
                    "node_id": "5",
                    "node_type": "KSampler",
                    "exception_type": "RuntimeError",
                    "exception_message": "enforce fail at alloc_cpu.cpp:117: DefaultCPUAllocator: not enough memory: you tried to allocate 1892352 bytes.",
                    "traceback": tb_lines,
                },
            ],
        ]
        self.assertTrue(is_comfyui_oom_error("DefaultCPUAllocator: not enough memory"))
        with self.assertLogs("app.services.comfyui_capability", level=logging.ERROR) as cm:
            msg = format_comfyui_error(cpu_messages)
        self.assertLessEqual(len(msg.splitlines()), 8)
        self.assertNotIn("execution_start", msg)
        self.assertNotIn("samplers.py", msg)
        self.assertIn("KSampler", msg)
        self.assertTrue("RAM" in msg or "Pagefile" in msg)
        self.assertTrue(any("alloc_cpu.cpp" in entry for entry in cm.output))

        cuda_messages = [
            [
                "execution_error",
                {
                    "node_id": "5",
                    "node_type": "KSampler",
                    "exception_type": "OutOfMemoryError",
                    "exception_message": "CUDA out of memory. Tried to allocate 256.00 MiB",
                    "traceback": tb_lines,
                },
            ]
        ]
        cuda_msg = format_comfyui_error(cuda_messages)
        self.assertLessEqual(len(cuda_msg.splitlines()), 8)
        self.assertIn("VRAM", cuda_msg)

        missing_messages = [
            [
                "execution_error",
                {
                    "node_id": "11",
                    "node_type": "IPAdapterUnifiedLoader",
                    "exception_type": "FileNotFoundError",
                    "exception_message": "ip-adapter-plus_sdxl_vit-h.safetensors not found",
                    "traceback": [],
                },
            ]
        ]
        miss_msg = format_comfyui_error(missing_messages)
        self.assertLessEqual(len(miss_msg.splitlines()), 8)
        self.assertIn("IPAdapterUnifiedLoader", miss_msg)

        for weird in (None, [], "raw error string", [{"weird": 1}]):
            out = format_comfyui_error(weird)
            self.assertIsInstance(out, str)
            self.assertTrue(len(out.strip()) > 0)
            self.assertLessEqual(len(out.splitlines()), 8)

        # Round-trip detection even when raw exception_message is empty
        empty_mem_msg = format_comfyui_error(
            [["execution_error", {"node_type": "KSampler", "exception_type": "MemoryError", "exception_message": ""}]]
        )
        self.assertTrue(is_comfyui_oom_error(empty_mem_msg))

    def test_comfyui_video_service_formats_execution_error(self) -> None:
        from app.services.comfyui_video_service import ComfyUIVideoService

        svc = ComfyUIVideoService(AppConfig(comfyui_url="http://127.0.0.1:8188"))
        tb_lines = [f'  File "C:/ComfyUI/comfy/samplers.py", line {i}, in sample\n' for i in range(45)]
        post_resp = MagicMock()
        post_resp.status_code = 200
        post_resp.json.return_value = {"prompt_id": "vid-err-1"}
        get_resp = MagicMock()
        get_resp.status_code = 200
        get_resp.json.return_value = {
            "vid-err-1": {
                "status": {
                    "status_str": "error",
                    "messages": [
                        [
                            "execution_error",
                            {
                                "node_id": "9",
                                "node_type": "KSamplerAdvanced",
                                "exception_type": "RuntimeError",
                                "exception_message": "DefaultCPUAllocator: not enough memory",
                                "traceback": tb_lines,
                            },
                        ]
                    ],
                }
            }
        }
        cancel_ev = threading.Event()
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(svc._session, "post", return_value=post_resp), patch.object(
                svc._session, "get", return_value=get_resp
            ):
                with self.assertRaises(RuntimeError) as ctx:
                    svc._execute_video_workflow(
                        workflow={"1": {}},
                        output_path=Path(tmp) / "out.mp4",
                        on_progress=lambda _m: None,
                        cancel_event=cancel_ev,
                    )
        err_str = str(ctx.exception)
        self.assertLessEqual(len(err_str.splitlines()), 8)
        self.assertIn("ComfyUI Video", err_str)
        self.assertIn("KSamplerAdvanced", err_str)
        self.assertNotIn("samplers.py", err_str)

    def test_generate_character_views_calls_free_between_views_and_tolerates_404(self) -> None:
        cfg = AppConfig(image_provider="comfyui_free", comfyui_url="http://127.0.0.1:8188")
        provider = ComfyUIImageProvider(cfg)
        caps = ComfyUICapabilities(
            url="http://127.0.0.1:8188",
            reachable=True,
            vram_gb=4.0,
            checkpoints=["animagine-xl-3.1.safetensors"],
            has_ipadapter_plus=False,
        )

        post_calls: list[tuple[str, dict]] = []
        png_bytes = _make_png_bytes()

        def fake_post(url, json=None, files=None, timeout=None):
            post_calls.append((url, dict(json or {})))
            resp = MagicMock()
            if url.endswith("/free"):
                resp.status_code = 404  # Verify old ComfyUI 404 on /free does not break flow
                return resp
            resp.status_code = 200
            resp.json.return_value = {"prompt_id": f"pid-{len(post_calls)}"}
            return resp

        def fake_get(url, params=None, timeout=None):
            resp = MagicMock()
            resp.status_code = 200
            if "/history/" in url:
                pid = url.rsplit("/", 1)[-1]
                resp.json.return_value = {
                    pid: {
                        "status": {"status_str": "success", "completed": True},
                        "outputs": {"7": {"images": [{"filename": "a.png", "subfolder": "", "type": "output"}]}},
                    }
                }
            elif url.endswith("/view"):
                resp.content = png_bytes
            return resp

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            with patch.object(provider, "probe_capabilities", return_value=caps), patch.object(
                provider._session, "post", side_effect=fake_post
            ), patch.object(provider._session, "get", side_effect=fake_get):
                paths = provider.generate_character_views(
                    character_name="Lam Phong",
                    description="young cultivator",
                    style_preset_id="anime_2d",
                    output_dir=out_dir,
                )
            self.assertEqual(len(paths), 4)
            free_calls = [payload for url, payload in post_calls if url.endswith("/free")]
            # Must call /free before views 2, 3, 4 (3 times total)
            self.assertEqual(len(free_calls), 3)
            self.assertEqual(free_calls[0], {"unload_models": False, "free_memory": True})

    def test_generate_image_oom_retries_once_then_falls_back_txt2img(self) -> None:
        cfg = AppConfig(image_provider="comfyui_free", comfyui_url="http://127.0.0.1:8188")
        provider = ComfyUIImageProvider(cfg)
        caps = ComfyUICapabilities(
            url="http://127.0.0.1:8188",
            reachable=True,
            vram_gb=4.0,
            checkpoints=["animagine-xl-3.1.safetensors"],
            has_ipadapter_plus=True,
        )

        with tempfile.TemporaryDirectory() as tmp:
            ref_path = Path(tmp) / "ref.png"
            ref_path.write_bytes(_make_png_bytes())
            out_path = Path(tmp) / "out.png"

            calls: list[dict] = []
            free_payloads: list[dict] = []

            def fake_post(url, json=None, files=None, timeout=None):
                resp = MagicMock()
                resp.status_code = 200
                if url.endswith("/free"):
                    free_payloads.append(dict(json or {}))
                return resp

            def fake_exec(workflow, output_path, cancel_event=None, on_progress=None, timeout_sec=300.0):
                calls.append(workflow)
                if len(calls) <= 2:
                    raise RuntimeError("Lỗi tại node KSampler: thiếu RAM (DefaultCPUAllocator)")
                output_path.write_bytes(_make_png_bytes())
                return str(output_path)

            cancel_ev = threading.Event()
            with patch.object(provider, "probe_capabilities", return_value=caps), patch.object(
                provider, "_upload_reference_image", return_value="ref.png"
            ), patch.object(provider, "_execute_workflow", side_effect=fake_exec), patch.object(
                provider._session, "post", side_effect=fake_post
            ):
                with patch.object(cancel_ev, "wait", return_value=False):
                    result = provider.generate_image(
                        prompt="cultivator portrait",
                        output_path=out_path,
                        reference_images=[str(ref_path)],
                        cancel_event=cancel_ev,
                    )
            self.assertEqual(result, str(out_path))
            # 1st fail (IP-Adapter) -> retry OOM with IP-Adapter (2nd fail) -> txt2img fallback (3rd pass)
            self.assertEqual(len(calls), 3)
            self.assertIn("12", calls[0])
            self.assertNotIn("12", calls[2])
            self.assertTrue(any(p.get("unload_models") is True for p in free_payloads))


class TestCharacterSyncPanelDialogAndSplitter(unittest.TestCase):
    """AC-04 & AC-05 verification for error dialog truncation and 50/50 splitter."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def test_on_sheet_err_truncates_long_error_dialog(self) -> None:
        panel = CharacterSyncPanel(AppConfig())
        for sample_err in (
            "\n".join(f"Line {i}: {'x' * 80}" for i in range(50)),
            "\n".join(f"Short line {i}" for i in range(15)),
            "\n".join(["A" * 59 for _ in range(10)]) + "\nOverflow",
        ):
            with patch("app.ui.panels.character_sync_panel.QMessageBox.warning") as mock_warn:
                panel._on_sheet_err(sample_err)
            mock_warn.assert_called_once()
            shown_text = mock_warn.call_args.args[2]
            self.assertLessEqual(len(shown_text.splitlines()), 10)
            self.assertLessEqual(len(shown_text), 600)
        panel.close()

    def test_splitter_balance_and_progress_button_at_laptop_resolutions(self) -> None:
        panel = CharacterSyncPanel(AppConfig())
        splitter = panel.findChild(QSplitter)
        self.assertIsNotNone(splitter)
        pane0 = splitter.widget(0)
        pane1 = splitter.widget(1)

        # Emulate laptop available panel sizes after sidebar (~250px)
        for pw, ph in ((1008, 640), (1094, 688)):
            panel.resize(pw, ph)
            panel.show()
            self._app.processEvents()
            sizes = splitter.sizes()
            total = sum(sizes)
            self.assertGreater(total, 0)
            ratio0 = sizes[0] / total
            ratio1 = sizes[1] / total
            self.assertGreaterEqual(ratio0, 0.45, f"Left pane too narrow at {pw}x{ph}: {sizes}")
            self.assertLessEqual(ratio0, 0.55, f"Left pane skewed wide at {pw}x{ph}: {sizes}")
            self.assertGreaterEqual(ratio1, 0.45, f"Right pane crushed at {pw}x{ph}: {sizes}")
            self.assertLessEqual(pane0.minimumSizeHint().width(), 360)
            self.assertLessEqual(pane1.minimumSizeHint().width(), 360)

        # Progress updates must NOT expand gen_sheet_btn width with long strings
        panel._on_sheet_progress("1/4 Chính diện · GPU <6GB VRAM: tự tắt FaceDetailer & giảm size nhẹ...")
        self.assertLessEqual(len(panel.gen_sheet_btn.text()), 28)
        self.assertIn("1/4 Chính diện", panel.gen_sheet_btn.toolTip())
        panel.close()


if __name__ == "__main__":
    unittest.main()
