"""Text-to-Speech provider supporting Edge-TTS (free Vietnamese) and Gemini TTS."""

from __future__ import annotations

import asyncio
import base64
import logging
import re
import socket
import subprocess
import threading
import time
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import requests
from google import genai
from google.genai import types

from app.config import (
    AppConfig,
    get_effective_api_key,
    get_effective_elevenlabs_api_key,
    resolve_ffprobe_path,
)
from app.models import CharacterProfile, StoryboardShot

logger = logging.getLogger(__name__)

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass
class TTSResult:
    """Output of a TTS synthesis call with duration and subtitle timing cues."""

    audio_path: str
    duration_seconds: float
    segments: list[dict[str, Any]] = field(default_factory=list)


def resolve_voice_for_shot(
    shot: StoryboardShot,
    profiles: list[CharacterProfile],
    default_voice: str = "vi-VN-NamMinhNeural",
) -> tuple[str, str]:
    """Match shot.speaker to a CharacterProfile voice_id and rate, or return defaults."""
    speaker = (shot.speaker or "").strip().lower()
    if speaker:
        for prof in profiles:
            if prof.name.strip().lower() == speaker:
                vid = (prof.voice_id or "").strip() or default_voice
                vrate = (prof.voice_rate or "").strip() or "+0%"
                return vid, vrate
    return (default_voice or "vi-VN-NamMinhNeural").strip(), "+0%"


def split_text_to_timed_segments(
    text: str,
    duration: float,
    max_chars: int = 42,
) -> list[dict[str, Any]]:
    """Split dialogue into readable subtitle chunks and distribute duration proportionally."""
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    if not cleaned:
        return []

    total_dur = max(0.5, float(duration or 0.0))
    raw_clauses = [
        p.strip()
        for p in re.split(r"(?<=[.!?;,…])\s+", cleaned)
        if p and p.strip()
    ]
    if not raw_clauses:
        raw_clauses = [cleaned]

    chunks: list[str] = []
    for clause in raw_clauses:
        if len(clause) <= max_chars:
            chunks.append(clause)
            continue
        words = clause.split(" ")
        cur = ""
        for w in words:
            candidate = f"{cur} {w}".strip() if cur else w
            if len(candidate) <= max_chars:
                cur = candidate
            else:
                if cur:
                    chunks.append(cur)
                cur = w
        if cur:
            chunks.append(cur)

    weights = [max(1, len(re.sub(r"\s+", "", c))) for c in chunks]
    total_weight = sum(weights)
    segments: list[dict[str, Any]] = []
    cursor = 0.0
    for idx, (chunk, w) in enumerate(zip(chunks, weights)):
        if idx == len(chunks) - 1:
            end = total_dur
        else:
            end = round(cursor + total_dur * (w / total_weight), 3)
        segments.append({"start": round(cursor, 3), "end": max(round(cursor + 0.2, 3), end), "text": chunk})
        cursor = end
    return segments


def probe_audio_duration(audio_path: Path, config: AppConfig) -> float:
    """Measure audio duration in seconds using stdlib wave or ffprobe."""
    if not audio_path.is_file():
        return 0.0

    if audio_path.suffix.lower() == ".wav":
        try:
            with wave.open(str(audio_path), "rb") as wf:
                frames = wf.getnframes()
                rate = wf.getframerate()
                if rate > 0:
                    return round(frames / float(rate), 3)
        except Exception:
            pass

    ffprobe = resolve_ffprobe_path(config)
    if ffprobe:
        try:
            res = subprocess.run(
                [
                    ffprobe,
                    "-v",
                    "error",
                    "-show_entries",
                    "format=duration",
                    "-of",
                    "default=noprint_wrappers=1:nokey=1",
                    str(audio_path),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
                creationflags=_CREATE_NO_WINDOW,
            )
            if res.returncode == 0 and res.stdout.strip():
                val = float(res.stdout.strip())
                if val > 0:
                    return round(val, 3)
        except Exception:
            pass

    return 0.0


def write_pcm_as_wav(pcm_bytes: bytes, output_path: Path, sample_rate: int = 24000) -> Path:
    """Write raw 16-bit mono little-endian PCM bytes into a standard WAV file."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(output_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return output_path


def _parse_sample_rate(mime_type: str, default_rate: int = 24000) -> int:
    match = re.search(r"rate=(\d+)", mime_type or "", re.IGNORECASE)
    if match:
        try:
            rate = int(match.group(1))
            if 8000 <= rate <= 96000:
                return rate
        except ValueError:
            pass
    return default_rate


def _group_word_boundaries(
    boundaries: list[tuple[float, float, str]],
    max_chars: int = 42,
) -> list[dict[str, Any]]:
    """Group Edge-TTS word/sentence boundary timings into cues with word-level Karaoke timings."""
    if not boundaries:
        return []
    cues: list[dict[str, Any]] = []
    cur_words: list[tuple[float, float, str]] = []
    cur_start = boundaries[0][0]
    cur_end = boundaries[0][1]

    def flush() -> None:
        if not cur_words:
            return
        txt = " ".join(w[2] for w in cur_words)
        cue_end = round(max(cur_end, cur_start + 0.2), 3)
        rel_words = [
            {
                "text": w_txt,
                "start": round(max(0.0, w_s - cur_start), 3),
                "end": round(max(0.05, w_e - cur_start), 3),
            }
            for w_s, w_e, w_txt in cur_words
        ]
        cues.append(
            {
                "start": round(cur_start, 3),
                "end": cue_end,
                "text": txt,
                "words": rel_words,
            }
        )

    for start_s, end_s, word in boundaries:
        token = word.strip()
        if not token:
            continue
        candidate = " ".join([w[2] for w in cur_words] + [token])
        ends_sentence = cur_words and cur_words[-1][2][-1:] in ".!?;…"
        if cur_words and (len(candidate) > max_chars or ends_sentence):
            flush()
            cur_words = [(start_s, end_s, token)]
            cur_start = start_s
            cur_end = end_s
        else:
            if not cur_words:
                cur_start = start_s
            cur_words.append((start_s, end_s, token))
            cur_end = max(cur_end, end_s)

    flush()
    return cues


class TTSProvider:
    """Synthesizes Vietnamese voiceover audio and subtitle timestamps."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config

    def synthesize(
        self,
        text: str,
        output_dir: Path,
        stem: str,
        voice_id: str = "",
        voice_rate: str = "+0%",
        emotion: str = "",
        cancel_event: Optional[threading.Event] = None,
        ref_audio_path: str = "",
        ref_audio_text: str = "",
    ) -> TTSResult:
        """Generate speech audio via Edge-TTS, Gemini TTS, ElevenLabs, or Local F5-TTS/VietTTS."""
        cleaned = (text or "").strip()
        if not cleaned:
            raise ValueError("Lời thoại trống, không thể tạo giọng đọc.")

        output_dir.mkdir(parents=True, exist_ok=True)
        chosen_voice = (voice_id or self.config.default_voice_id or "vi-VN-NamMinhNeural").strip()

        if chosen_voice.startswith("gemini-tts:"):
            if cancel_event and cancel_event.is_set():
                raise RuntimeError("Đã hủy tạo giọng đọc.")
            voice_name = chosen_voice.split(":", 1)[1].strip() or "Charon"
            return self._synthesize_gemini(cleaned, output_dir, stem, voice_name, emotion)

        if chosen_voice.startswith("elevenlabs:"):
            if cancel_event and cancel_event.is_set():
                raise RuntimeError("Đã hủy tạo giọng đọc.")
            el_voice = chosen_voice.split(":", 1)[1].strip() or "21m00Tcm4TlvDq8ikWAM"
            return self._synthesize_elevenlabs(cleaned, output_dir, stem, el_voice, emotion)

        if chosen_voice.startswith("local_tts:"):
            if cancel_event and cancel_event.is_set():
                raise RuntimeError("Đã hủy tạo giọng đọc.")
            preset = chosen_voice.split(":", 1)[1].strip() or "clone"
            return self._synthesize_local_tts(
                cleaned, output_dir, stem, preset, ref_audio_path=ref_audio_path, ref_audio_text=ref_audio_text
            )

        return self._synthesize_edge(
            cleaned, output_dir, stem, chosen_voice, voice_rate or "+0%", cancel_event=cancel_event
        )

    def _synthesize_edge(
        self,
        text: str,
        output_dir: Path,
        stem: str,
        voice_id: str,
        voice_rate: str,
        cancel_event: Optional[threading.Event] = None,
    ) -> TTSResult:
        try:
            import aiohttp
            import edge_tts
        except ImportError as exc:
            raise RuntimeError(
                "Chưa cài đặt 'edge-tts'. Chạy: pip install edge-tts hoặc chọn giọng Gemini TTS."
            ) from exc

        out_mp3 = output_dir / f"{stem}.mp3"
        rate_str = (voice_rate or "+0%").strip()
        if not re.match(r"^[+-]\d+%$", rate_str):
            rate_str = "+0%"

        async def _run() -> tuple[bytes, list[tuple[float, float, str]]]:
            # Force IPv4 & disable keep-alive reuse to prevent Windows WinError 64 / IPv6 drops
            connector = aiohttp.TCPConnector(family=socket.AF_INET, force_close=True)
            try:
                communicate = edge_tts.Communicate(
                    text=text,
                    voice=voice_id,
                    rate=rate_str,
                    connector=connector,
                    connect_timeout=15,
                    receive_timeout=60,
                    max_retries=0,
                    retry_delay=1.5,
                )
                audio_chunks = bytearray()
                word_bounds: list[tuple[float, float, str]] = []
                sent_bounds: list[tuple[float, float, str]] = []
                async for chunk in communicate.stream():
                    if cancel_event and cancel_event.is_set():
                        raise RuntimeError("Đã hủy tạo giọng đọc.")
                    ctype = chunk.get("type")
                    if ctype == "audio":
                        data = chunk.get("data")
                        if data:
                            audio_chunks.extend(data)
                    elif ctype in ("WordBoundary", "SentenceBoundary"):
                        offset_s = float(chunk.get("offset") or 0) / 10_000_000.0
                        dur_s = float(chunk.get("duration") or 0) / 10_000_000.0
                        word = str(chunk.get("text") or "").strip()
                        if word:
                            entry = (offset_s, offset_s + max(0.08, dur_s), word)
                            if ctype == "WordBoundary":
                                word_bounds.append(entry)
                            else:
                                sent_bounds.append(entry)
                return bytes(audio_chunks), word_bounds or sent_bounds
            finally:
                await connector.close()

        max_attempts = 4
        audio_bytes = b""
        boundaries: list[tuple[float, float, str]] = []
        last_exc: Optional[Exception] = None
        for attempt in range(max_attempts):
            if cancel_event and cancel_event.is_set():
                raise RuntimeError("Đã hủy tạo giọng đọc.")
            try:
                audio_bytes, boundaries = asyncio.run(_run())
                if audio_bytes:
                    break
                raise RuntimeError(
                    f"Edge-TTS không trả về dữ liệu âm thanh cho giọng '{voice_id}'."
                )
            except Exception as exc:
                last_exc = exc
                if attempt >= max_attempts - 1:
                    raise
                delay = min(6.0, 1.5 * (2 ** attempt))
                logger.warning(
                    "Edge-TTS attempt %d/%d failed (%s); retrying in %.1fs",
                    attempt + 1,
                    max_attempts,
                    exc,
                    delay,
                )
                if cancel_event:
                    if cancel_event.wait(delay):
                        raise RuntimeError("Đã hủy tạo giọng đọc.") from exc
                else:
                    time.sleep(delay)

        if not audio_bytes and last_exc is not None:
            raise last_exc

        stale_wav = output_dir / f"{stem}.wav"
        if stale_wav.is_file():
            try:
                stale_wav.unlink()
            except OSError:
                pass
        out_mp3.write_bytes(audio_bytes)
        duration = probe_audio_duration(out_mp3, self.config)
        if duration <= 0.0 and boundaries:
            duration = round(max(b[1] for b in boundaries) + 0.15, 3)
        if duration <= 0.0:
            # Conservative fallback estimate (~12 chars/sec for Vietnamese speech)
            duration = round(max(1.5, len(text) / 12.0), 2)

        cues = _group_word_boundaries(boundaries)
        if not cues:
            cues = split_text_to_timed_segments(text, duration)

        return TTSResult(
            audio_path=str(out_mp3),
            duration_seconds=duration,
            segments=cues,
        )

    def _synthesize_gemini(
        self,
        text: str,
        output_dir: Path,
        stem: str,
        voice_name: str,
        emotion: str,
    ) -> TTSResult:
        api_key = get_effective_api_key(self.config)
        if not api_key:
            raise ValueError(
                "Chưa có Gemini API Key. Vui lòng vào tab Cài đặt để nhập API Key hoặc dùng giọng Edge-TTS."
            )

        client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(
                api_version="v1beta",
                timeout=60000,
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )
        tts_model = (self.config.tts_model or "gemini-2.5-flash-preview-tts").strip()
        prompt = text
        if emotion.strip():
            prompt = f"Đọc câu thoại tiếng Việt sau với sắc thái {emotion.strip()}, tự nhiên, truyền cảm:\n{text}"

        try:
            response = client.models.generate_content(
                model=tts_model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_modalities=["AUDIO"],
                    speech_config=types.SpeechConfig(
                        voice_config=types.VoiceConfig(
                            prebuilt_voice_config=types.PrebuiltVoiceConfig(
                                voice_name=voice_name
                            )
                        )
                    ),
                ),
            )
        except Exception as exc:
            err_str = str(exc)
            if "429" in err_str or "RESOURCE_EXHAUSTED" in err_str:
                raise RuntimeError(
                    f"API Key đã hết hạn mức (429 RESOURCE_EXHAUSTED) cho Gemini TTS '{tts_model}'. "
                    "Bạn có thể chuyển sang giọng Edge-TTS (miễn phí) hoặc kiểm tra Billing."
                ) from exc
            raise RuntimeError(f"Lỗi Gemini TTS ({tts_model}): {exc}") from exc

        audio_raw: Optional[bytes] = None
        mime_type = ""
        for cand in getattr(response, "candidates", None) or []:
            content = getattr(cand, "content", None)
            for part in getattr(content, "parts", None) or []:
                inline = getattr(part, "inline_data", None)
                if inline and getattr(inline, "data", None):
                    raw = inline.data
                    audio_raw = base64.b64decode(raw) if isinstance(raw, str) else bytes(raw)
                    mime_type = str(getattr(inline, "mime_type", "") or "")
                    break
            if audio_raw:
                break

        if not audio_raw:
            raise RuntimeError(f"Gemini TTS '{tts_model}' không trả về dữ liệu âm thanh.")

        mime_lower = mime_type.lower()
        if "mpeg" in mime_lower or "mp3" in mime_lower:
            out_path = output_dir / f"{stem}.mp3"
            out_path.write_bytes(audio_raw)
        elif "wav" in mime_lower:
            out_path = output_dir / f"{stem}.wav"
            out_path.write_bytes(audio_raw)
        else:
            out_path = output_dir / f"{stem}.wav"
            sample_rate = _parse_sample_rate(mime_type, default_rate=24000)
            write_pcm_as_wav(audio_raw, out_path, sample_rate=sample_rate)

        sibling_suffix = ".wav" if out_path.suffix == ".mp3" else ".mp3"
        stale_sibling = output_dir / f"{stem}{sibling_suffix}"
        if stale_sibling.is_file():
            try:
                stale_sibling.unlink()
            except OSError:
                pass

        duration = probe_audio_duration(out_path, self.config)
        if duration <= 0.0:
            duration = round(max(1.5, len(text) / 12.0), 2)

        cues = split_text_to_timed_segments(text, duration)
        return TTSResult(
            audio_path=str(out_path),
            duration_seconds=duration,
            segments=cues,
        )

    def _synthesize_elevenlabs(
        self,
        text: str,
        output_dir: Path,
        stem: str,
        el_voice_id: str,
        emotion: str = "",
    ) -> TTSResult:
        api_key = get_effective_elevenlabs_api_key(self.config)
        if not api_key:
            raise ValueError(
                "Chưa có ElevenLabs API Key trong Cài đặt (hoặc biến ELEVENLABS_API_KEY)."
            )
        model_id = (getattr(self.config, "elevenlabs_model_id", "") or "eleven_multilingual_v2").strip()
        url = f"https://api.elevenlabs.io/v1/text-to-speech/{el_voice_id}"
        stability = 0.42 if emotion.strip() else 0.52
        resp = requests.post(
            url,
            headers={
                "xi-api-key": api_key,
                "Content-Type": "application/json",
                "Accept": "audio/mpeg",
            },
            json={
                "text": text,
                "model_id": model_id,
                "voice_settings": {
                    "stability": stability,
                    "similarity_boost": 0.78,
                    "style": 0.25,
                },
            },
            timeout=60,
        )
        if resp.status_code != 200 or not resp.content:
            raise RuntimeError(
                f"ElevenLabs TTS thất bại (HTTP {resp.status_code}): {resp.text[:250]}"
            )
        out_mp3 = output_dir / f"{stem}.mp3"
        stale_wav = output_dir / f"{stem}.wav"
        if stale_wav.is_file():
            try:
                stale_wav.unlink()
            except OSError:
                pass
        out_mp3.write_bytes(resp.content)
        duration = probe_audio_duration(out_mp3, self.config)
        if duration <= 0.0:
            duration = round(max(1.5, len(text) / 12.0), 2)
        cues = split_text_to_timed_segments(text, duration)
        return TTSResult(audio_path=str(out_mp3), duration_seconds=duration, segments=cues)

    def _synthesize_local_tts(
        self,
        text: str,
        output_dir: Path,
        stem: str,
        preset: str = "clone",
        ref_audio_path: str = "",
        ref_audio_text: str = "",
    ) -> TTSResult:
        base_url = (getattr(self.config, "local_tts_url", "") or "").strip().rstrip("/")
        if not base_url:
            raise ValueError(
                "Chưa cấu hình Local F5-TTS / VietTTS URL trong tab Cài đặt (vd: http://127.0.0.1:8000)."
            )
        endpoint = base_url if base_url.endswith("/tts") else f"{base_url}/tts"
        mode = (getattr(self.config, "local_tts_mode", "f5_fastapi") or "f5_fastapi").strip().lower()
        ref_file = Path(ref_audio_path) if ref_audio_path and Path(ref_audio_path).is_file() else None

        try:
            if mode == "f5_fastapi" and ref_file is not None:
                with ref_file.open("rb") as rf:
                    resp = requests.post(
                        endpoint,
                        data={
                            "text": text,
                            "preset": preset,
                            "ref_text": (ref_audio_text or "").strip(),
                        },
                        files={"ref_audio": (ref_file.name, rf, "audio/wav")},
                        timeout=90,
                    )
            else:
                resp = requests.post(
                    endpoint,
                    json={
                        "text": text,
                        "preset": preset,
                        "ref_audio_path": str(ref_file) if ref_file else "",
                        "ref_text": (ref_audio_text or "").strip(),
                    },
                    timeout=90,
                )
        except requests.RequestException as exc:
            raise RuntimeError(
                f"Không kết nối được tới Local TTS server ({endpoint}). "
                f"Hãy kiểm tra F5-TTS / VietTTS đã khởi chạy chưa.\nChi tiết: {exc}"
            ) from exc

        if resp.status_code != 200 or not resp.content:
            raise RuntimeError(
                f"Local TTS server trả về HTTP {resp.status_code}: {resp.text[:250]}"
            )
        ctype = (resp.headers.get("Content-Type") or "").lower()
        is_mp3 = "mpeg" in ctype or "mp3" in ctype
        out_path = output_dir / f"{stem}{'.mp3' if is_mp3 else '.wav'}"
        other_path = output_dir / f"{stem}{'.wav' if is_mp3 else '.mp3'}"
        if other_path.is_file():
            try:
                other_path.unlink()
            except OSError:
                pass
        out_path.write_bytes(resp.content)
        duration = probe_audio_duration(out_path, self.config)
        if duration <= 0.0:
            duration = round(max(1.5, len(text) / 12.0), 2)
        cues = split_text_to_timed_segments(text, duration)
        return TTSResult(audio_path=str(out_path), duration_seconds=duration, segments=cues)
