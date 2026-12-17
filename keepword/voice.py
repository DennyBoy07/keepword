"""Voice (BondBot equivalent): local speech-to-text in, local text-to-
speech out, wired into the Ask flow.

Bond's voice agent is called BondBot (microphone + screen capture in the
original's Mac app). Keepword's voice is free and local-first — no paid
speech APIs, no Deepgram/ElevenLabs accounts, no audio ever sent to a
third party:

- ``MockVoiceProvider``: scripted phrases in, recorded replies out.
  Used by the demo, the tests, and CI — no microphone, no speakers.
- ``SystemTTS``: the operating system's own voice — macOS ``say``,
  Linux ``espeak``/``spd-say``, Windows PowerShell
  ``System.Speech``. Free, already on the machine. Falls back gracefully
  (reports unavailable) instead of raising.
- ``LocalSTT``: transcribes an audio file with a local engine when one
  is installed — the ``whisper`` CLI (faster-whisper / openai-whisper)
  or the ``vosk`` package with a local model (KEEPWORD_VOSK_MODEL).
  No cloud STT, no API key. If no engine is installed it reports
  unavailable with install instructions.
- ``LocalVoiceProvider``: SystemTTS + LocalSTT combined.
- Live mic capture (``MicSource`` + ``listen_once`` +
  ``LiveVoiceProvider``): the microphone is captured live in 100 ms
  chunks (16 kHz mono 16-bit PCM) through an optional capture library
  — ``sounddevice`` first, then ``PyAudio`` (``pip install sounddevice``;
  both optional, the stdlib-only core still runs without them). Capture
  stops on silence (default 1.5 s) or a max length (default 30 s); the
  captured frames are written to a temporary WAV and transcribed by the
  local STT — audio never leaves the machine. With no mic, no capture
  library, or no STT engine, listening refuses cleanly with a message
  saying exactly what is missing, and never pretends to have heard
  anything. A ``MockMicSource`` + ``MockSTT`` pair proves the whole
  pipeline offline (mic frames → STT → Ask → TTS) with no hardware.

Honest limit: live mic capture and real STT engines are only verified
on a real desktop with a microphone — this Linux VM / CI has no mic
and no STT engine, so the live path is proven here by the mock
pipeline and the graceful-refusal paths only.
"""
from __future__ import annotations

import array
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import wave
from pathlib import Path
from typing import Callable, Iterator, Optional

SAMPLE_RATE = 16000
CHANNELS = 1
CHUNK_MS = 100  # one frame = 100 ms of 16 kHz mono 16-bit PCM


def _frame_bytes(samples: int, amplitude: int = 5000) -> bytes:
    """One PCM frame of ``samples`` 16-bit samples at ``amplitude``.

    Test helper: a loud frame (speech-like energy) or silence
    (amplitude 0)."""
    return struct.pack(f"<{samples}h", *([amplitude] * samples))


def _loud_frame(chunk_ms: int = CHUNK_MS) -> bytes:
    return _frame_bytes(int(SAMPLE_RATE * chunk_ms / 1000), amplitude=5000)


def _silent_frame(chunk_ms: int = CHUNK_MS) -> bytes:
    return _frame_bytes(int(SAMPLE_RATE * chunk_ms / 1000), amplitude=0)


def rms(frame: bytes) -> float:
    """Root-mean-square energy of one 16-bit PCM frame (0.0 = silence)."""
    if not frame:
        return 0.0
    samples = array.array("h")
    samples.frombytes(frame[: len(frame) - (len(frame) % 2)])
    if not samples:
        return 0.0
    return math.sqrt(sum(s * s for s in samples) / len(samples))


def write_wav(frames: list[bytes], path: str | Path) -> Path:
    """Write PCM frames to a 16 kHz mono 16-bit WAV file."""
    path = Path(path)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(CHANNELS)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(b"".join(frames))
    return path


class MockVoiceProvider:
    """Scripted voice in, recorded voice out. No mic, no speakers.

    ``listen()`` returns the next scripted phrase (default: a question
    about what to do first); ``speak()`` records the reply text."""

    name = "mock"

    def __init__(self, scripted: Optional[list[str]] = None):
        self.scripted = list(scripted) if scripted is not None else ["what should I do first?"]
        self.spoken: list[str] = []
        self._heard: list[str] = []

    def listen(self, source: Optional[str] = None) -> str:
        text = self.scripted.pop(0) if self.scripted else ""
        if text:
            self._heard.append(text)
        return text

    def speak(self, text: str) -> dict:
        self.spoken.append(text)
        return {"ok": True, "voice": "mock", "text": text,
                "detail": "recorded (mock voice — nothing played)"}

    def available(self) -> bool:
        return True


class SystemTTS:
    """Text-to-speech using the OS's own voice. Free, no accounts.

    macOS: ``say`` · Linux: ``espeak`` or ``spd-say`` · Windows:
    PowerShell ``System.Speech.Synthesis``. ``speak()`` never raises —
    it reports ``ok: False`` when no engine is available."""

    name = "system-tts"

    def _command(self, text: str) -> Optional[list[str]]:
        if sys.platform == "darwin" and shutil.which("say"):
            return ["say", text]
        if sys.platform.startswith("linux"):
            if shutil.which("espeak"):
                return ["espeak", text]
            if shutil.which("spd-say"):
                return ["spd-say", text]
        if sys.platform == "win32" and shutil.which("powershell"):
            safe = text.replace("'", "''")
            script = (
                "Add-Type -AssemblyName System.Speech; "
                "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                f"$s.Speak('{safe}') | Out-Null"
            )
            return ["powershell", "-NoProfile", "-NonInteractive",
                    "-Command", script]
        return None

    def available(self) -> bool:
        return self._command("test") is not None

    def speak(self, text: str) -> dict:
        cmd = self._command(text)
        if cmd is None:
            return {"ok": False, "voice": "system-tts",
                    "detail": "no system TTS found (macOS: say, Linux: "
                              "espeak/spd-say, Windows: PowerShell System.Speech)"}
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        except Exception as exc:  # noqa: BLE001 — report, never raise
            return {"ok": False, "voice": "system-tts", "detail": f"TTS failed: {exc}"}
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "unknown error").strip()
            return {"ok": False, "voice": "system-tts",
                    "detail": f"TTS failed: {detail[:200]}"}
        return {"ok": True, "voice": "system-tts",
                "detail": "spoken with the system voice"}


class LocalSTT:
    """Local speech-to-text for an audio file. Free, no cloud, no key.

    Tries, in order: the ``whisper`` CLI, then the ``vosk`` package with
    a local model (KEEPWORD_VOSK_MODEL). Reports unavailable when neither
    is installed, with install instructions — never raises, never sends
    audio anywhere."""

    name = "local-stt"

    def _whisper(self, audio_path: str) -> Optional[str]:
        if not shutil.which("whisper"):
            return None
        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.run(
                ["whisper", audio_path, "--model", "tiny",
                 "--output_format", "txt", "--output_dir", tmp,
                 "--language", "en", "--fp16", "False"],
                capture_output=True, text=True, timeout=300)
            if proc.returncode != 0:
                return None
            out = Path(tmp) / (Path(audio_path).stem + ".txt")
            if out.exists():
                return out.read_text(encoding="utf-8").strip()
            return None

    def _vosk(self, audio_path: str) -> Optional[str]:
        model_dir = os.environ.get("KEEPWORD_VOSK_MODEL", "")
        if not model_dir or not Path(model_dir).is_dir():
            return None
        try:
            import wave  # noqa: PLC0415 — optional dependency, imported lazily
            from vosk import KaldiRecognizer, Model  # noqa: PLC0415
        except ImportError:
            return None
        try:
            import json as _json
            model = Model(model_dir)
            rec = KaldiRecognizer(model, 16000)
            with wave.open(audio_path, "rb") as wf:
                if wf.getnchannels() != 1 or wf.getsampwidth() != 2:
                    return None  # vosk needs 16kHz mono 16-bit WAV
                frames = wf.readframes(wf.getnframes())
            rec.AcceptWaveform(frames)
            return _json.loads(rec.FinalResult()).get("text", "").strip()
        except Exception:
            return None

    def available(self) -> bool:
        return (shutil.which("whisper") is not None
                or bool(os.environ.get("KEEPWORD_VOSK_MODEL", "")))

    def transcribe_frames(self, frames: list[bytes]) -> dict:
        """Transcribe captured PCM frames (16 kHz mono 16-bit).

        Writes the frames to a temporary WAV and transcribes it with
        the local engine. Never raises — returns ok False with a clear
        reason when there is nothing to transcribe or no engine."""
        if not frames or not any(frames):
            return {"ok": False, "voice": "local-stt", "text": "",
                    "detail": "no audio captured — nothing to transcribe"}
        with tempfile.TemporaryDirectory() as tmp:
            wav = write_wav(frames, Path(tmp) / "capture.wav")
            return self.transcribe_file(str(wav))

    def transcribe_file(self, audio_path: str) -> dict:
        if not Path(audio_path).is_file():
            return {"ok": False, "voice": "local-stt", "text": "",
                    "detail": f"audio file not found: {audio_path}"}
        text = self._whisper(audio_path)
        engine = "whisper"
        if text is None:
            text = self._vosk(audio_path)
            engine = "vosk"
        if text is None:
            return {"ok": False, "voice": "local-stt", "text": "",
                    "detail": "no local STT engine found — install the "
                              "whisper CLI (pip install openai-whisper) or "
                              "set KEEPWORD_VOSK_MODEL to a local Vosk model"}
        return {"ok": True, "voice": "local-stt", "text": text,
                "engine": engine, "detail": f"transcribed with {engine}"}


class LocalVoiceProvider:
    """System TTS out + local STT in (audio file). No live mic capture —
    listen() with no file returns "" and says so honestly. Use
    LiveVoiceProvider for the microphone."""

    name = "local"

    def __init__(self):
        self.tts = SystemTTS()
        self.stt = LocalSTT()

    def available(self) -> bool:
        return self.tts.available() or self.stt.available()

    def listen(self, source: Optional[str] = None) -> str:
        if source:
            result = self.stt.transcribe_file(source)
            return result.get("text", "") if result.get("ok") else ""
        return ""  # no live mic capture; use --file, --text, or the live provider

    def speak(self, text: str) -> dict:
        return self.tts.speak(text)


class MicUnavailableError(Exception):
    """Raised only when code insists on opening a mic that is not there.

    The normal paths never raise: they return a result dict whose
    ``detail`` says exactly what is missing (library / device / STT)."""


class MicSource:
    """A live microphone. Subclasses provide the capture library.

    ``iter_frames`` yields 16 kHz mono 16-bit PCM chunks (100 ms each)
    until the caller stops iterating. ``available()`` must be checked
    first — a source that is not available explains why in ``reason()``
    instead of crashing when opened."""

    name = "mic"

    def available(self) -> bool:
        return False

    def reason(self) -> str:
        return "microphone not available"

    def iter_frames(self, chunk_ms: int = CHUNK_MS) -> Iterator[bytes]:
        raise MicUnavailableError(self.reason())


class NoMicSource(MicSource):
    """No microphone can be opened. Carries the exact reason so the CLI
    can tell the user what is missing instead of pretending to listen."""

    name = "none"

    def __init__(self, reason: str):
        self._reason = reason

    def available(self) -> bool:
        return False

    def reason(self) -> str:
        return self._reason


class SoundDeviceMicSource(MicSource):
    """Live mic via the ``sounddevice`` package (``pip install
    sounddevice``). Optional dependency, imported lazily — the rest of
    Keepword runs fine without it."""

    name = "sounddevice"

    def available(self) -> bool:
        try:
            import sounddevice as sd  # noqa: PLC0415
        except ImportError:
            return False
        try:
            sd.query_devices(kind="input")
            return True
        except Exception:
            return False

    def reason(self) -> str:
        try:
            import sounddevice as sd  # noqa: PLC0415
        except ImportError:
            return ("no microphone capture library installed — install it "
                    "with: pip install sounddevice")
        try:
            sd.query_devices(kind="input")
        except Exception:
            return ("sounddevice is installed but no input device was "
                    "found — check the microphone is plugged in and "
                    "allowed (macOS: System Settings → Privacy & Security "
                    "→ Microphone; Windows: Settings → Privacy → Microphone)")
        return "microphone not available"

    def iter_frames(self, chunk_ms: int = CHUNK_MS) -> Iterator[bytes]:
        import queue  # noqa: PLC0415 — only needed while capturing
        import sounddevice as sd  # noqa: PLC0415
        blocksize = int(SAMPLE_RATE * chunk_ms / 1000)
        frames: queue.Queue[bytes] = queue.Queue()

        def _callback(indata, _frames, _time, _status):
            frames.put(bytes(indata))

        stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=CHANNELS,
                                dtype="int16", blocksize=blocksize,
                                callback=_callback)
        stream.start()
        try:
            while True:
                yield frames.get()
        finally:
            stream.stop()
            stream.close()


class PyAudioMicSource(MicSource):
    """Live mic via the ``PyAudio`` package (``pip install pyaudio``).
    Fallback when sounddevice is not installed. Optional dependency,
    imported lazily."""

    name = "pyaudio"

    def available(self) -> bool:
        try:
            import pyaudio  # noqa: PLC0415
        except ImportError:
            return False
        try:
            pa = pyaudio.PyAudio()
            try:
                pa.get_default_input_device_info()
                return True
            finally:
                pa.terminate()
        except Exception:
            return False

    def reason(self) -> str:
        try:
            import pyaudio  # noqa: PLC0415
        except ImportError:
            return ("no microphone capture library installed — install it "
                    "with: pip install pyaudio")
        try:
            pa = pyaudio.PyAudio()
            try:
                pa.get_default_input_device_info()
            finally:
                pa.terminate()
        except Exception:
            return ("PyAudio is installed but no input device was found — "
                    "check the microphone is plugged in and allowed "
                    "(macOS: System Settings → Privacy & Security → "
                    "Microphone; Windows: Settings → Privacy → Microphone)")
        return "microphone not available"

    def iter_frames(self, chunk_ms: int = CHUNK_MS) -> Iterator[bytes]:
        import pyaudio  # noqa: PLC0415
        chunk = int(SAMPLE_RATE * chunk_ms / 1000)
        pa = pyaudio.PyAudio()
        stream = pa.open(format=pyaudio.paInt16, channels=CHANNELS,
                         rate=SAMPLE_RATE, input=True,
                         frames_per_buffer=chunk)
        try:
            while True:
                yield stream.read(chunk, exception_on_overflow=False)
        finally:
            stream.stop_stream()
            stream.close()
            pa.terminate()


class MockMicSource(MicSource):
    """Scripted microphone for tests and the offline demo: yields a fixed
    list of PCM frames, then stops. No hardware, no speakers."""

    name = "mock"

    def __init__(self, frames: Optional[list[bytes]] = None):
        # A short "phrase" by default: 5 loud frames, then silence.
        self.frames = list(frames) if frames is not None else (
            [_loud_frame() for _ in range(5)] + [_silent_frame() for _ in range(3)])

    def available(self) -> bool:
        return True

    def reason(self) -> str:
        return "mock microphone (scripted frames)"

    def iter_frames(self, chunk_ms: int = CHUNK_MS) -> Iterator[bytes]:
        yield from self.frames


class MockSTT:
    """Scripted speech-to-text for tests: any captured frames come back
    as the scripted transcript. No engine, no audio processing."""

    name = "mock-stt"

    def __init__(self, transcript: str = "what should I do first?"):
        self.transcript = transcript
        self.calls: list[int] = []  # frame counts per call, for tests

    def available(self) -> bool:
        return True

    def transcribe_frames(self, frames: list[bytes]) -> dict:
        self.calls.append(len(frames))
        if not frames or not any(frames):
            return {"ok": False, "voice": "mock-stt", "text": "",
                    "detail": "no audio captured — nothing to transcribe"}
        return {"ok": True, "voice": "mock-stt", "text": self.transcript,
                "engine": "mock", "detail": "transcribed (mock STT)"}


def get_mic_source(name: Optional[str] = None) -> MicSource:
    """Pick a microphone source. 'auto' (default) tries sounddevice,
    then PyAudio; anything else is reported honestly in the returned
    NoMicSource's reason. 'mock' is the scripted source for tests/demo;
    'none' disables the mic. Name can also come from KEEPWORD_MIC."""
    name = (name or os.environ.get("KEEPWORD_MIC", "auto")).lower()
    if name == "mock":
        return MockMicSource()
    if name == "sounddevice":
        src: MicSource = SoundDeviceMicSource()
        return src if src.available() else NoMicSource(src.reason())
    if name == "pyaudio":
        src = PyAudioMicSource()
        return src if src.available() else NoMicSource(src.reason())
    if name == "none":
        return NoMicSource("microphone capture disabled (--mic none)")
    if name == "auto":
        for cls in (SoundDeviceMicSource, PyAudioMicSource):
            candidate = cls()
            if candidate.available():
                return candidate
        return NoMicSource(
            "no microphone capture library installed — install one with: "
            "pip install sounddevice  (or: pip install pyaudio). "
            "Then allow microphone access for the terminal "
            "(macOS: System Settings → Privacy & Security → Microphone; "
            "Windows: Settings → Privacy → Microphone).")
    raise ValueError(f"Unknown mic source {name!r}: use auto, sounddevice, "
                     "pyaudio, mock, or none.")


def listen_once(mic: MicSource, stt, max_seconds: float = 30.0,
                silence_seconds: float = 1.5, chunk_ms: int = CHUNK_MS,
                silence_rms: float = 200.0) -> dict:
    """Capture one spoken phrase from a live mic and transcribe it.

    Records 100 ms chunks until silence (``silence_seconds`` of frames
    below ``silence_rms`` energy, after at least one loud frame) or
    ``max_seconds``. Returns a dict: ok, text, detail, frames captured,
    seconds recorded. Never raises for a missing mic or STT engine —
    it returns ok False saying exactly what is missing. (KeyboardInterrupt
    propagates so Ctrl+C stops the listen loop cleanly.)"""
    if not mic.available():
        return {"ok": False, "text": "", "frames": 0, "seconds": 0.0,
                "detail": f"microphone not available — {mic.reason()}"}
    max_chunks = max(1, int(max_seconds * 1000 / chunk_ms))
    silence_chunks = max(1, int(silence_seconds * 1000 / chunk_ms))
    frames: list[bytes] = []
    quiet_run = 0
    heard_anything = False
    stream = mic.iter_frames(chunk_ms)
    try:
        for _ in range(max_chunks):
            frame = next(stream, None)
            if frame is None:
                break
            frames.append(frame)
            if rms(frame) >= silence_rms:
                heard_anything = True
                quiet_run = 0
            else:
                quiet_run += 1
                if heard_anything and quiet_run >= silence_chunks:
                    break
    finally:
        close = getattr(stream, "close", None)
        if callable(close):
            close()
    seconds = len(frames) * chunk_ms / 1000.0
    if not heard_anything:
        return {"ok": False, "text": "", "frames": len(frames),
                "seconds": seconds,
                "detail": "nothing heard — only silence was captured"}
    result = stt.transcribe_frames(frames)
    return {"ok": result.get("ok", False), "text": result.get("text", ""),
            "frames": len(frames), "seconds": seconds,
            "detail": result.get("detail", "")}


class LiveVoiceProvider:
    """Live microphone in, local STT, system TTS out — the BondBot
    equivalent. ``listen()`` captures one phrase from the mic and
    transcribes it locally; ``speak()`` answers out loud. Audio never
    leaves the machine. ``last_listen`` holds the last capture result
    (ok / text / detail) so callers can report honestly what happened."""

    name = "live"

    def __init__(self, mic: Optional[MicSource] = None, stt=None, tts=None):
        self.mic = mic if mic is not None else get_mic_source()
        self.stt = stt if stt is not None else LocalSTT()
        self.tts = tts if tts is not None else SystemTTS()
        self.last_listen: dict = {}

    def available(self) -> bool:
        return self.mic.available() and self.stt.available()

    def status(self) -> dict:
        return {
            "mic": {"ok": self.mic.available(), "detail": self.mic.reason()
                    if not self.mic.available() else f"{self.mic.name} ready"},
            "stt": {"ok": self.stt.available(),
                    "detail": "local STT engine found" if self.stt.available()
                    else "no local STT engine — install the whisper CLI "
                         "(pip install openai-whisper) or set "
                         "KEEPWORD_VOSK_MODEL to a local Vosk model"},
            "tts": {"ok": self.tts.available(),
                    "detail": "system TTS ready" if self.tts.available()
                    else "no system TTS found on this machine"},
        }

    def listen(self, source: Optional[str] = None) -> str:
        if source:
            result = self.stt.transcribe_file(source)
            self.last_listen = result
            return result.get("text", "") if result.get("ok") else ""
        result = listen_once(self.mic, self.stt)
        self.last_listen = result
        return result.get("text", "") if result.get("ok") else ""

    def speak(self, text: str) -> dict:
        return self.tts.speak(text)


def get_voice_provider(name: Optional[str] = None) -> object:
    """'mock' (default: scripted in, recorded out), 'local' (system TTS
    + local STT from a file) or 'live' (microphone in, local STT, system
    TTS out). Name can also come from KEEPWORD_VOICE_PROVIDER."""
    name = (name or os.environ.get("KEEPWORD_VOICE_PROVIDER", "mock")).lower()
    if name == "mock":
        return MockVoiceProvider()
    if name == "local":
        return LocalVoiceProvider()
    if name == "live":
        return LiveVoiceProvider()
    raise ValueError(f"Unknown voice provider {name!r}: use 'mock', 'local', or 'live'.")


def voice_round_trip(ask_fn: Callable[[str], str], voice,
                     question: Optional[str] = None,
                     audio_file: Optional[str] = None) -> dict:
    """One voice turn: listen → ask → speak the answer.

    ``ask_fn`` answers a text question (the CLI passes the Ask flow).
    Returns what was heard, the answer, and the speak result — the full
    voice-in → answer → voice-out path, proven offline by the mock."""
    heard = question if question is not None else voice.listen(audio_file)
    if not heard:
        return {"heard": "", "answer": "",
                "speak": {"ok": False, "detail": "nothing heard — pass "
                          "--text, --file, or a scripted phrase"},
                "detail": "nothing heard"}
    answer = ask_fn(heard)
    speak_result = voice.speak(answer)
    return {"heard": heard, "answer": answer, "speak": speak_result}


def live_listen_loop(ask_fn: Callable[[str], str], mic: Optional[MicSource] = None,
                     stt=None, tts=None, max_seconds: float = 30.0,
                     silence_seconds: float = 1.5,
                     turns: int = 0,
                     on_turn: Optional[Callable[[str, str, dict], None]] = None) -> dict:
    """Run live voice turns until stopped: mic → STT → ask → speak.

    ``turns`` caps the number of turns (0 = unlimited — stop with
    Ctrl+C, which propagates as KeyboardInterrupt). ``on_turn`` is
    called after each turn with (heard, answer, speak_result) so the
    caller can print it live. Returns how many turns ran and the last
    heard/answer pair. Silence-only captures are skipped (nothing heard,
    keep listening) rather than ending the loop. A missing mic or STT
    engine is reported in the returned ``detail`` and no turn runs —
    the caller prints it and exits."""
    provider = LiveVoiceProvider(mic=mic, stt=stt, tts=tts)
    if not provider.mic.available():
        return {"turns": 0, "heard": "", "answer": "",
                "detail": f"microphone not available — {provider.mic.reason()}"}
    if not provider.stt.available():
        return {"turns": 0, "heard": "", "answer": "",
                "detail": "no local speech-to-text engine found — install "
                          "the whisper CLI (pip install openai-whisper) or "
                          "set KEEPWORD_VOSK_MODEL to a local Vosk model"}
    ran = 0
    heard = ""
    answer = ""
    while turns == 0 or ran < turns:
        result = listen_once(provider.mic, provider.stt,
                             max_seconds=max_seconds,
                             silence_seconds=silence_seconds)
        if not result.get("ok"):
            if "only silence" in result.get("detail", ""):
                continue  # nothing said yet — keep listening
            return {"turns": ran, "heard": heard, "answer": answer,
                    "detail": result.get("detail", "")}
        heard = result["text"]
        answer = ask_fn(heard)
        speak_result = provider.speak(answer)
        ran += 1
        if on_turn is not None:
            on_turn(heard, answer, speak_result)
    return {"turns": ran, "heard": heard, "answer": answer, "detail": "done"}
