"""
Voice messages to a remote session, transcribed on its instance
(`channel.voice`, off by default).

The audio never goes to another service: faster-whisper (CTranslate2's
Whisper, MIT) runs on the instance's CPU with the multilingual `base`
model, installed with the instance at its first boot (remote.py's bootstrap)
and loaded from there with no download afterwards. The text is shown back on
the mobile device, and reaches the agent only when the user confirms it (/y): a
misheard instruction is worse than none.

Only the paired account's voice messages are fetched (channel.py), at most
MAX_AUDIO_SECONDS long; the audio is decoded on the instance's host, never in
the container.
"""

import tempfile
from pathlib import Path
from typing import Any, Optional

# Pinned: what the bootstrap installs, and the model it downloads once.
PACKAGE = "faster-whisper==1.1.1"
# faster-whisper imports it without declaring it; and PyAV 14 dropped an argument it passes.
REQUESTS = "requests>=2.31,<3"
AV = "av>=11,<14"
MODEL = "base"
MODEL_DIR = "/opt/cactus/whisper"
MAX_TEXT_CHARS = 2000

_model: Any = None


def bootstrap_lines() -> list[str]:
    """
    What the instance's first boot runs, as root, when the session takes
    voice messages. Not fatal: without it the session works, and says that
    a voice message cannot be transcribed.
    """
    install = (f"/opt/cactus/venv/bin/pip install -q '{PACKAGE}' '{REQUESTS}' '{AV}' && "
               f"/opt/cactus/venv/bin/python -c \"from faster_whisper import WhisperModel; "
               f"WhisperModel('{MODEL}', device='cpu', compute_type='int8', download_root='{MODEL_DIR}')\" && "
               f"chmod -R a+rX {MODEL_DIR}")
    return [f"( {install} ) || echo 'cactus: the voice model was not installed' >&2"]


def transcribe(audio: bytes, model_dir: str = MODEL_DIR, language: Optional[str] = None) -> str:
    """The words in an audio file (OGG/Opus from Telegram, any format the decoder reads)."""
    global _model
    from faster_whisper import WhisperModel  # on the instance only

    if _model is None:
        _model = WhisperModel(MODEL, device="cpu", compute_type="int8", download_root=model_dir,
                              local_files_only=True)
    with tempfile.TemporaryDirectory(prefix="cactus-voice-") as tmp:
        path = Path(tmp) / "voice"
        path.write_bytes(audio)
        segments, _info = _model.transcribe(str(path), language=language, vad_filter=True)
        text = " ".join(segment.text.strip() for segment in segments).strip()
    return text[:MAX_TEXT_CHARS]
