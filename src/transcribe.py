"""
Voice messages to a remote session, transcribed on its instance
(`channel.voice`, off by default).

The audio never goes to another service: faster-whisper (CTranslate2's
Whisper, MIT) runs on the instance's CPU with the multilingual `small`
model, installed with the instance at its first boot (remote.py's bootstrap)
and loaded from there with no download afterwards. The text is shown back on
the mobile device, and reaches the agent only when the user confirms it (/y): a
misheard instruction is worse than none.

What made it mishear most was the language, not the words: Whisper guesses
it from the first seconds, and English spoken with an Italian accent was
taken for Italian (or Latin), then written as such, every word wrong. With
`channel.voice_languages` (the languages the user speaks) the guess is made
among those only; when it is not clear (one of them less than SURE ahead),
the message is transcribed in each of the two likeliest and the one the
model is surer of is kept: twice the time, only for such a message. `base`
was replaced by `small` for the words themselves (Italian: about half the
errors) at about three times the time, still under the message's length on
the instance's two CPUs. A short prompt in the language (an instruction to
a coding agent) leans the words and punctuation that way. What was measured,
on recorded speech (Italian, English by Italian speakers): docs/design/remote.md.

Only the paired account's voice messages are fetched (channel.py), at most
MAX_AUDIO_SECONDS long; the audio is decoded on the instance's host, never in
the container.
"""

import os
import tempfile
from pathlib import Path
from typing import Any, Optional, Sequence

# Pinned: what the bootstrap installs, and the model it downloads once.
PACKAGE = "faster-whisper==1.1.1"
# faster-whisper imports it without declaring it; and PyAV 14 dropped an argument it passes.
REQUESTS = "requests>=2.31,<3"
AV = "av>=11,<14"
MODEL = "small"
# What an instance installed before: a session continued on one transcribes with it, rather than not at all.
OLDER_MODELS = ("base",)
MODEL_DIR = "/opt/cactus/whisper"
MAX_TEXT_CHARS = 2000
# How far ahead (its share of the configured languages' probability) a language must be to be taken alone.
SURE = 0.9
# Said before the speech, in its language: leans the words and the punctuation towards an instruction.
PROMPTS = {
    "it": "Istruzioni per l'agente: modifica il codice, esegui i test, poi fai il commit.",
    "en": "Instructions for the agent: change the code, run the tests, then commit.",
}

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


def _load(model_dir: str) -> Any:
    from faster_whisper import WhisperModel  # on the instance only

    # One thread per CPU it may use: CTranslate2's default (4) on the instance's two made it twice as slow.
    try:
        threads = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):  # not Linux
        threads = os.cpu_count() or 1
    failure: Optional[Exception] = None
    for name in (MODEL, *OLDER_MODELS):
        try:
            return WhisperModel(name, device="cpu", compute_type="int8", cpu_threads=max(1, threads),
                                download_root=model_dir, local_files_only=True)
        except Exception as e:  # not installed on this instance: the next one
            failure = failure or e
    raise RuntimeError(f"no voice model installed ({failure})")


def candidates(probabilities: Sequence[tuple[str, float]], languages: Sequence[str]) -> list[str]:
    """
    The languages to transcribe in, from the model's guess: the likeliest of
    `languages` alone when it is SURE ahead of the others, else the two
    likeliest. No `languages`: the model's own guess (None).
    """
    allowed = [(lang, p) for lang, p in probabilities if lang in languages]
    if not allowed:
        return [languages[0]] if languages else []
    allowed.sort(key=lambda item: -item[1])
    total = sum(p for _, p in allowed) or 1.0
    if len(allowed) == 1 or allowed[0][1] / total >= SURE:
        return [allowed[0][0]]
    return [allowed[0][0], allowed[1][0]]


def _decode(model: Any, audio: Any, language: Optional[str]) -> tuple[str, float]:
    """The text in one language, and how sure the model was of it (its log-probability, by the segments' length)."""
    segments, _info = model.transcribe(audio, language=language, vad_filter=True,
                                       initial_prompt=PROMPTS.get(language or ""))
    found = list(segments)
    text = " ".join(segment.text.strip() for segment in found).strip()
    weight = sum(max(s.end - s.start, 0.1) for s in found)
    score = sum(s.avg_logprob * max(s.end - s.start, 0.1) for s in found) / weight if found else float("-inf")
    return text, score


def transcribe(audio: bytes, model_dir: str = MODEL_DIR, languages: Sequence[str] = ()) -> str:
    """
    The words in an audio file (OGG/Opus from Telegram, any format the
    decoder reads), in one of `languages` (channel.voice_languages; none:
    whichever the model hears).
    """
    global _model
    from faster_whisper import decode_audio  # on the instance only

    if _model is None:
        _model = _load(model_dir)
    with tempfile.TemporaryDirectory(prefix="cactus-voice-") as tmp:
        path = Path(tmp) / "voice"
        path.write_bytes(audio)
        samples = decode_audio(str(path))
    tried: list[Optional[str]] = [None]
    if len(languages) == 1:
        tried = [languages[0]]
    elif languages:
        _language, _probability, probabilities = _model.detect_language(samples)
        tried = list(candidates(probabilities, languages)) or [None]
    text, _score = max((_decode(_model, samples, language) for language in tried), key=lambda found: found[1])
    return text[:MAX_TEXT_CHARS]
