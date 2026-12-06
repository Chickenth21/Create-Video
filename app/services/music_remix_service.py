"""Music Style Transfer & Remix service supporting Cloud APIs (Google Lyria, fal.ai ACE-Step, Suno) and Local GPU/FFmpeg."""

from __future__ import annotations

import base64
import importlib.util
import json
import logging
import mimetypes
import os
import re
import uuid
import shlex
import shutil
import subprocess
import sys
import threading
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

import requests
from google import genai
from google.genai import types

from app.config import AppConfig, get_effective_api_key
from app.providers.gemini_script_provider import FALLBACK_SCRIPT_MODELS
from app.services.auto_edit_service import probe_media_duration
from app.services.ffmpeg_service import FFmpegService

logger = logging.getLogger(__name__)

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

DEFAULT_LYRIA_MODELS = [
    "lyria-3-clip-preview",
    "lyria-3.5",
    "lyria-3-pro-preview",
]


@dataclass(frozen=True)
class GenrePreset:
    """Preset defining target music genre tags, AI arrangement prompt, and FFmpeg DSP filter."""

    id: str
    name_vi: str
    tags_en: str
    arrangement_prompt: str
    dsp_filter: str


MUSIC_GENRE_PRESETS: dict[str, GenrePreset] = {
    "lofi": GenrePreset(
        id="lofi",
        name_vi="Lo-Fi Chill / Study Beats",
        tags_en="lofi, chillhop, warm rhodes piano, dusty vinyl crackle, soft boom bap drums, relaxed",
        arrangement_prompt="warm lo-fi hip-hop arrangement, mellow Rhodes electric piano chords, dusty vinyl texture, soft muted snare and deep warm sub bass",
        dsp_filter="aresample=44100,asetrate=44100*0.92,aresample=48000,lowpass=f=4200,aecho=0.8:0.85:45:0.22",
    ),
    "edm_vinahouse": GenrePreset(
        id="edm_vinahouse",
        name_vi="EDM / Vinahouse Remix (Sôi động)",
        tags_en="edm, vinahouse, high energy, punchy 4-on-the-floor kick, bright synth lead, club drop",
        arrangement_prompt="energetic club EDM / Vinahouse dance arrangement, 132 BPM driving four-on-the-floor kick, bouncy off-beat bassline, bright supersaw synth lead",
        dsp_filter="atempo=1.08,equalizer=f=65:width_type=o:width=1.4:g=5,equalizer=f=8500:width_type=o:width=1.5:g=3,acompressor=threshold=-16dB:ratio=3:attack=10:release=120",
    ),
    "acoustic": GenrePreset(
        id="acoustic",
        name_vi="Acoustic Guitar / Unplugged Mộc",
        tags_en="acoustic, fingerstyle acoustic guitar, cajon, warm intimate unplugged folk",
        arrangement_prompt="intimate acoustic unplugged arrangement, clean steel-string acoustic guitar strumming and fingerpicking, subtle cajon percussion, warm studio room feel",
        dsp_filter="equalizer=f=220:width_type=o:width=1.5:g=2.5,equalizer=f=3200:width_type=o:width=1.5:g=2.0,aecho=0.8:0.88:30:0.15",
    ),
    "ballad_piano": GenrePreset(
        id="ballad_piano",
        name_vi="Ballad Piano & Dây (Sâu lắng)",
        tags_en="piano ballad, emotional grand piano, cinematic strings, slow tempo, heartfelt",
        arrangement_prompt="emotional pop ballad arrangement, expressive grand piano arpeggios, lush legato cello and violin strings, soft cinematic swells",
        dsp_filter="equalizer=f=300:width_type=o:width=1.5:g=2.0,aecho=0.8:0.9:65:0.28,lowpass=f=12000",
    ),
    "rock": GenrePreset(
        id="rock",
        name_vi="Pop Rock / Alternative Rock",
        tags_en="rock, electric guitar crunch, live acoustic drums, driving bass guitar, energetic",
        arrangement_prompt="anthemic pop rock band arrangement, crunchy overdriven electric rhythm guitars, punchy live acoustic drum kit, driving electric bass",
        dsp_filter="equalizer=f=120:width_type=o:width=1.2:g=3,equalizer=f=2400:width_type=o:width=1.2:g=3.5,acompressor=threshold=-14dB:ratio=4",
    ),
    "bolero": GenrePreset(
        id="bolero",
        name_vi="Bolero / Nhạc Vàng Trữ tình",
        tags_en="vietnamese bolero, slow rumba rhythm, nylon guitar, nostalgic accordion, warm bass",
        arrangement_prompt="classic Vietnamese Bolero arrangement, gentle rumba percussion, expressive nylon-string guitar fills, warm nostalgic strings and soft bass",
        dsp_filter="atempo=0.95,equalizer=f=180:width_type=o:width=1.5:g=2.5,aecho=0.8:0.88:55:0.25",
    ),
    "phonk": GenrePreset(
        id="phonk",
        name_vi="Drift Phonk / Trap Nặng Bass",
        tags_en="drift phonk, cowbell melody, distorted 808 bass, trap hi-hats, dark aggressive",
        arrangement_prompt="dark aggressive drift phonk arrangement, signature 808 cowbell melody, heavy saturated 808 sub bass, crisp trap hi-hat rolls",
        dsp_filter="aresample=44100,asetrate=44100*0.90,aresample=48000,equalizer=f=55:width_type=o:width=1.2:g=6.5,acompressor=threshold=-15dB:ratio=4.5",
    ),
    "synthwave": GenrePreset(
        id="synthwave",
        name_vi="Synthwave / Retro 80s",
        tags_en="synthwave, retrowave 80s, analog arpeggio bass, gated reverb snare, neon",
        arrangement_prompt="retro 1980s synthwave arrangement, pulsing analog sawtooth bassline, dreamy Juno synth pads, punchy gated reverb snare",
        dsp_filter="equalizer=f=90:width_type=o:width=1.3:g=3,aecho=0.8:0.9:70:0.30,chorus=0.5:0.9:50:0.4:0.25:2",
    ),
    "orchestral": GenrePreset(
        id="orchestral",
        name_vi="Giao hưởng Sử thi (Cinematic Epic)",
        tags_en="epic orchestral, cinematic brass, sweeping strings, taiko war drums, dramatic",
        arrangement_prompt="epic cinematic orchestral arrangement, sweeping string section, heroic French horns and brass, deep cinematic taiko and timpani percussion",
        dsp_filter="equalizer=f=70:width_type=o:width=1.4:g=3.5,aecho=0.8:0.92:85:0.35",
    ),
    "jazz": GenrePreset(
        id="jazz",
        name_vi="Jazz / Bossa Nova Quán Cà phê",
        tags_en="smooth jazz, bossa nova, upright bass, brushed drums, warm saxophone, piano",
        arrangement_prompt="classy lounge jazz / bossa nova arrangement, walking upright acoustic bass, soft brushed snare drums, warm jazz guitar and piano voicings",
        dsp_filter="equalizer=f=250:width_type=o:width=1.4:g=2,lowpass=f=11000,aecho=0.8:0.86:35:0.16",
    ),
    "nightcore": GenrePreset(
        id="nightcore",
        name_vi="Nightcore (Nhanh + Cao độ Anime)",
        tags_en="nightcore, fast tempo, pitched up, energetic eurodance synth",
        arrangement_prompt="high-speed anime nightcore eurodance arrangement, bright uplifting synth leads, fast energetic beat",
        dsp_filter="aresample=44100,asetrate=44100*1.16,aresample=48000,equalizer=f=6000:width_type=o:width=1.5:g=2",
    ),
    "slowed_reverb": GenrePreset(
        id="slowed_reverb",
        name_vi="Slowed + Reverb (Chậm & Vang sâu)",
        tags_en="slowed and reverb, dreamy atmospheric, deep ambient tail, moody",
        arrangement_prompt="dreamy slowed and atmospheric arrangement, spacious deep hall reverb, warm mellow low end",
        dsp_filter="aresample=44100,asetrate=44100*0.84,aresample=48000,aecho=0.8:0.92:95:0.42",
    ),
}


def detect_local_music_env(config: AppConfig) -> dict[str, Any]:
    """Detect FFmpeg, NVIDIA GPU/VRAM, and Python audio AI packages on this machine."""
    ffmpeg_path = FFmpegService(config).get_path()
    gpu_name = ""
    vram_mb = 0
    try:
        res = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
            creationflags=_CREATE_NO_WINDOW,
        )
        if res.returncode == 0 and res.stdout.strip():
            first_line = res.stdout.strip().splitlines()[0]
            parts = [p.strip() for p in first_line.split(",")]
            gpu_name = parts[0] if parts else ""
            if len(parts) > 1:
                m = re.search(r"(\d+)", parts[1])
                if m:
                    vram_mb = int(m.group(1))
    except Exception:
        pass

    return {
        "ffmpeg_available": bool(ffmpeg_path),
        "ffmpeg_path": ffmpeg_path or "",
        "gpu_name": gpu_name,
        "vram_mb": vram_mb,
        "has_demucs": importlib.util.find_spec("demucs") is not None,
        "has_torch": importlib.util.find_spec("torch") is not None,
        "has_transformers": importlib.util.find_spec("transformers") is not None,
    }


def _detect_audio_mime(path: Path) -> str:
    mime, _ = mimetypes.guess_type(str(path))
    if mime and mime.startswith("audio/"):
        return mime
    ext = path.suffix.lower()
    mapping = {
        ".mp3": "audio/mpeg",
        ".wav": "audio/wav",
        ".m4a": "audio/mp4",
        ".flac": "audio/flac",
        ".ogg": "audio/ogg",
        ".aac": "audio/aac",
    }
    return mapping.get(ext, "audio/mpeg")


def build_lyria_prompt(
    genre_id: str,
    custom_style: str = "",
    lyrics: str = "",
    analysis: Optional[dict[str, Any]] = None,
    instrumental_only: bool = False,
) -> str:
    """Build a structured musical arrangement prompt for Google Lyria."""
    preset = MUSIC_GENRE_PRESETS.get(genre_id) or MUSIC_GENRE_PRESETS["lofi"]
    info = analysis or {}
    parts: list[str] = []

    if instrumental_only:
        parts.append(
            f"Create a full, clean INSTRUMENTAL ONLY (no vocals, no singing, backing track only) "
            f"music arrangement in the style of {preset.name_vi}: {preset.arrangement_prompt}."
        )
    else:
        parts.append(
            f"Create a studio-quality song remix / re-arrangement in the style of {preset.name_vi}: "
            f"{preset.arrangement_prompt}."
        )

    if custom_style.strip():
        parts.append(f"Additional style direction: {custom_style.strip()}.")

    bpm = info.get("bpm")
    key = str(info.get("musical_key") or "").strip()
    mood = str(info.get("mood") or "").strip()
    lang = str(info.get("language") or "Vietnamese").strip()
    vocal_gender = str(info.get("vocal_gender") or "").strip()

    musical_cues: list[str] = []
    if bpm:
        musical_cues.append(f"tempo around {bpm} BPM")
    if key:
        musical_cues.append(f"musical key {key}")
    if mood:
        musical_cues.append(f"mood: {mood}")
    if musical_cues:
        parts.append("Match these musical parameters: " + ", ".join(musical_cues) + ".")

    if not instrumental_only:
        if vocal_gender:
            parts.append(f"Vocal style: expressive {vocal_gender} vocal in {lang}.")
        if lyrics.strip():
            parts.append(f"Sing these exact lyrics clearly:\n{lyrics.strip()}")

    return "\n".join(parts)


class MusicRemixService:
    """Provides Cloud API and Local GPU/FFmpeg song genre transformation."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config

    def _create_gemini_client(self, timeout_ms: int = 90000) -> genai.Client:
        api_key = get_effective_api_key(self.config)
        if not api_key:
            raise ValueError(
                "Chưa có Gemini API Key. Vui lòng nhập API Key trong tab ⚙ Cài đặt."
            )
        return genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(
                api_version="v1beta",
                timeout=timeout_ms,
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )

    def analyze_source_audio(self, audio_path: str) -> dict[str, Any]:
        """Use Gemini multimodal audio understanding to extract genre, BPM, key, mood, and lyrics."""
        src = Path(audio_path)
        if not src.is_file():
            raise FileNotFoundError(f"Không tìm thấy file nhạc: {audio_path}")

        client = self._create_gemini_client(timeout_ms=90000)
        mime = _detect_audio_mime(src)
        file_size = src.stat().st_size

        uploaded_ref: Any = None
        if file_size <= 18 * 1024 * 1024:
            audio_part: Any = types.Part.from_bytes(data=src.read_bytes(), mime_type=mime)
        else:
            uploaded_ref = client.files.upload(file=str(src))
            audio_part = uploaded_ref

        prompt = (
            "Listen carefully to this audio track and analyze it as a professional music producer.\n"
            "Return ONLY valid JSON matching:\n"
            "{\n"
            '  "title_guess": "short title or mood name",\n'
            '  "original_genre": "comma-separated English tags e.g. v-pop, acoustic ballad",\n'
            '  "bpm": 96,\n'
            '  "musical_key": "C major or A minor",\n'
            '  "mood": "emotional mood description",\n'
            '  "language": "Vietnamese or English",\n'
            '  "vocal_gender": "male | female | duet | instrumental",\n'
            '  "lyrics": "transcribed lyrics with [Verse] / [Chorus] markers if sung, else empty string",\n'
            '  "arrangement_summary": "1-2 sentence Vietnamese summary of instruments and vibe"\n'
            "}"
        )

        configured = (self.config.prompt_helper_model or "gemini-3.5-flash").strip()
        candidates: list[str] = []
        for m in [configured, *FALLBACK_SCRIPT_MODELS]:
            if m and m not in candidates:
                candidates.append(m)

        last_exc: Optional[Exception] = None
        try:
            for model_name in candidates:
                try:
                    resp = client.models.generate_content(
                        model=model_name,
                        contents=[audio_part, prompt],
                        config=types.GenerateContentConfig(
                            temperature=0.2,
                            response_mime_type="application/json",
                        ),
                    )
                    raw = (getattr(resp, "text", None) or "").strip()
                    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", raw, re.IGNORECASE)
                    if fence:
                        raw = fence.group(1).strip()
                    data = json.loads(raw)
                    if isinstance(data, dict):
                        return data
                except Exception as exc:
                    last_exc = exc
                    err_str = str(exc)
                    if "429" in err_str or "RESOURCE_EXHAUSTED" in err_str:
                        raise RuntimeError(
                            f"API Key đã hết hạn mức (429 RESOURCE_EXHAUSTED) cho '{model_name}'."
                        ) from exc
                    logger.warning("analyze_source_audio failed on %s: %s", model_name, err_str[:180])
        finally:
            if uploaded_ref is not None and getattr(uploaded_ref, "name", None):
                try:
                    client.files.delete(name=uploaded_ref.name)
                except Exception:
                    pass

        raise RuntimeError(f"Không thể phân tích bài hát bằng Gemini: {last_exc}")

    # =========================================================================
    # MODE 1: CLOUD API REMIX ENGINES (Google Lyria, fal.ai ACE-Step, Suno)
    # =========================================================================

    def remix_via_google_lyria(
        self,
        audio_path: str,
        genre_id: str,
        output_path: Path,
        model_name: str = "",
        custom_style: str = "",
        lyrics: str = "",
        analysis: Optional[dict[str, Any]] = None,
        keep_original_vocal: bool = False,
        vocal_vol: float = 1.0,
        beat_vol: float = 0.75,
        on_progress: Optional[Callable[[str, int], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> tuple[bool, str, str]:
        """Generate a remixed song or matching instrumental beat using Google Lyria via Gemini API."""
        def report(msg: str, pct: int) -> None:
            if on_progress:
                on_progress(msg, pct)

        if cancel_event and cancel_event.is_set():
            return False, "Đã hủy.", ""

        stems_dir: Optional[Path] = None
        vocals_wav: Optional[Path] = None
        beat_path: Optional[Path] = None
        try:
            if keep_original_vocal:
                if not audio_path or not Path(audio_path).is_file():
                    return False, "Cần chọn file nhạc gốc để tách giọng hát (Keep Vocal).", ""
                report("Đang tách giọng hát gốc bằng Demucs...", 15)
                stems_dir = output_path.parent / f"_stems_{uuid.uuid4().hex[:8]}"
                vocals_wav, _inst = self.separate_stems_demucs(audio_path, stems_dir, cancel_event)

            if cancel_event and cancel_event.is_set():
                return False, "Đã hủy.", ""

            client = self._create_gemini_client(timeout_ms=120000)
            chosen_model = (model_name or self.config.music_model or "lyria-3-clip-preview").strip()
            prompt = build_lyria_prompt(
                genre_id=genre_id,
                custom_style=custom_style,
                lyrics=lyrics,
                analysis=analysis,
                instrumental_only=keep_original_vocal,
            )

            candidates = [chosen_model] + [m for m in DEFAULT_LYRIA_MODELS if m != chosen_model]
            interaction = None
            active_model = chosen_model
            last_err: Optional[Exception] = None
            for cand_model in candidates:
                report(f"Đang gọi Google Lyria ({cand_model})...", 45)
                try:
                    interaction = client.interactions.create(
                        api_version="v1beta",
                        model=cand_model,
                        input=prompt,
                    )
                    active_model = cand_model
                    break
                except Exception as exc:
                    last_err = exc
                    err_str = str(exc)
                    if "429" in err_str or "RESOURCE_EXHAUSTED" in err_str:
                        return (
                            False,
                            f"API Key đã hết hạn mức (429 RESOURCE_EXHAUSTED) cho '{cand_model}'.",
                            "",
                        )
                    if "API_KEY" in err_str.upper() or "PERMISSION_DENIED" in err_str.upper() or "403" in err_str:
                        return False, f"Lỗi xác thực Google Lyria ({cand_model}): {exc}", ""
                    logger.warning("Google Lyria call failed on %s: %s", cand_model, err_str[:180])

            if interaction is None:
                return False, f"Lỗi gọi Google Lyria ({chosen_model}): {last_err}", ""

            iid = getattr(interaction, "id", "") or ""
            for _ in range(120):
                if getattr(interaction, "status", None) not in ("in_progress", "queued", "requires_continuation"):
                    break
                if cancel_event and cancel_event.is_set():
                    if iid:
                        try:
                            client.interactions.cancel(iid, api_version="v1beta")
                        except Exception:
                            pass
                    return False, "Đã hủy.", ""
                if cancel_event:
                    cancel_event.wait(3.0)
                else:
                    time.sleep(3)
                interaction = client.interactions.get(iid, api_version="v1beta")
            else:
                if iid:
                    try:
                        client.interactions.cancel(iid, api_version="v1beta")
                    except Exception:
                        pass
                return False, f"Google Lyria ({active_model}) vượt thời gian chờ (6 phút).", ""

            status = getattr(interaction, "status", None)
            if status in ("failed", "cancelled", "budget_exceeded", "incomplete"):
                errs = getattr(interaction, "errors", None)
                return False, f"Google Lyria báo lỗi ({status}): {errs}", ""

            audio_bytes, ext = self._extract_interaction_audio(client, interaction)
            if not audio_bytes:
                return (
                    False,
                    f"Google Lyria ({active_model}) hoàn tất nhưng không trả về dữ liệu âm thanh.",
                    "",
                )

            output_path.parent.mkdir(parents=True, exist_ok=True)
            if keep_original_vocal and vocals_wav is not None:
                beat_path = output_path.with_name(f"_lyria_beat_{uuid.uuid4().hex[:8]}{ext}")
                beat_path.write_bytes(audio_bytes)
                report("Đang trộn giọng gốc với beat Lyria mới bằng FFmpeg...", 82)
                ok, msg = self.mix_vocal_and_beat(
                    vocal_path=str(vocals_wav),
                    beat_path=str(beat_path),
                    output_path=str(output_path),
                    vocal_vol=vocal_vol,
                    beat_vol=beat_vol,
                )
                if not ok:
                    return False, msg, ""
                report("Hoàn tất remix Hybrid (Vocal gốc + Beat Lyria)!", 100)
                return True, f"Đã tạo bản remix Hybrid -> {msg}", msg

            final_out = output_path.with_suffix(ext)
            final_out.write_bytes(audio_bytes)
            report("Hoàn tất tạo nhạc qua Google Lyria!", 100)
            return True, f"Đã tạo nhạc ({active_model}) -> {final_out}", str(final_out)
        finally:
            if beat_path is not None:
                try:
                    beat_path.unlink(missing_ok=True)
                except OSError:
                    pass
            if stems_dir is not None:
                shutil.rmtree(stems_dir, ignore_errors=True)

    @staticmethod
    def _extract_interaction_audio(client: genai.Client, interaction: Any) -> tuple[Optional[bytes], str]:
        out_audio = getattr(interaction, "output_audio", None)
        if out_audio is not None:
            data = getattr(out_audio, "data", None)
            uri = getattr(out_audio, "uri", None)
            mime = str(getattr(out_audio, "mime_type", "") or "").lower()
            ext = ".wav" if "wav" in mime else ".mp3"
            if data:
                raw = base64.b64decode(data) if isinstance(data, str) else bytes(data)
                return raw, ext
            if uri:
                downloaded = client.files.download(file=uri)
                if downloaded:
                    return bytes(downloaded), ext

        for item in getattr(interaction, "outputs", None) or []:
            itype = str(getattr(item, "type", "") or "").lower()
            if itype == "audio" or getattr(item, "data", None):
                data = getattr(item, "data", None)
                mime = str(getattr(item, "mime_type", "") or "").lower()
                if "audio" in mime or itype == "audio":
                    ext = ".wav" if "wav" in mime else ".mp3"
                    if data:
                        raw = base64.b64decode(data) if isinstance(data, str) else bytes(data)
                        return raw, ext
        return None, ".mp3"

    def remix_via_fal_acestep(
        self,
        audio_path: str,
        audio_url: str,
        genre_id: str,
        output_path: Path,
        original_tags: str = "",
        custom_tags: str = "",
        guidance_scale: float = 15.0,
        number_of_steps: int = 60,
        on_progress: Optional[Callable[[str, int], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> tuple[bool, str, str]:
        """Remix a song directly keeping melody/vocal via fal-ai/ace-step/audio-to-audio."""
        fal_key = (self.config.fal_api_key or "").strip()
        if not fal_key:
            return (
                False,
                "Chưa nhập fal.ai API Key trong tab ⚙ Cài đặt.",
                "",
            )

        preset = MUSIC_GENRE_PRESETS.get(genre_id) or MUSIC_GENRE_PRESETS["lofi"]
        target_tags = ", ".join(p for p in (preset.tags_en, custom_tags.strip()) if p)
        headers = {"Authorization": f"Key {fal_key}"}

        def report(msg: str, pct: int) -> None:
            if on_progress:
                on_progress(msg, pct)

        with requests.Session() as http:
            src_url = (audio_url or "").strip()
            if not src_url:
                src_file = Path(audio_path)
                if not src_file.is_file():
                    return False, "Vui lòng chọn file nhạc gốc hoặc dán Audio URL.", ""
                report("Đang upload bài hát lên fal.ai storage...", 18)
                mime = _detect_audio_mime(src_file)
                init_resp = http.post(
                    "https://rest.alpha.fal.ai/storage/upload/initiate",
                    headers=headers,
                    json={"file_name": src_file.name, "content_type": mime},
                    timeout=60.0,
                )
                if init_resp.status_code >= 400:
                    return False, f"Lỗi upload fal.ai ({init_resp.status_code}): {init_resp.text[:300]}", ""
                init_data = init_resp.json()
                upload_url = init_data.get("upload_url")
                src_url = init_data.get("file_url", "")
                if not upload_url or not src_url:
                    return False, "fal.ai không trả về upload_url hợp lệ.", ""
                put_resp = http.put(
                    upload_url,
                    data=src_file.read_bytes(),
                    headers={"Content-Type": mime},
                    timeout=120.0,
                )
                if put_resp.status_code >= 400:
                    return False, f"Lỗi đẩy file lên fal.ai ({put_resp.status_code}).", ""

            if cancel_event and cancel_event.is_set():
                return False, "Đã hủy.", ""

            report("Đang gửi tác vụ ACE-Step Audio-to-Audio tới fal.ai...", 38)
            sub_resp = http.post(
                "https://queue.fal.run/fal-ai/ace-step/audio-to-audio",
                headers=headers,
                json={
                    "audio_url": src_url,
                    "tags": target_tags,
                    "original_tags": original_tags.strip(),
                    "guidance_scale": float(guidance_scale),
                    "number_of_steps": int(number_of_steps),
                },
                timeout=60.0,
            )
            if sub_resp.status_code >= 400:
                return False, f"fal.ai từ chối yêu cầu ({sub_resp.status_code}): {sub_resp.text[:300]}", ""

            queue_info = sub_resp.json()
            status_url = queue_info.get("status_url")
            response_url = queue_info.get("response_url")
            if not status_url or not response_url:
                return False, "fal.ai không trả về status_url / response_url.", ""

            pct = 45
            completed = False
            for _ in range(120):
                if cancel_event and cancel_event.is_set():
                    return False, "Đã hủy.", ""
                st_resp = http.get(status_url, headers=headers, timeout=60.0)
                if st_resp.status_code >= 400:
                    return False, f"fal.ai ACE-Step HTTP {st_resp.status_code}: {st_resp.text[:300]}", ""
                st_data = st_resp.json()
                status = str(st_data.get("status") or "").upper()
                if status == "COMPLETED":
                    completed = True
                    break
                if status in ("FAILED", "ERROR", "CANCELLED"):
                    return False, f"fal.ai ACE-Step thất bại: {st_data}", ""
                pct = min(85, pct + 4)
                report(f"fal.ai ACE-Step đang phối lại ({status or 'IN_PROGRESS'})...", pct)
                if cancel_event:
                    cancel_event.wait(3.0)
                else:
                    time.sleep(3)

            if not completed:
                return False, "fal.ai ACE-Step vượt quá thời gian chờ (6 phút).", ""

            res_resp = http.get(response_url, headers=headers, timeout=60.0)
            if res_resp.status_code >= 400:
                return False, f"fal.ai lấy kết quả lỗi HTTP {res_resp.status_code}: {res_resp.text[:300]}", ""
            res_data = res_resp.json()
            out_url = (res_data.get("audio_file") or {}).get("url") or res_data.get("audio_url")
            if not out_url:
                return False, f"fal.ai hoàn tất nhưng không có audio_file.url: {res_data}", ""

            report("Đang tải bản remix về máy...", 92)
            dl_resp = http.get(out_url, timeout=120.0)
            if dl_resp.status_code >= 400:
                return False, f"Không tải được file kết quả từ fal.ai ({dl_resp.status_code}).", ""

            ext = Path(out_url.split("?")[0]).suffix or ".wav"
            final_out = output_path.with_suffix(ext)
            final_out.parent.mkdir(parents=True, exist_ok=True)
            final_out.write_bytes(dl_resp.content)
            report("Hoàn tất remix qua fal.ai ACE-Step!", 100)
            return True, f"Đã remix qua fal.ai ACE-Step -> {final_out}", str(final_out)

    def remix_via_suno_custom(
        self,
        audio_url: str,
        genre_id: str,
        output_path: Path,
        custom_style: str = "",
        lyrics: str = "",
        on_progress: Optional[Callable[[str, int], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> tuple[bool, str, str]:
        """Call a user-provided Suno-compatible Cover/Remix API endpoint (separate from Google Ultra)."""
        base = (self.config.suno_api_base or "").strip().rstrip("/")
        key = (self.config.suno_api_key or "").strip()
        if not base or not key:
            return (
                False,
                "Chưa cấu hình Suno API Base URL hoặc Suno API Key trong tab ⚙ Cài đặt "
                "(lưu ý: Suno là dịch vụ riêng, không nằm trong gói Google AI Ultra).",
                "",
            )
        if not (audio_url or "").strip():
            return (
                False,
                "Suno Cover API yêu cầu dán Audio URL công khai của bài hát gốc.",
                "",
            )

        preset = MUSIC_GENRE_PRESETS.get(genre_id) or MUSIC_GENRE_PRESETS["lofi"]
        style_tags = ", ".join(p for p in (preset.tags_en, custom_style.strip()) if p)
        if on_progress:
            on_progress("Đang gửi yêu cầu Suno Cover API...", 35)

        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
        payload = {
            "uploadUrl": audio_url.strip(),
            "customMode": True,
            "instrumental": not bool(lyrics.strip()),
            "style": style_tags,
            "prompt": lyrics.strip() or preset.arrangement_prompt,
            "title": f"Remix {preset.id}",
        }
        try:
            with requests.Session() as http:
                resp = http.post(f"{base}/api/v1/generate/upload-cover", headers=headers, json=payload, timeout=90.0)
                if resp.status_code >= 400:
                    return False, f"Suno API lỗi ({resp.status_code}): {resp.text[:300]}", ""
                data = resp.json()
                audio_out_url = data.get("audio_url") or (data.get("data") or {}).get("audio_url")
                task_id = data.get("taskId") or (data.get("data") or {}).get("taskId")

                if not audio_out_url and task_id:
                    for _ in range(40):
                        if cancel_event and cancel_event.is_set():
                            return False, "Đã hủy.", ""
                        if cancel_event:
                            cancel_event.wait(4.0)
                        else:
                            time.sleep(4)
                        if on_progress:
                            on_progress("Đang chờ Suno API xử lý...", 65)
                        poll = http.get(
                            f"{base}/api/v1/generate/record-info?taskId={task_id}",
                            headers=headers,
                            timeout=60.0,
                        )
                        if poll.status_code >= 400:
                            return False, f"Suno API polling lỗi HTTP {poll.status_code}: {poll.text[:300]}", ""
                        pdata = poll.json()
                        items = (pdata.get("data") or {}).get("response", {}).get("sunoData") or []
                        if items and items[0].get("audioUrl"):
                            audio_out_url = items[0]["audioUrl"]
                            break

                if not audio_out_url:
                    return False, f"Suno API chưa trả về audio_url: {data}", ""

                dl = http.get(audio_out_url, timeout=120.0)
                if dl.status_code >= 400 or not dl.content:
                    return False, f"Không tải được audio từ Suno API (HTTP {dl.status_code}).", ""
                final_out = output_path.with_suffix(".mp3")
                final_out.parent.mkdir(parents=True, exist_ok=True)
                final_out.write_bytes(dl.content)
                if on_progress:
                    on_progress("Hoàn tất remix qua Suno API!", 100)
                return True, f"Đã remix qua Suno API -> {final_out}", str(final_out)
        except Exception as exc:
            return False, f"Lỗi kết nối Suno API: {exc}", ""

    # =========================================================================
    # MODE 2: LOCAL GPU / OFFLINE REMIX (FFmpeg DSP, Demucs, MusicGen/ACE-Step)
    # =========================================================================

    def remix_via_local_ffmpeg_dsp(
        self,
        audio_path: str,
        genre_id: str,
        output_path: Path,
        on_progress: Optional[Callable[[str, int], None]] = None,
    ) -> tuple[bool, str, str]:
        """Instant offline genre-feel transformation via FFmpeg DSP filter chain (0GB VRAM)."""
        ffmpeg = FFmpegService(self.config).get_path()
        if not ffmpeg:
            return (
                False,
                "Không tìm thấy FFmpeg. Vui lòng cài FFmpeg hoặc copy ffmpeg.exe vào bin\\ffmpeg.exe.",
                "",
            )
        src = Path(audio_path)
        if not src.is_file():
            return False, f"Không tìm thấy file nhạc gốc: {audio_path}", ""

        preset = MUSIC_GENRE_PRESETS.get(genre_id) or MUSIC_GENRE_PRESETS["lofi"]
        if on_progress:
            on_progress(f"Đang áp dụng hiệu ứng {preset.name_vi} bằng FFmpeg...", 40)

        final_out = output_path.with_suffix(".mp3")
        final_out.parent.mkdir(parents=True, exist_ok=True)
        filter_chain = f"{preset.dsp_filter},loudnorm=I=-14:TP=-1.5:LRA=11"

        res = subprocess.run(
            [
                ffmpeg,
                "-y",
                "-i",
                str(src),
                "-af",
                filter_chain,
                "-c:a",
                "libmp3lame",
                "-b:a",
                "256k",
                str(final_out),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_CREATE_NO_WINDOW,
        )
        if res.returncode != 0 or not final_out.is_file() or final_out.stat().st_size == 0:
            err = (res.stderr or "Không rõ lỗi").strip()[-500:]
            return False, f"FFmpeg DSP remix thất bại:\n{err}", ""

        if on_progress:
            on_progress("Hoàn tất remix FFmpeg DSP!", 100)
        return True, f"Đã tạo bản remix ({preset.name_vi}) -> {final_out}", str(final_out)

    def separate_stems_demucs(
        self,
        audio_path: str,
        output_dir: Path,
        cancel_event: Optional[threading.Event] = None,
    ) -> tuple[Path, Path]:
        """Separate a song into (vocals.wav, no_vocals.wav) locally using Demucs."""
        if importlib.util.find_spec("demucs") is None:
            raise RuntimeError(
                "Chưa cài đặt Demucs để tách giọng hát cục bộ.\n"
                "Hãy chạy trong virtualenv: python -m pip install demucs torch torchaudio"
            )

        src = Path(audio_path)
        if not src.is_file():
            raise FileNotFoundError(f"Không tìm thấy file nhạc gốc: {audio_path}")

        output_dir.mkdir(parents=True, exist_ok=True)
        work_dir = output_dir / f"_demucs_tmp_{uuid.uuid4().hex[:8]}"
        work_dir.mkdir(parents=True, exist_ok=True)

        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "demucs",
                "--two-stems=vocals",
                "-n",
                "htdemucs",
                "-o",
                str(work_dir),
                str(src),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_CREATE_NO_WINDOW,
        )
        out_chunks: list[str] = []

        def _drain_stdout() -> None:
            if not proc.stdout:
                return
            try:
                for line in proc.stdout:
                    out_chunks.append(line)
                    if len(out_chunks) > 200:
                        del out_chunks[: len(out_chunks) - 200]
            except Exception:
                pass

        reader = threading.Thread(target=_drain_stdout, daemon=True)
        reader.start()

        try:
            try:
                while proc.poll() is None:
                    if cancel_event and cancel_event.is_set():
                        if os.name == "nt":
                            subprocess.run(
                                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                                capture_output=True,
                                creationflags=_CREATE_NO_WINDOW,
                            )
                        else:
                            proc.terminate()
                        raise RuntimeError("Đã hủy tách giọng Demucs.")
                    if cancel_event:
                        cancel_event.wait(0.3)
                    else:
                        time.sleep(0.3)
            finally:
                reader.join(timeout=2.0)

            if proc.returncode != 0:
                out_txt = "".join(out_chunks)[-500:]
                raise RuntimeError(f"Demucs tách giọng thất bại:\n{out_txt}")

            vocals_src = next(work_dir.rglob("vocals.wav"), None)
            no_vocals_src = next(work_dir.rglob("no_vocals.wav"), None)
            if not vocals_src or not no_vocals_src:
                raise RuntimeError("Demucs chạy xong nhưng không tìm thấy vocals.wav / no_vocals.wav.")

            vocals_dst = output_dir / f"{src.stem}_vocals.wav"
            inst_dst = output_dir / f"{src.stem}_instrumental.wav"
            shutil.copy2(vocals_src, vocals_dst)
            shutil.copy2(no_vocals_src, inst_dst)
            return vocals_dst, inst_dst
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

    def mix_vocal_and_beat(
        self,
        vocal_path: str,
        beat_path: str,
        output_path: str,
        vocal_vol: float = 1.0,
        beat_vol: float = 0.75,
    ) -> tuple[bool, str]:
        """Mix separated original vocals with a newly generated beat via FFmpeg."""
        ffmpeg = FFmpegService(self.config).get_path()
        if not ffmpeg:
            return False, "Không tìm thấy FFmpeg để trộn Vocal & Beat."

        vocal_dur = max(2.0, probe_media_duration(vocal_path, self.config))
        out = Path(output_path).with_suffix(".mp3")
        out.parent.mkdir(parents=True, exist_ok=True)
        fade_st = max(0.0, vocal_dur - 1.5)

        fc = (
            f"[0:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"volume={max(0.0, vocal_vol):.2f},aecho=0.8:0.88:35:0.16[v];"
            f"[1:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"atrim=0:{vocal_dur:.3f},volume={max(0.0, beat_vol):.2f},"
            f"afade=t=out:st={fade_st:.3f}:d=1.5[b];"
            f"[v][b]amix=inputs=2:duration=first:normalize=0,loudnorm=I=-14:TP=-1.5:LRA=11[aout]"
        )

        res = subprocess.run(
            [
                ffmpeg,
                "-y",
                "-i",
                vocal_path,
                "-stream_loop",
                "-1",
                "-i",
                beat_path,
                "-filter_complex",
                fc,
                "-map",
                "[aout]",
                "-t",
                f"{vocal_dur:.3f}",
                "-c:a",
                "libmp3lame",
                "-b:a",
                "256k",
                str(out),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_CREATE_NO_WINDOW,
        )
        if res.returncode != 0 or not out.is_file() or out.stat().st_size == 0:
            err = (res.stderr or "Lỗi trộn âm thanh").strip()[-500:]
            return False, f"FFmpeg trộn Vocal & Beat thất bại:\n{err}"
        return True, str(out)

    def remix_via_local_ai(
        self,
        audio_path: str,
        genre_id: str,
        output_path: Path,
        custom_style: str = "",
        vocal_vol: float = 1.0,
        beat_vol: float = 0.75,
        on_progress: Optional[Callable[[str, int], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> tuple[bool, str, str]:
        """Run local AI remix: custom CLI ACE-Step or Demucs + MusicGen-Small (4GB VRAM) + FFmpeg."""
        def report(msg: str, pct: int) -> None:
            if on_progress:
                on_progress(msg, pct)

        src = Path(audio_path)
        if not src.is_file():
            return False, f"Không tìm thấy file nhạc gốc: {audio_path}", ""

        preset = MUSIC_GENRE_PRESETS.get(genre_id) or MUSIC_GENRE_PRESETS["lofi"]
        tags = ", ".join(p for p in (preset.tags_en, custom_style.strip()) if p)

        # Option A: User configured a local ACE-Step CLI command template
        cli_tpl = (self.config.local_acestep_cmd or "").strip()
        if cli_tpl:
            final_out = output_path.with_suffix(".wav")
            final_out.parent.mkdir(parents=True, exist_ok=True)
            raw_tokens = shlex.split(cli_tpl, posix=(os.name != "nt"))
            cmd_tokens: list[str] = []
            for tok in raw_tokens:
                if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in ('"', "'"):
                    tok = tok[1:-1]
                tok = (
                    tok.replace("{input}", str(src))
                    .replace("{output}", str(final_out))
                    .replace("{tags}", tags)
                )
                cmd_tokens.append(tok)
            report("Đang chạy Local ACE-Step CLI...", 40)
            res = subprocess.run(
                cmd_tokens,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=_CREATE_NO_WINDOW,
            )
            if res.returncode != 0 or not final_out.is_file():
                return False, f"Local ACE-Step CLI lỗi:\n{(res.stderr or res.stdout)[-500:]}", ""
            report("Hoàn tất Local ACE-Step CLI!", 100)
            return True, f"Đã remix qua Local ACE-Step -> {final_out}", str(final_out)

        # Option B: Demucs stem separation + local transformers facebook/musicgen-small + FFmpeg mix
        if importlib.util.find_spec("torch") is None or importlib.util.find_spec("transformers") is None:
            return (
                False,
                "Chưa cài PyTorch / Transformers để chạy MusicGen cục bộ.\n"
                "Cài bằng lệnh: python -m pip install torch torchaudio transformers demucs\n"
                "(Hoặc chọn chế độ 'FFmpeg DSP Remix' / 'Cloud API' để chạy ngay không cần cài thêm).",
                "",
            )

        stems_dir = output_path.parent / f"_stems_{uuid.uuid4().hex[:8]}"
        try:
            report("Bước 1/3: Đang tách giọng hát gốc bằng Demucs...", 15)
            vocals_wav, _inst = self.separate_stems_demucs(audio_path, stems_dir, cancel_event)

            if cancel_event and cancel_event.is_set():
                return False, "Đã hủy.", ""

            report("Bước 2/3: Đang sinh beat mới bằng MusicGen-Small (Local GPU)...", 50)
            import torch
            from transformers import AutoProcessor, MusicgenForConditionalGeneration

            device = "cuda" if torch.cuda.is_available() else "cpu"
            dtype = torch.float16 if device == "cuda" else torch.float32
            processor = None
            model = None
            try:
                processor = AutoProcessor.from_pretrained("facebook/musicgen-small")
                model = MusicgenForConditionalGeneration.from_pretrained(
                    "facebook/musicgen-small", torch_dtype=dtype
                ).to(device)

                prompt_text = f"instrumental only, no vocals, {preset.arrangement_prompt}"
                if custom_style.strip():
                    prompt_text += f", {custom_style.strip()}"

                inputs = processor(text=[prompt_text], padding=True, return_tensors="pt").to(device)
                with torch.no_grad():
                    audio_values = model.generate(**inputs, max_new_tokens=768)  # ~15s seamless loop

                beat_np = audio_values[0, 0].detach().cpu().float().numpy()
                beat_pcm = (beat_np.clip(-1.0, 1.0) * 32767.0).astype("<i2").tobytes()
                beat_wav = stems_dir / "musicgen_beat.wav"
                sr = int(getattr(model.config.audio_encoder, "sampling_rate", 32000))
                with wave.open(str(beat_wav), "wb") as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(sr)
                    wf.writeframes(beat_pcm)
            finally:
                model = None
                processor = None
                if device == "cuda":
                    torch.cuda.empty_cache()

            report("Bước 3/3: Đang trộn giọng gốc + beat mới bằng FFmpeg...", 85)
            ok, mixed = self.mix_vocal_and_beat(
                vocal_path=str(vocals_wav),
                beat_path=str(beat_wav),
                output_path=str(output_path),
                vocal_vol=vocal_vol,
                beat_vol=beat_vol,
            )
            if not ok:
                return False, mixed, ""

            report("Hoàn tất remix Local AI!", 100)
            return True, f"Đã remix Local AI (Demucs + MusicGen) -> {mixed}", mixed
        finally:
            shutil.rmtree(stems_dir, ignore_errors=True)
