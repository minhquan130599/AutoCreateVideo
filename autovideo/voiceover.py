"""Voice-over for finished videos through a VieNeu TTS server (OpenAI-style /v1/audio/speech).

VideoScript writes the spoken lines with their start/end second for every video; here each
line is spoken by the TTS server, trimmed, and chained into one flowing narration (short
breaths between lines, one even tempo and loudness), and the result replaces the video's own
sound (or is mixed over it, quieter).
"""
from __future__ import annotations

import asyncio
import io
import re
import shutil
import subprocess
import wave
from pathlib import Path
from typing import Any, Callable

import httpx

# Style presets: the label shown in the dashboard and the direction given to the script writer.
STYLES: dict[str, tuple[str, str]] = {
    "review": ("Review chân thực", "honest first-person review from a real customer who is genuinely hooked: excited, "
               "personal, shares the craving, the taste/feel and the one detail that won them over"),
    "sales": ("Bán hàng năng động", "energetic, upbeat seller voice: punchy lines, the product's real benefits, "
              "ending on a warm, confident closing line"),
    "story": ("Kể chuyện cảm xúc", "warm storytelling: a small everyday moment (family, friends, work break) with the "
              "product as the natural part of it"),
    "funny": ("Hài hước nhẹ nhàng", "light, witty humor with playful wording, never mocking anyone"),
    "genz": ("Trẻ trung Gen Z", "young Gen Z tone with common, clean slang, short and catchy"),
    "asmr": ("Nhẹ nhàng / ASMR", "calm, soft and slow, intimate words about the sounds, textures and the cosy feeling "
             "the product brings"),
    "expert": ("Chuyên gia hướng dẫn", "a knowledgeable cook/expert explaining simply how to use the product right"),
}
SPEECH_RATE = 4.2        # syllables per second the script writer aims for (VieNeu reads ~4.1-4.3)
MAX_TEMPO = 1.25         # the whole narration is sped up at most this much when it runs long
MIN_PAUSE = 0.12         # breath between two lines
MAX_PAUSE = 0.25         # longest silence allowed between two lines (a real TikTok voice-over: ~0.2s)
VOICE_TAGS = {"[cười]", "[thở dài]", "[hắng giọng]"}  # emotion tags the VieNeu voice performs
TAIL = 0.45              # room left after the last word
# Shop-cart calls to action are no longer spoken (older scripts still carry them).
CART_RE = re.compile(r"gi[ỏo] h[àa]ng|ch[ốo]t đơn|đặt h[àa]ng|mua ngay", re.IGNORECASE)


def find_ffmpeg() -> str | None:
    # A current build first: the anaconda one on PATH dates from 2013 (no faststart, odd scale rules).
    winget = sorted((Path.home() / "AppData" / "Local" / "Microsoft" / "WinGet" / "Packages")
                    .glob("Gyan.FFmpeg*/*/bin/ffmpeg.exe"), reverse=True)
    if winget:
        return str(winget[0])
    found = shutil.which("ffmpeg")
    if found:
        return found
    for candidate in (Path.home() / "anaconda3" / "Scripts" / "ffmpeg.exe",
                      Path.home() / "anaconda3" / "Library" / "bin" / "ffmpeg.exe"):
        if candidate.is_file():
            return str(candidate)
    return None


FFMPEG = find_ffmpeg()


class VoiceError(RuntimeError):
    pass


def style_text(settings: dict[str, Any]) -> str:
    """The style direction sent to VideoScript."""
    if settings.get("voice_style") == "custom" and str(settings.get("voice_style_custom") or "").strip():
        return str(settings["voice_style_custom"]).strip()
    return STYLES.get(settings.get("voice_style") or "review", STYLES["review"])[1]


def clean_lines(voiceover: Any, duration: float | None = None) -> list[dict[str, Any]]:
    """Valid, time-ordered lines from a script's "voiceover" field."""
    lines = (voiceover or {}).get("lines") if isinstance(voiceover, dict) else voiceover
    out = []
    for line in lines or []:
        if not isinstance(line, dict):
            continue
        text = re.sub(r"\s+", " ", str(line.get("text") or "")).strip()
        # Emotion tags are performed by the voice: kept as-is; any other bracketed text is dropped.
        text = re.sub(r"\[([^\]]*)\]", lambda m: f" [{m.group(1).strip().lower()}] "
                      if f"[{m.group(1).strip().lower()}]" in VOICE_TAGS else " ", text)
        # Emoji / hashtags / symbols are read out oddly or not at all.
        text = re.sub(r"#\S+|[^\w\s.,!?…:;'\"()%/\[\]-]", "", text)
        text = re.sub(r"\s+", " ", text).strip()
        try:
            start = float(line.get("start") or 0)
            end = float(line.get("end") or start)
        except (TypeError, ValueError):
            continue
        if not text or start < 0 or (duration and start >= duration - 0.3) or CART_RE.search(text):
            continue
        out.append({"start": start, "end": max(end, start + 0.5), "text": text})
    return sorted(out, key=lambda x: x["start"])


def _headers(settings: dict[str, Any]) -> dict[str, str]:
    key = str(settings.get("voice_api_key") or "")
    return {"Authorization": f"Bearer {key}"} if key else {}


def _base(settings: dict[str, Any]) -> str:
    base = str(settings.get("voice_url") or "").rstrip("/")
    if not base:
        raise VoiceError("Chưa cấu hình địa chỉ server TTS")
    return base


async def list_voices(settings: dict[str, Any]) -> list[dict[str, Any]]:
    async with httpx.AsyncClient(timeout=10) as client:
        try:
            response = await client.get(f"{_base(settings)}/v1/voices", headers=_headers(settings))
        except httpx.HTTPError as exc:
            raise VoiceError(f"Không kết nối được server TTS ({settings.get('voice_url')}): {exc}") from exc
    if response.status_code >= 400:
        raise VoiceError(f"Server TTS báo lỗi HTTP {response.status_code}: {response.text[:200]}")
    return list(response.json().get("voices") or [])


async def speak(settings: dict[str, Any], text: str, voice: str | None = None,
                temperature: float | None = None, client: httpx.AsyncClient | None = None) -> bytes:
    """One WAV file for `text`."""
    body = {"model": "vieneu", "input": text[:4000], "response_format": "wav",
            "voice": voice if voice is not None else (settings.get("voice_id") or None),
            "temperature": temperature if temperature is not None else settings.get("voice_temperature", 80) / 100}
    own = client is None
    client = client or httpx.AsyncClient(timeout=httpx.Timeout(20, read=240))
    try:
        response = await client.post(f"{_base(settings)}/v1/audio/speech", json=body, headers=_headers(settings))
    except httpx.HTTPError as exc:
        raise VoiceError(f"Không kết nối được server TTS: {exc}") from exc
    finally:
        if own:
            await client.aclose()
    if response.status_code >= 400:
        raise VoiceError(f"Server TTS báo lỗi HTTP {response.status_code}: {response.text[:200]}")
    if not response.content.startswith(b"RIFF"):
        raise VoiceError("Server TTS không trả về file WAV")
    return response.content


def wav_seconds(data: bytes) -> float:
    with wave.open(io.BytesIO(data)) as w:
        return w.getnframes() / float(w.getframerate())


def trim_silence(data: bytes, threshold: float = 0.02, margin: float = 0.04) -> bytes:
    """The WAV without the silence the TTS leaves before and after the words, so lines can be
    joined at a natural breath instead of a dead gap."""
    with wave.open(io.BytesIO(data)) as w:
        params = w.getparams()
        frames = w.readframes(w.getnframes())
    if params.sampwidth != 2:
        return data
    samples = memoryview(frames).cast("h")
    step = params.nchannels
    limit = int(32767 * threshold)
    total = len(samples) // step
    first = next((i for i in range(total) if abs(samples[i * step]) > limit), None)
    if first is None:
        return data
    last = next(i for i in range(total - 1, -1, -1) if abs(samples[i * step]) > limit)
    pad = int(margin * params.framerate)
    first, last = max(0, first - pad), min(total, last + pad + 1)
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setparams(params)
        w.writeframes(frames[first * step * 2:last * step * 2])
    return out.getvalue()


def plan_lines(lines: list[dict[str, Any]], durations: list[float], speed: float, video_seconds: float) -> list[dict[str, Any]]:
    """Where each spoken line goes. The lines are chained into one flowing narration: the same
    tempo for all of them (sped up as a whole, <= MAX_TEMPO, only when it runs long) and a short
    breath between lines that follows the script's timing but never grows into a dead gap."""
    if not lines:
        return []
    first = min(max(lines[0]["start"], 0.15), 1.0)
    room = video_seconds - TAIL - first
    tempo = speed
    need = sum(durations) / tempo + MIN_PAUSE * (len(lines) - 1)
    if need > room:
        tempo = min(MAX_TEMPO * max(speed, 1.0), sum(durations) / max(0.5, room - MIN_PAUSE * (len(lines) - 1)))
    placed, cursor = [], first
    for i, (line, seconds) in enumerate(zip(lines, durations)):
        start = first if i == 0 else cursor + min(MAX_PAUSE, max(MIN_PAUSE, line["start"] - cursor))
        length = seconds / tempo
        if placed and start + length > video_seconds - 0.1:
            break  # a line cut mid-word sounds worse than one line less
        placed.append({**line, "at": round(start, 3), "tempo": round(tempo, 4), "length": round(length, 3)})
        cursor = start + length
    return placed


def _atempo(tempo: float) -> str:
    # atempo accepts 0.5..2.0 per filter: chain for values outside that range.
    parts = []
    while tempo > 2.0:
        parts.append("atempo=2.0")
        tempo /= 2.0
    while tempo < 0.5:
        parts.append("atempo=0.5")
        tempo /= 0.5
    parts.append(f"atempo={tempo:.4f}")
    return ",".join(parts)


def probe_seconds(ffmpeg: str, video: Path) -> float:
    """Video length from ffmpeg's own report (ffprobe may be missing)."""
    result = subprocess.run([ffmpeg, "-hide_banner", "-i", str(video)], capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=60,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", result.stderr)
    if not match:
        raise VoiceError("Không đọc được độ dài video")
    h, m, s = match.groups()
    return int(h) * 3600 + int(m) * 60 + float(s)


def has_audio(ffmpeg: str, video: Path) -> bool:
    result = subprocess.run([ffmpeg, "-hide_banner", "-i", str(video)], capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=60,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return "Audio:" in result.stderr


def mix(ffmpeg: str, video: Path, clips: list[Path], placed: list[dict[str, Any]], target: Path,
        video_seconds: float, voice_volume: float, original_volume: float) -> None:
    """Write `target`: the video's picture untouched, the spoken lines at their seconds, the
    original sound kept only at `original_volume` (0 = muted)."""
    args = [ffmpeg, "-y", "-loglevel", "error", "-i", str(video)]
    for clip in clips:
        args += ["-i", str(clip)]
    chains, voices = [], []
    for i, item in enumerate(placed):
        ms = int(item["at"] * 1000)
        out_at = max(0.0, item["length"] - 0.06)
        # Short fades at both ends: no clicks where a line starts or stops.
        chains.append(f"[{i + 1}:a]aresample=48000,aformat=channel_layouts=mono,{_atempo(item['tempo'])},"
                      f"afade=t=in:d=0.02,afade=t=out:st={out_at:.3f}:d=0.06,adelay={ms}|{ms},apad[v{i}]")
        voices.append(f"[v{i}]")
    # One voice track at an even loudness, so no line sounds louder or quieter than the others.
    chains.append(f"{''.join(voices)}amix=inputs={len(voices)}:normalize=0:dropout_transition=0,"
                  f"atrim=0:{video_seconds:.3f},loudnorm=I=-15:TP=-1.5:LRA=7,aresample=48000,"
                  f"volume={voice_volume:.2f},apad[voice]")
    labels = ["[voice]"]
    if original_volume > 0 and has_audio(ffmpeg, video):
        chains.append(f"[0:a]aresample=48000,volume={original_volume:.2f},apad[orig]")
        labels.append("[orig]")
    fade = max(0.0, video_seconds - 0.35)
    chains.append(f"{''.join(labels)}amix=inputs={len(labels)}:normalize=0:dropout_transition=0,"
                  f"atrim=0:{video_seconds:.3f},afade=t=out:st={fade:.3f}:d=0.35[aout]")
    temp = target.with_name(target.stem + ".part.mp4")
    args += ["-filter_complex", ";".join(chains), "-map", "0:v:0", "-map", "[aout]",
             "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-t", f"{video_seconds:.3f}",
             "-movflags", "+faststart", str(temp)]
    result = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode != 0 or not temp.is_file() or not temp.stat().st_size:
        temp.unlink(missing_ok=True)
        raise VoiceError(f"ffmpeg ghép tiếng lỗi: {result.stderr.strip()[-300:]}")
    temp.replace(target)


async def dub_video(settings: dict[str, Any], ffmpeg: str | None, video: Path, voiceover: Any, target: Path,
                    on_status: Callable[[str], None] | None = None) -> Path:
    """Speak the script's lines and put them on `video` -> `target`."""
    if not ffmpeg:
        raise VoiceError("Không tìm thấy ffmpeg để ghép tiếng")
    seconds = await asyncio.to_thread(probe_seconds, ffmpeg, video)
    lines = clean_lines(voiceover, seconds)
    if not lines:
        raise VoiceError("Kịch bản không có lời thoại (tạo khi chưa bật lồng tiếng?)")
    work = target.parent / (target.stem + "_tts")
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    try:
        clips, durations = [], []
        async with httpx.AsyncClient(timeout=httpx.Timeout(20, read=240)) as client:
            for i, line in enumerate(lines):
                if on_status:
                    on_status(f"Lồng tiếng: đọc câu {i + 1}/{len(lines)}")
                data = trim_silence(await speak(settings, line["text"], client=client))
                path = work / f"{i + 1:02d}.wav"
                path.write_bytes(data)
                clips.append(path)
                durations.append(wav_seconds(data))
        speed = max(0.7, min(1.5, settings.get("voice_speed", 100) / 100))
        placed = plan_lines(lines, durations, speed, seconds)
        if not placed:
            raise VoiceError("Không còn câu thoại nào nằm trong độ dài video")
        await asyncio.to_thread(mix, ffmpeg, video, clips[:len(placed)], placed, target, seconds,
                                settings.get("voice_volume", 100) / 100, settings.get("voice_original_volume", 0) / 100)
        return target
    finally:
        shutil.rmtree(work, ignore_errors=True)
