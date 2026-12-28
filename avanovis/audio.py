"""PipeWire/ALSA (Linux) and sounddevice/PortAudio (Windows) live PCM capture & audio helpers."""

from __future__ import annotations

import io
import json
import math
import mimetypes
import shutil
import struct
import subprocess
import sys
import threading
import wave
from pathlib import Path
from typing import Callable

SAMPLE_RATE = 16000
CHANNELS = 1
BYTES_PER_SAMPLE = 2
CHUNK_DURATION_MS = 100
CHUNK_FRAMES = int(SAMPLE_RATE * (CHUNK_DURATION_MS / 1000.0))  # 1600 frames
CHUNK_BYTES = CHUNK_FRAMES * CHANNELS * BYTES_PER_SAMPLE  # 3200 bytes

AUDIO_MIME_BY_EXT: dict[str, str] = {
    ".wav": "audio/wav",
    ".mp3": "audio/mp3",
    ".mpeg": "audio/mpeg",
    ".mpga": "audio/mpeg",
    ".m4a": "audio/m4a",
    ".aac": "audio/aac",
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/opus",
    ".flac": "audio/flac",
    ".webm": "audio/webm",
    ".aiff": "audio/aiff",
    ".aif": "audio/aiff",
}


def detect_audio_mime(path: str | Path) -> str:
    p = Path(path)
    ext = p.suffix.lower()
    if ext in AUDIO_MIME_BY_EXT:
        return AUDIO_MIME_BY_EXT[ext]
    guessed, _ = mimetypes.guess_type(str(p))
    if guessed and guessed.startswith("audio/"):
        return guessed
    return "audio/wav"


def pcm_rms_level(pcm_bytes: bytes) -> float:
    """Compute normalized perceptual RMS level [0.0, 1.0] for 16-bit LE mono PCM."""
    count = len(pcm_bytes) // 2
    if count <= 0:
        return 0.0
    step = max(1, count // 800)
    total = 0.0
    sampled = 0
    for i in range(0, count * 2 - 1, step * 2):
        (sample,) = struct.unpack_from("<h", pcm_bytes, i)
        norm = sample / 32768.0
        total += norm * norm
        sampled += 1
    if sampled == 0:
        return 0.0
    rms = math.sqrt(total / sampled)
    return max(0.0, min(1.0, math.pow(rms * 3.2, 0.7)))


def pcm_to_wav_bytes(pcm_bytes: bytes, sample_rate: int = SAMPLE_RATE, channels: int = CHANNELS) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(BYTES_PER_SAMPLE)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def parse_pw_dump_sources(raw_json: str) -> list[dict[str, str]]:
    """Extract PipeWire Audio/Source devices from `pw-dump` JSON output."""
    try:
        data = json.loads(raw_json)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, list):
        return []
    devices: list[dict[str, str]] = []
    seen: set[str] = set()
    for obj in data:
        if not isinstance(obj, dict):
            continue
        if obj.get("type") != "PipeWire:Interface:Node":
            continue
        props = (obj.get("info") or {}).get("props") or {}
        if props.get("media.class") != "Audio/Source":
            continue
        name = str(props.get("node.name") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        desc = str(props.get("node.description") or props.get("node.nick") or name).strip()
        devices.append({"id": name, "label": desc})
    return devices


def _list_sounddevice_inputs() -> list[dict[str, str]]:
    result = [{"id": "", "label": "پیش‌فرض سیستم"}]
    try:
        import sounddevice as sd

        seen_labels: set[str] = set()
        for idx, dev in enumerate(sd.query_devices()):
            if int(dev.get("max_input_channels") or 0) <= 0:
                continue
            name = str(dev.get("name") or f"Input {idx}").strip()
            if name in seen_labels:
                continue
            seen_labels.add(name)
            result.append({"id": f"sd:{idx}:{name}", "label": name})
    except Exception:
        pass
    return result


def list_input_devices() -> list[dict[str, str]]:
    """List available microphone input devices (PipeWire/ALSA on Linux, PortAudio on Windows)."""
    if sys.platform == "win32":
        return _list_sounddevice_inputs()

    result = [{"id": "", "label": "پیش‌فرض سیستم"}]
    if shutil.which("pw-dump"):
        try:
            proc = subprocess.run(
                ["pw-dump"],
                capture_output=True,
                text=True,
                timeout=4,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout:
                found = parse_pw_dump_sources(proc.stdout)
                if found:
                    result.extend(found)
                    return result
        except (OSError, subprocess.SubprocessError):
            pass

    if shutil.which("arecord"):
        try:
            proc = subprocess.run(
                ["arecord", "-l"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            if proc.returncode == 0:
                for line in proc.stdout.splitlines():
                    if line.startswith("card "):
                        result.append({"id": f"alsa:{line}", "label": line.strip()})
        except (OSError, subprocess.SubprocessError):
            pass
    return result


def build_capture_command(device: str = "") -> tuple[list[str], str]:
    """Build Linux subprocess command returning 16 kHz s16le mono raw PCM to stdout."""
    if shutil.which("pw-record"):
        cmd = [
            "pw-record",
            "--raw",
            "--rate",
            str(SAMPLE_RATE),
            "--channels",
            str(CHANNELS),
            "--format",
            "s16",
            "--latency",
            f"{CHUNK_DURATION_MS}ms",
        ]
        if device and not device.startswith(("alsa:", "sd:")):
            cmd.extend(["--target", device])
        cmd.append("-")
        return cmd, "pw-record"

    if shutil.which("arecord"):
        return [
            "arecord",
            "-q",
            "-t",
            "raw",
            "-f",
            "S16_LE",
            "-r",
            str(SAMPLE_RATE),
            "-c",
            str(CHANNELS),
            "-",
        ], "arecord"

    raise RuntimeError(
        "ابزار ضبط صدا (pw-record یا arecord) پیدا نشد. لطفاً بسته pipewire-bin یا alsa-utils را نصب کنید."
    )


def _resolve_sd_device(device: str) -> int | None:
    if not device:
        return None
    if device.startswith("sd:"):
        parts = device.split(":", 2)
        if len(parts) >= 2:
            try:
                return int(parts[1])
            except ValueError:
                pass
    return None


class AudioRecorder:
    """Streams live 16 kHz mono 16-bit LE PCM chunks from the microphone."""

    def __init__(
        self,
        *,
        device: str = "",
        on_chunk: Callable[[bytes], None],
        on_level: Callable[[float], None] | None = None,
        on_error: Callable[[str], None] | None = None,
    ) -> None:
        self.device = device
        self.on_chunk = on_chunk
        self.on_level = on_level
        self.on_error = on_error
        self._proc: subprocess.Popen[bytes] | None = None
        self._sd_stream: object | None = None
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self.backend = ""

    @property
    def is_running(self) -> bool:
        if sys.platform == "win32":
            return self._sd_stream is not None
        return self._proc is not None and self._proc.poll() is None

    def start(self) -> None:
        if self.is_running:
            return
        self._stop_event.clear()
        if sys.platform == "win32":
            self._start_sounddevice()
            return
        cmd, backend = build_capture_command(self.device)
        self.backend = backend
        self._proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
        )
        self._thread = threading.Thread(target=self._reader_loop, name="avanovis-audio", daemon=True)
        self._thread.start()

    def _start_sounddevice(self) -> None:
        try:
            import sounddevice as sd
        except ImportError as exc:
            raise RuntimeError("ماژول sounddevice برای ضبط صدا در ویندوز یافت نشد.") from exc

        self.backend = "sounddevice"
        dev_idx = _resolve_sd_device(self.device)

        def _callback(indata, _frames, _time_info, status) -> None:
            if self._stop_event.is_set():
                return
            if status and self.on_error:
                # Ignore benign overflow/underflow spam; only surface severe issues
                pass
            raw = bytes(indata)
            if not raw:
                return
            if self.on_level:
                self.on_level(pcm_rms_level(raw))
            self.on_chunk(raw)

        try:
            stream = sd.RawInputStream(
                samplerate=SAMPLE_RATE,
                blocksize=CHUNK_FRAMES,
                device=dev_idx,
                channels=CHANNELS,
                dtype="int16",
                callback=_callback,
            )
            stream.start()
            self._sd_stream = stream
        except Exception as exc:
            raise RuntimeError(f"خطا در باز کردن میکروفون ویندوز: {exc}") from exc

    def _reader_loop(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        buf = bytearray()
        try:
            while not self._stop_event.is_set():
                data = proc.stdout.read(CHUNK_BYTES - len(buf))
                if not data:
                    if not self._stop_event.is_set():
                        err_text = ""
                        if proc.stderr is not None:
                            try:
                                err_text = proc.stderr.read().decode("utf-8", "replace").strip()
                            except OSError:
                                pass
                        msg = err_text or "جریان ضبط میکروفون متوقف شد."
                        if self.on_error:
                            self.on_error(msg)
                    break
                buf.extend(data)
                if len(buf) >= CHUNK_BYTES:
                    chunk = bytes(buf[:CHUNK_BYTES])
                    del buf[:CHUNK_BYTES]
                    if self.on_level:
                        self.on_level(pcm_rms_level(chunk))
                    self.on_chunk(chunk)
            if buf and len(buf) >= 2:
                aligned_len = (len(buf) // 2) * 2
                if aligned_len > 0:
                    tail = bytes(buf[:aligned_len])
                    if self.on_level:
                        self.on_level(pcm_rms_level(tail))
                    self.on_chunk(tail)
        except Exception as exc:
            if not self._stop_event.is_set() and self.on_error:
                self.on_error(str(exc))

    def stop(self) -> None:
        self._stop_event.set()
        if self._sd_stream is not None:
            stream = self._sd_stream
            self._sd_stream = None
            try:
                stream.stop()  # type: ignore[attr-defined]
                stream.close()  # type: ignore[attr-defined]
            except Exception:
                pass
            return

        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    proc.kill()
                    proc.wait(timeout=1.0)
                except (OSError, subprocess.TimeoutExpired):
                    pass
        t = self._thread
        self._thread = None
        if t is not None and t is not threading.current_thread():
            t.join(timeout=1.0)
