"""Voice messages on the instance (transcribe.py), with faster-whisper faked; and channel.voice_languages."""

import sys
from types import SimpleNamespace

import pytest

from cactus import transcribe
from cactus.config import parse_channel


class FakeModel:
    """Whisper as transcribe.py uses it: a language guess, then a decoding per language, with its confidence."""

    def __init__(self, name, probabilities=(), scores=None, **kwargs):
        if name not in FakeModel.installed:
            raise RuntimeError(f"{name} is not installed")
        self.name, self.decoded = name, []
        self.probabilities = list(probabilities) or FakeModel.probabilities
        self.scores = scores or FakeModel.scores

    def detect_language(self, samples):
        return self.probabilities[0][0], self.probabilities[0][1], self.probabilities

    def transcribe(self, samples, language=None, vad_filter=False, initial_prompt=None):
        self.decoded.append((language, initial_prompt))
        segment = SimpleNamespace(text=f" said in {language} ", start=0.0, end=2.0,
                                  avg_logprob=self.scores.get(language, -0.5))
        return iter([segment]), SimpleNamespace(language=language or "it")

    installed = ("small",)
    probabilities = [("it", 0.6), ("en", 0.3), ("la", 0.1)]
    scores: dict = {}


@pytest.fixture
def whisper(monkeypatch):
    fake = SimpleNamespace(WhisperModel=FakeModel, decode_audio=lambda path: [0.0])
    monkeypatch.setitem(sys.modules, "faster_whisper", fake)
    monkeypatch.setattr(transcribe, "_model", None)
    monkeypatch.setattr(FakeModel, "installed", ("small",))
    monkeypatch.setattr(FakeModel, "probabilities", [("it", 0.6), ("en", 0.3), ("la", 0.1)])
    monkeypatch.setattr(FakeModel, "scores", {})
    return fake


class TestLanguages:
    def test_sure_among_the_users_languages_is_one(self):
        assert transcribe.candidates([("it", 0.93), ("en", 0.05), ("la", 0.02)], ["it", "en"]) == ["it"]

    def test_unsure_is_both_likeliest(self):
        # English with an Italian accent: Latin first among all, English and Italian close among the user's.
        assert transcribe.candidates([("la", 0.5), ("it", 0.3), ("en", 0.2)], ["en", "it"]) == ["it", "en"]

    def test_none_of_them_heard_is_the_first(self):
        assert transcribe.candidates([("ja", 1.0)], ["it", "en"]) == ["it"]

    def test_no_languages_is_the_models_guess(self, whisper):
        assert transcribe.transcribe(b"ogg") == "said in None"
        assert transcribe._model.decoded == [(None, None)]

    def test_one_language_is_not_guessed(self, whisper):
        assert transcribe.transcribe(b"ogg", languages=["en"]) == "said in en"
        assert transcribe._model.decoded == [("en", transcribe.PROMPTS["en"])]

    def test_when_unsure_the_surer_decoding_wins(self, whisper, monkeypatch):
        monkeypatch.setattr(FakeModel, "scores", {"it": -1.2, "en": -0.3})
        assert transcribe.transcribe(b"ogg", languages=["it", "en"]) == "said in en"
        assert [lang for lang, _ in transcribe._model.decoded] == ["it", "en"]

    def test_when_sure_one_decoding(self, whisper, monkeypatch):
        monkeypatch.setattr(FakeModel, "probabilities", [("it", 0.95), ("en", 0.04)])
        assert transcribe.transcribe(b"ogg", languages=["it", "en"]) == "said in it"
        assert len(transcribe._model.decoded) == 1


class TestModel:
    def test_an_instance_with_the_older_model_still_transcribes(self, whisper, monkeypatch):
        monkeypatch.setattr(FakeModel, "installed", ("base",))
        transcribe.transcribe(b"ogg")
        assert transcribe._model.name == "base"

    def test_no_model_says_so(self, whisper, monkeypatch):
        monkeypatch.setattr(FakeModel, "installed", ())
        with pytest.raises(RuntimeError, match="no voice model installed"):
            transcribe.transcribe(b"ogg")

    def test_the_first_boot_installs_the_model_used(self):
        assert f"WhisperModel('{transcribe.MODEL}'" in transcribe.bootstrap_lines()[0]


class TestConfig:
    @pytest.mark.parametrize("value,expected", [
        (None, []), ("", []), ("it, en", ["it", "en"]), (["IT", "en", "it"], ["it", "en"]), ("it en", ["it", "en"]),
    ])
    def test_voice_languages(self, value, expected):
        assert parse_channel({"voice": True, "voice_languages": value}).voice_languages == expected

    @pytest.mark.parametrize("value", ["italian", ["it", 3], {"it": 1}, "a, b, c, d, e, f".replace("a", "ab")])
    def test_bad_voice_languages(self, value):
        with pytest.raises(ValueError, match="voice_languages"):
            parse_channel({"voice_languages": value})
