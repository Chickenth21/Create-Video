"""Probing and caching ComfyUI server GPU stats, models, and custom node capabilities."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import requests

logger = logging.getLogger(__name__)


@dataclass
class ComfyUICapabilities:
    """Detected hardware and custom-node capabilities of a ComfyUI server."""

    url: str
    reachable: bool = False
    gpu_name: str = ""
    vram_gb: float = 0.0
    checkpoints: list[str] = field(default_factory=list)
    loras: list[str] = field(default_factory=list)
    has_ipadapter_plus: bool = False
    has_ipadapter_faceid: bool = False
    has_instantid: bool = False
    has_facedetailer: bool = False
    has_wan_i2v: bool = False
    has_wan_flf2v: bool = False
    has_latentsync: bool = False
    has_liveportrait: bool = False
    has_rife: bool = False
    node_classes: set[str] = field(default_factory=set)

    def recommended_face_mode(self, preferred: str = "auto") -> str:
        """Choose best available face/identity lock mode given server capabilities."""
        pref = (preferred or "auto").strip().lower()
        if pref in ("faceid_plus_v2", "instantid", "ipadapter_plus", "none"):
            if pref == "none":
                return "none"
            if not self.reachable:
                return pref
            if pref == "faceid_plus_v2" and self.has_ipadapter_faceid:
                return "faceid_plus_v2"
            if pref == "instantid" and self.has_instantid:
                return "instantid"
            if pref == "ipadapter_plus" and self.has_ipadapter_plus:
                return "ipadapter_plus"
        if self.has_ipadapter_faceid:
            return "faceid_plus_v2"
        if self.has_instantid:
            return "instantid"
        if self.has_ipadapter_plus:
            return "ipadapter_plus"
        return "none"

    def summary_vi(self) -> str:
        """Human-readable summary for Settings diagnostics dialog."""
        if not self.reachable:
            return f"Không kết nối được ComfyUI tại {self.url}"
        features: list[str] = []
        if self.has_ipadapter_faceid:
            features.append("FaceID Plus v2")
        if self.has_instantid:
            features.append("InstantID")
        if self.has_ipadapter_plus:
            features.append("IP-Adapter Plus")
        if self.has_facedetailer:
            features.append("FaceDetailer")
        if self.has_wan_i2v:
            features.append("Wan2.1/2.2 I2V")
        if self.has_wan_flf2v:
            features.append("First-Last Frame")
        if self.has_latentsync:
            features.append("LatentSync Lip-Sync")
        if self.has_liveportrait:
            features.append("LivePortrait")
        if self.has_rife:
            features.append("RIFE 60fps")
        feat_str = ", ".join(features) if features else "Chỉ có node cơ bản (txt2img)"
        vram_str = f"{self.vram_gb:.1f} GB VRAM" if self.vram_gb > 0 else "VRAM ?"
        return (
            f"GPU: {self.gpu_name or 'Unknown'} ({vram_str}) | "
            f"{len(self.checkpoints)} Checkpoints, {len(self.loras)} LoRAs | "
            f"Modules: {feat_str}"
        )


def _extract_choice_list(node_obj: Any, input_key: str) -> list[str]:
    if not isinstance(node_obj, dict):
        return []
    req = node_obj.get("input", {}).get("required", {})
    if not isinstance(req, dict):
        return []
    raw = req.get(input_key)
    if isinstance(raw, list) and raw and isinstance(raw[0], list):
        return [str(x) for x in raw[0] if str(x).strip()]
    return []


class ComfyUICapabilityService:
    """Thread-safe 60s TTL cache for ComfyUI server capabilities."""

    _lock = threading.Lock()
    _cache: dict[str, tuple[float, ComfyUICapabilities]] = {}
    _ttl_sec: float = 60.0

    @classmethod
    def invalidate(cls, base_url: str | None = None) -> None:
        with cls._lock:
            if base_url is None:
                cls._cache.clear()
            else:
                cls._cache.pop(base_url.rstrip("/"), None)

    @classmethod
    def probe(
        cls,
        base_url: str,
        timeout: int = 8,
        force_refresh: bool = False,
    ) -> ComfyUICapabilities:
        base = (base_url or "http://127.0.0.1:8188").strip().rstrip("/") or "http://127.0.0.1:8188"
        now = time.monotonic()
        if not force_refresh:
            with cls._lock:
                cached = cls._cache.get(base)
                if cached and (now - cached[0]) < cls._ttl_sec:
                    return cached[1]

        caps = ComfyUICapabilities(url=base)
        session = requests.Session()
        session.headers.update({"User-Agent": "GeminiVideoStudio/1.0"})
        try:
            stats_resp = session.get(f"{base}/system_stats", timeout=timeout)
            if stats_resp.status_code != 200:
                return caps
            caps.reachable = True
            stats = stats_resp.json() if stats_resp.content else {}
            devices = stats.get("devices") if isinstance(stats, dict) else None
            if isinstance(devices, list) and devices and isinstance(devices[0], dict):
                dev = devices[0]
                caps.gpu_name = str(dev.get("name") or dev.get("type") or "")
                vram_total = dev.get("vram_total") or 0
                if vram_total:
                    caps.vram_gb = float(vram_total) / (1024 ** 3)

            info_resp = session.get(f"{base}/object_info", timeout=max(timeout, 12))
            if info_resp.status_code == 200:
                info = info_resp.json()
                if isinstance(info, dict):
                    nodes = set(info.keys())
                    caps.node_classes = nodes
                    caps.checkpoints = _extract_choice_list(
                        info.get("CheckpointLoaderSimple"), "ckpt_name"
                    )
                    caps.loras = _extract_choice_list(info.get("LoraLoader"), "lora_name")
                    caps.has_ipadapter_plus = {
                        "IPAdapterUnifiedLoader",
                        "IPAdapterAdvanced",
                        "PrepImageForClipVision",
                    }.issubset(nodes)
                    caps.has_ipadapter_faceid = caps.has_ipadapter_plus and (
                        "IPAdapterUnifiedLoaderFaceID" in nodes or "IPAdapterFaceID" in nodes
                    )
                    caps.has_instantid = {
                        "InstantIDModelLoader",
                        "ApplyInstantID",
                        "ControlNetLoader",
                    }.issubset(nodes)
                    caps.has_facedetailer = (
                        "FaceDetailer" in nodes and "UltralyticsDetectorProvider" in nodes
                    )
                    caps.has_wan_i2v = (
                        "WanImageToVideo" in nodes
                        or ("UNETLoader" in nodes and "VHS_VideoCombine" in nodes)
                    )
                    caps.has_wan_flf2v = "WanFirstLastFrameToVideo" in nodes or (
                        caps.has_wan_i2v and any("firstlastframe" in n.lower() for n in nodes)
                    )
                    caps.has_latentsync = any("latentsync" in n.lower() for n in nodes)
                    caps.has_liveportrait = any("liveportrait" in n.lower() for n in nodes)
                    caps.has_rife = any("rife" in n.lower() for n in nodes)
        except Exception as exc:
            logger.debug("ComfyUI capability probe failed for %s: %s", base, exc)
            caps.reachable = False
        finally:
            session.close()

        if caps.reachable:
            with cls._lock:
                cls._cache[base] = (now, caps)
        return caps


_CPU_OOM_MARKERS: tuple[str, ...] = (
    "defaultcpuallocator",
    "not enough memory",
    "can't allocate memory",
    "alloc_cpu.cpp",
    "memoryerror",
    "thiếu ram hệ thống",
    "không đủ ram/pagefile",
)

_CUDA_OOM_MARKERS: tuple[str, ...] = (
    "cuda out of memory",
    "outofmemoryerror",
    "allocation on device",
    "cublas_status_alloc_failed",
    "hip out of memory",
    "tràn vram gpu",
)

_MISSING_ASSET_MARKERS: tuple[str, ...] = (
    "filenotfounderror",
    "no such file or directory",
    "no module named",
    "not found",
    "does not exist",
)


def is_cpu_oom_error(text: str) -> bool:
    """Return True when error text indicates host CPU RAM / pagefile exhaustion."""
    low = (text or "").lower()
    if any(m in low for m in _CUDA_OOM_MARKERS):
        return False
    return any(m in low for m in _CPU_OOM_MARKERS)


def is_cuda_oom_error(text: str) -> bool:
    """Return True when error text indicates GPU VRAM exhaustion."""
    low = (text or "").lower()
    return any(m in low for m in _CUDA_OOM_MARKERS)


def is_comfyui_oom_error(text: str) -> bool:
    """Return True when error text indicates either CPU RAM or GPU VRAM OOM."""
    return is_cpu_oom_error(text) or is_cuda_oom_error(text)


def format_comfyui_error(messages: Any, context: str = "ComfyUI") -> str:
    """Parse ComfyUI history status['messages'] into a concise, actionable Vietnamese error."""
    logger.error("%s execution error detail: %r", context, messages)

    node_type = ""
    node_id = ""
    exc_type = ""
    exc_msg = ""

    if isinstance(messages, list):
        for item in messages:
            if (
                isinstance(item, (list, tuple))
                and len(item) >= 2
                and str(item[0]) == "execution_error"
                and isinstance(item[1], dict)
            ):
                err = item[1]
                node_type = str(err.get("node_type") or "").strip()
                node_id = str(err.get("node_id") or "").strip()
                exc_type = str(err.get("exception_type") or "").strip()
                exc_msg = str(err.get("exception_message") or "").strip()
                break
        if not exc_msg:
            for item in reversed(messages):
                if isinstance(item, dict) and item.get("exception_message"):
                    node_type = str(item.get("node_type") or node_type).strip()
                    exc_msg = str(item.get("exception_message") or "").strip()
                    break
                if isinstance(item, str) and item.strip():
                    exc_msg = item.strip()
                    break
    elif isinstance(messages, str):
        exc_msg = messages.strip()

    # Keep only the first meaningful line of exception_message (never raw tracebacks)
    clean_lines = [
        ln.strip()
        for ln in exc_msg.splitlines()
        if ln.strip() and not ln.strip().startswith('File "')
    ]
    summary_line = clean_lines[-1] if len(clean_lines) == 1 else (clean_lines[0] if clean_lines else "")
    if len(summary_line) > 220:
        summary_line = summary_line[:217] + "..."

    node_label = f"{node_type} (#{node_id})" if (node_type and node_id) else (node_type or "Workflow")
    combined = f"{exc_type} {exc_msg}".strip()

    if is_cuda_oom_error(combined):
        return (
            f"{context} tràn VRAM GPU tại node {node_label}.\n"
            f"Chi tiết: {summary_line or 'CUDA out of memory.'}\n"
            "Cách xử lý: Tắt FaceDetailer, giảm số steps/kích thước ảnh trong Cài đặt, hoặc chạy lại start_comfyui.bat."
        )

    if is_cpu_oom_error(combined):
        return (
            f"{context} thiếu RAM hệ thống tại node {node_label}.\n"
            f"Chi tiết: {summary_line or 'Không đủ RAM/Pagefile để cấp phát bộ nhớ.'}\n"
            "Cách xử lý:\n"
            "1) Đóng bớt trình duyệt/app nặng đang chiếm RAM.\n"
            "2) Chạy lại start_comfyui.bat (đã tối ưu giảm 50% RAM cho RTX 3050).\n"
            "3) Nếu máy 16GB RAM vẫn báo lỗi, tăng Windows Virtual Memory (Pagefile >= 16GB)."
        )

    low_comb = combined.lower()
    if any(m in low_comb for m in _MISSING_ASSET_MARKERS):
        return (
            f"{context} thiếu file model hoặc custom node tại {node_label}.\n"
            f"Chi tiết: {summary_line or exc_type or 'Không tìm thấy tài nguyên.'}\n"
            "Cách xử lý: Kiểm tra lại Checkpoint / IP-Adapter trong thư mục ComfyUI\\models hoặc bấm Tải Checkpoint."
        )

    detail = summary_line or exc_type or "Lỗi thực thi không xác định từ ComfyUI."
    return (
        f"{context} gặp lỗi tại node {node_label}.\n"
        f"Chi tiết: {detail}\n"
        "Cách xử lý: Kiểm tra cửa sổ ComfyUI hoặc xem chi tiết kỹ thuật trong logs/app.log."
    )
