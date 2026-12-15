"""Cohere Transcribe 2: routing, config migration, parent and worker contracts."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from tests._final_stt_support import _FakeSupervisor
from whisperstream import cohere2_onnx
from whisperstream import language_routing as lr
from whisperstream.cohere2_manager import Cohere2Manager
from whisperstream.cohere2_onnx import Cohere2Recognizer, Vocabulary, loop_cut, token_budget
from whisperstream.config_manager import WhisperstreamConfig, _new_install_config
from whisperstream.model_downloader import (
    COHERE_TRANSCRIBE_2_FILES,
    DOWNLOAD_REGISTRY,
    ModelId,
)
from whisperstream.stt_worker_protocol import ValidatedRequest

NANO = lr.COHERE2_NANO_ARTIFACT
LARGE = lr.COHERE2_ARTIFACT
T1 = lr.COHERE_T1_ARTIFACT


# ----------------------------------------------------------------- routing


@pytest.mark.parametrize("language", sorted(lr.COHERE_LANGUAGES))
def test_lineup_two_recommends_nano_for_every_cohere_language(language):
    assert lr.recommended_artifact(language, lr.LINEUP_COHERE2) == NANO


@pytest.mark.parametrize(
    "language,expected",
    [("en", lr.PARAKEET_V2_MODEL), ("de", lr.PARAKEET_V3_MODEL), ("ja", lr.QWEN_ARTIFACT),
     ("ru", lr.PARAKEET_V3_MODEL), (None, lr.PARAKEET_V3_MODEL)],
)
def test_lineup_one_is_frozen(language, expected):
    assert lr.recommended_artifact(language) == expected
    assert lr.recommended_artifact(language, lr.LINEUP_LEGACY) == expected


@pytest.mark.parametrize("language", ["ru", "uk", "th", "hi", None])
def test_lineup_two_keeps_parakeet_or_qwen_outside_nano_languages(language):
    assert lr.recommended_artifact(language, lr.LINEUP_COHERE2) == lr.recommended_artifact(language)


@pytest.mark.parametrize("value,expected", [(None, T1), ("", T1), ("bogus", T1),
                                            (NANO, NANO), (LARGE.upper(), LARGE), (T1, T1)])
def test_missing_or_unknown_cohere_model_keeps_transcribe_1(value, expected):
    assert lr.normalize_cohere_model(value) == expected
    assert lr.configured_artifact("cohere", None, value) == expected


def test_manual_cohere_pin_is_exact_and_retained():
    selection = lr.normalize_stt_selection(
        language="fr", selection_mode="manual", selection_mode_present=True,
        stt_backend="cohere", parakeet_model=None, qwen_force_language=False,
        cohere_model=LARGE, lineup=lr.LINEUP_COHERE2,
    )
    assert (selection.mode, selection.backend, selection.artifact) == ("manual", "cohere", LARGE)
    assert selection.cohere_model == LARGE


def test_manual_cohere_pin_in_unsupported_language_falls_back_and_remembers_model():
    selection = lr.normalize_stt_selection(
        language="ru", selection_mode="manual", selection_mode_present=True,
        stt_backend="cohere", parakeet_model=None, qwen_force_language=False,
        cohere_model=LARGE, lineup=lr.LINEUP_COHERE2,
    )
    assert selection.artifact == lr.PARAKEET_V3_MODEL
    assert selection.cohere_model == LARGE


def test_every_cohere_artifact_is_registered_under_the_cohere_backend():
    for artifact in lr.COHERE_ARTIFACTS:
        assert DOWNLOAD_REGISTRY[ModelId(artifact)].backend == "cohere"
        assert lr.backend_for_artifact(artifact) == "cohere"


# --------------------------------------------------------- config migration


def _upgrade(**data):
    with patch("whisperstream.config_manager.get_local_llm_dir", return_value=Path(os.devnull)):
        return WhisperstreamConfig.from_dict(data)


def test_new_install_starts_on_lineup_two_and_nano():
    config = _new_install_config()
    assert config.stt_automatic_lineup == lr.LINEUP_COHERE2
    assert config.cohere_model == NANO
    assert config.cohere_transcript_mode == "clean"


def test_upgraded_automatic_english_user_keeps_parakeet_v2():
    config = _upgrade(language="en", stt_model_selection_mode="automatic",
                      stt_backend="parakeet", parakeet_model=lr.PARAKEET_V2_MODEL)
    assert config.stt_automatic_lineup == lr.LINEUP_LEGACY
    assert (config.stt_backend, config.parakeet_model) == ("parakeet", lr.PARAKEET_V2_MODEL)


def test_upgraded_transcribe_1_user_keeps_transcribe_1():
    config = _upgrade(language="de", stt_model_selection_mode="manual", stt_backend="cohere")
    assert (config.stt_backend, config.cohere_model) == ("cohere", T1)


def test_saved_lineup_two_automatic_english_selects_nano():
    config = _upgrade(language="en", stt_model_selection_mode="automatic",
                      stt_automatic_lineup=2, stt_backend="parakeet")
    assert (config.stt_backend, config.cohere_model) == ("cohere", NANO)


@pytest.mark.parametrize("bad", [0, 3, "2", True, None])
def test_invalid_lineup_loads_as_legacy(bad):
    assert _upgrade(language="en", stt_automatic_lineup=bad).stt_automatic_lineup == lr.LINEUP_LEGACY


def test_unknown_transcript_mode_loads_as_clean():
    assert _upgrade(cohere_transcript_mode="loud").cohere_transcript_mode == "clean"
    assert _upgrade(cohere_transcript_mode="Verbatim").cohere_transcript_mode == "verbatim"


# --------------------------------------------------------------- factory


def _factory_config(**fields):
    config = WhisperstreamConfig()
    for name, value in fields.items():
        setattr(config, name, value)
    return config


@pytest.mark.parametrize("artifact", [NANO, LARGE])
def test_factory_builds_cohere2_manager_for_transcribe_2(artifact):
    from whisperstream import stt_factory

    config = _factory_config(language="en", stt_model_selection_mode="manual",
                             stt_backend="cohere", cohere_model=artifact,
                             cohere_transcript_mode="verbatim")
    with patch("whisperstream.stt_factory.sys.platform", "win32"), \
            patch("whisperstream.stt_factory.is_present", return_value=True), \
            patch("whisperstream.cohere2_manager.Cohere2Manager") as manager, \
            patch("whisperstream.stt_factory.CohereManager") as t1:
        stt_factory.make_stt_manager(config, logger=MagicMock(), config_manager=MagicMock())
    t1.assert_not_called()
    kwargs = manager.call_args.kwargs
    assert kwargs["model_name"] == artifact
    assert kwargs["transcript_mode"] == "verbatim"
    assert kwargs["language"] == "en"
    assert stt_factory.selected_model_id(config) == ModelId(artifact)


@pytest.mark.parametrize("artifact", [NANO, LARGE])
def test_mac_factory_builds_fluidaudio_manager_for_transcribe_2(artifact):
    from whisperstream import stt_factory

    config = _factory_config(language="fr", stt_model_selection_mode="manual",
                             stt_backend="cohere", cohere_model=artifact,
                             cohere_transcript_mode="clean")
    with patch("whisperstream.stt_factory.sys.platform", "darwin"), \
            patch("whisperstream.macos_stt_manager.macos_native_model_present", return_value=True), \
            patch("whisperstream.stt_factory.is_present", side_effect=AssertionError("no ONNX on Mac")), \
            patch("whisperstream.macos_stt_manager.MacosCohere2Manager") as manager, \
            patch("whisperstream.cohere2_manager.Cohere2Manager") as onnx:
        stt_factory.make_stt_manager(config, logger=MagicMock(), config_manager=MagicMock())
    onnx.assert_not_called()
    kwargs = manager.call_args.kwargs
    assert kwargs["model_name"] == artifact
    assert kwargs["transcript_mode"] == "clean"
    assert kwargs["language"] == "fr"


def test_mac_factory_reports_missing_coreml_assets():
    from whisperstream import stt_factory
    from whisperstream.parakeet_manager import ModelNotPreparedError

    config = _factory_config(language="en", stt_model_selection_mode="manual",
                             stt_backend="cohere", cohere_model=NANO)
    with patch("whisperstream.stt_factory.sys.platform", "darwin"), \
            patch("whisperstream.macos_stt_manager.macos_native_model_present", return_value=False), \
            pytest.raises(ModelNotPreparedError):
        stt_factory.make_stt_manager(config, logger=MagicMock(), config_manager=MagicMock())


def test_mac_transcribe_2_load_body_carries_no_path_or_threads(tmp_path):
    from whisperstream.macos_stt_manager import MacosCohere2Manager

    with patch("whisperstream.macos_stt_manager.SttWorkerSupervisor") as supervisor, \
            patch.object(MacosCohere2Manager, "_load_model_unlocked"):
        manager = MacosCohere2Manager(
            model_name=NANO, transcript_mode="verbatim", language="ja", logger=MagicMock(),
            worker_path=tmp_path / "worker", worker_environment={"HOME": str(tmp_path)}, timeout=0,
        )
    assert supervisor.call_args.kwargs["backend"] == "cohere2"
    assert supervisor.call_args.kwargs["command"] == (str(tmp_path / "worker"),)
    assert manager._load_body() == {
        "model_name": NANO, "transcript_mode": "verbatim", "forced_language": "ja",
    }


def test_factory_keeps_sherpa_manager_for_transcribe_1():
    from whisperstream import stt_factory

    config = _factory_config(language="en", stt_model_selection_mode="manual",
                             stt_backend="cohere", cohere_model=T1)
    with patch("whisperstream.stt_factory.is_present", return_value=True), \
            patch("whisperstream.cohere2_manager.Cohere2Manager") as manager, \
            patch("whisperstream.stt_factory.CohereManager") as t1:
        stt_factory.make_stt_manager(config, logger=MagicMock(), config_manager=MagicMock())
    manager.assert_not_called()
    assert t1.call_args.kwargs["model_name"] == T1


def test_status_reports_the_configured_cohere_artifact():
    from whisperstream import stt_factory

    config = _factory_config(language="en", stt_model_selection_mode="manual",
                             stt_backend="cohere", cohere_model=NANO)
    present = {ModelId(NANO)}
    # Nano is a native FluidAudio asset on Mac; patch both presence checks so
    # the result never depends on the host's real model folders.
    with patch("whisperstream.stt_factory.is_present", side_effect=lambda mid: mid in present), \
            patch("whisperstream.macos_stt_manager.macos_native_model_present",
                  side_effect=lambda mid: ModelId(getattr(mid, "value", mid)) in present):
        status = stt_factory.stt_model_status(config, MagicMock())
    assert status["cohere"] == {"downloaded": True, "active": True}


# ------------------------------------------------------------- parent


def _manager(root, *, model=NANO, mode="clean"):
    supervisor = _FakeSupervisor()
    manager = Cohere2Manager(model_name=model, transcript_mode=mode, model_dir=root,
                             language="en", logger=MagicMock(), timeout=0,
                             _supervisor=supervisor)
    return manager, supervisor


def test_parent_load_body_carries_artifact_and_mode(tmp_path):
    manager, supervisor = _manager(tmp_path, model=LARGE, mode="verbatim")
    try:
        assert supervisor.load_calls[0]["model_name"] == LARGE
        assert supervisor.load_calls[0]["transcript_mode"] == "verbatim"
        assert supervisor.load_calls[0]["forced_language"] == "en"
        assert manager.engine_id == "cohere2"
    finally:
        manager.shutdown()


def test_transcript_mode_change_reloads_lazily(tmp_path):
    manager, supervisor = _manager(tmp_path)
    try:
        manager.set_transcript_mode("verbatim")
        assert supervisor.stop_calls == 1
        manager.ensure_loaded()
        assert supervisor.load_calls[-1]["transcript_mode"] == "verbatim"
        manager.set_transcript_mode("verbatim")
        assert supervisor.stop_calls == 1
    finally:
        manager.shutdown()


def test_parent_rejects_transcribe_1_artifact(tmp_path):
    with pytest.raises(ValueError):
        _manager(tmp_path, model=T1)


# ------------------------------------------------------------- decoding helpers


def test_token_budget_scales_with_audio_and_caps():
    assert token_budget(0) == 32
    assert token_budget(16_000 * 10) == 32 + 120
    assert token_budget(16_000 * 600) == 448


FOUR_SECONDS = 16_000 * 4


PATTERN_16 = list(range(100, 116))


@pytest.mark.parametrize(
    "tokens",
    [
        [5] * 63,  # a one-token block needs 64 copies
        [1, 2] * 31,  # a two-token block needs 32
        [3] + list(range(10, 18)) * 7,  # an 8-token block needs 8
        [1, 2, 3] * 3,
        [],
    ],
)
def test_loop_cut_keeps_repeats_short_of_the_stop_bar(tokens):
    assert loop_cut(tokens, capped=False) is None


def test_loop_cut_stops_at_the_first_prefix_that_loops_and_keeps_one_copy():
    assert loop_cut([9] + [4] * 64, capped=False) == 2
    assert loop_cut([9] + [4] * 300 + [7, 8], capped=False) == 2  # later tokens never decoded
    assert loop_cut([9] + [1, 2] * 32, capped=False) == 3
    assert loop_cut([9] + PATTERN_16 * 8, capped=False) == 17
    assert loop_cut([9] + list(range(200, 248)) * 4, capped=False) == 49  # long blocks need 4


def test_loop_cut_needs_less_at_a_budget_stop():
    tokens = [9] + PATTERN_16 * 3  # three copies spanning 48 tokens
    assert loop_cut(tokens, capped=False) is None
    assert loop_cut(tokens, capped=True) == 17
    assert loop_cut([9] + [1, 2, 3, 4] * 7, capped=True) is None  # spans under 32 tokens


@pytest.mark.parametrize("cut", [1, 9, 15])
def test_loop_cut_drops_a_copy_the_budget_cut_short(cut):
    # One whole copy stays at a budget stop, not a copy plus the fragment.
    assert loop_cut([9] + PATTERN_16 * 3 + PATTERN_16[:cut], capped=True) == 17


def test_every_session_avoids_int8_overflow_on_cpus_without_vnni(tmp_path, monkeypatch):
    """Without this option Transcribe 2 returns a word or two on those CPUs."""
    import onnxruntime as ort

    for name in cohere2_onnx.REQUIRED_FILES:
        (tmp_path / name).write_bytes(b"")
    (tmp_path / "tokens.txt").write_text("<|endoftext|> 0\n", encoding="utf-8")
    seen = {}

    def session(path, options, providers):
        seen[Path(path).name] = options.get_session_config_entry("session.x64quantprecision")
        fake = MagicMock()
        fake.get_inputs.return_value = [MagicMock(shape=[1, 1, 1, 0, 1]) for _ in range(6)]
        return fake

    monkeypatch.setattr(ort, "InferenceSession", session)
    Cohere2Recognizer(tmp_path, threads=1)

    for name in ("preprocessor.onnx", "encoder.int8.onnx", "decoder.int8.onnx"):
        assert seen[name] == "1"


def test_onnxruntime_stays_below_the_version_that_slows_vnni_cpus():
    """From 1.25 the option above also slows CPUs with VNNI. See pyproject.toml."""
    import onnxruntime as ort

    assert tuple(int(part) for part in ort.__version__.split(".")[:2]) < (1, 25)


def _scripted_recognizer(tmp_path, script):
    """A recognizer whose decoder emits ``script`` (piece names), one per step."""
    pieces = ["<unk>", "<|endoftext|>", "▁yes", ",", "▁no", "▁four", "▁done",
              "▁", "<|startofcontext|>", "<|startoftranscript|>", "<|pnc|>",
              "<|clean|>", "<|verbatim|>", "<|en|>"]
    path = tmp_path / "tokens.txt"
    path.write_text("".join(f"{p} {i}\n" for i, p in enumerate(pieces)), encoding="utf-8")
    recognizer = object.__new__(Cohere2Recognizer)
    recognizer.vocab = Vocabulary(path)
    recognizer._eot = recognizer.vocab.id("<|endoftext|>")
    recognizer._empty_kv = np.zeros((1, 1, 1, 0, 1), dtype=np.float32)
    ids = [pieces.index(piece) for piece in script]
    calls = []

    class _Decoder:
        def run(self, _outputs, feeds):
            step = len(calls)
            calls.append(step)
            logits = np.zeros((1, len(pieces)), dtype=np.float32)
            logits[0, ids[min(step, len(ids) - 1)]] = 1.0
            return logits, feeds["past_k"], feeds["past_v"]

    recognizer._dec = _Decoder()
    return recognizer, ids, calls


def _decode(recognizer, samples):
    encoded = {"cross_k": None, "cross_v": None, "cross_bias": None}
    return recognizer._decode_tokens(encoded, recognizer.vocab.prompt("clean", "en"), samples)


def test_decode_keeps_a_finished_transcript_short_of_the_stop_bar(tmp_path):
    script = ["▁yes"] + ["▁four"] * 30 + ["▁no", ","] * 6 + ["▁done", "<|endoftext|>"]
    recognizer, ids, _ = _scripted_recognizer(tmp_path, script)
    assert _decode(recognizer, FOUR_SECONDS) == ids[:-1]


def test_decode_stops_a_loop_before_the_budget(tmp_path):
    recognizer, ids, calls = _scripted_recognizer(tmp_path, ["▁yes", "▁four"])  # "four" forever
    assert _decode(recognizer, 16_000 * 20) == ids  # the prefix plus one occurrence
    assert len(calls) == 1 + 64  # stopped at the 64th copy, far under the budget
    assert token_budget(16_000 * 20) > 200


def test_decode_trims_a_repeating_tail_at_the_budget(tmp_path):
    # 56 tokens for 2 s: "yes" then "no ," 27 times and one more "no". Too few
    # copies to stop early; at the budget the repeating tail is trimmed to
    # one whole copy.
    script = ["▁yes"] + ["▁no", ","] * 40
    recognizer, ids, calls = _scripted_recognizer(tmp_path, script)
    assert token_budget(16_000 * 2) % 2 == 0  # the cap lands mid-copy
    assert _decode(recognizer, 16_000 * 2) == ids[:3]  # "yes no ,"
    assert len(calls) == token_budget(16_000 * 2)


def test_too_short_audio_returns_empty_without_running_the_model(tmp_path):
    recognizer, _, _ = _scripted_recognizer(tmp_path, ["▁yes"])
    recognizer._pre = None  # any call would fail
    assert recognizer.transcribe(np.zeros(319, dtype=np.float32), language="en", mode="clean") == ""


def test_vocabulary_decodes_byte_fallback_and_drops_specials(tmp_path):
    path = tmp_path / "tokens.txt"
    pieces = ["<unk>", "<|endoftext|>", "▁caf", "<0xC3>", "<0xA9>", "▁ok",
              "▁", "<|startofcontext|>", "<|startoftranscript|>", "<|pnc|>",
              "<|clean|>", "<|verbatim|>", "<|en|>", "<|unklang|>"]
    path.write_text("".join(f"{p} {i}\n" for i, p in enumerate(pieces)), encoding="utf-8")
    vocab = Vocabulary(path)
    assert vocab.decode([2, 3, 4, 5, 1]) == "café ok"
    assert vocab.prompt("clean", "en") == [6, 7, 8, 9, 10, 12]
    assert vocab.prompt("verbatim", None) == [6, 7, 8, 9, 11, 13]
    with pytest.raises(ValueError):
        vocab.prompt("loud", "en")


# --------------------------------------------------------------- worker


def _request(operation, body):
    return ValidatedRequest(request_id="c2", operation=operation, backend="cohere2", body=body)


def test_worker_never_imports_sherpa(monkeypatch):
    monkeypatch.delitem(sys.modules, "whisperstream.stt_worker_cohere2", raising=False)
    monkeypatch.setitem(sys.modules, "sherpa_onnx", None)  # any import now fails
    import importlib

    module = importlib.import_module("whisperstream.stt_worker_cohere2")
    assert module.Cohere2WorkerRuntime.engine_id == "cohere2"


def test_worker_load_validation_and_capabilities(tmp_path):
    from whisperstream.stt_worker_cohere2 import Cohere2WorkerRuntime
    from whisperstream.stt_worker_protocol import SttWorkerValidationError

    runtime = Cohere2WorkerRuntime()
    hello, _ = runtime.dispatch(_request("hello", {"supported_versions": [1]}), b"")
    assert hello["engine_id"] == "cohere2"
    for body in (
        {"model_name": T1, "model_dir": str(tmp_path), "transcript_mode": "clean", "forced_language": "en"},
        {"model_name": NANO, "model_dir": str(tmp_path), "transcript_mode": "loud", "forced_language": "en"},
        {"model_name": NANO, "model_dir": str(tmp_path), "transcript_mode": "clean", "forced_language": "ru"},
    ):
        with pytest.raises((SttWorkerValidationError, ValueError)):
            runtime.dispatch(_request("load", body), b"")


def test_worker_capabilities_match_parent():
    from whisperstream.supervised_stt_manager import _capabilities_body
    from whisperstream.stt_worker_cohere2 import Cohere2WorkerRuntime

    assert _capabilities_body(Cohere2Manager.capabilities) == Cohere2WorkerRuntime.capabilities


def test_worker_reports_missing_files_as_not_prepared(tmp_path):
    from whisperstream.stt_errors import ModelNotPreparedError
    from whisperstream.stt_worker_cohere2 import Cohere2WorkerRuntime

    with pytest.raises(ModelNotPreparedError):
        Cohere2WorkerRuntime().dispatch(_request("load", {
            "model_name": NANO, "model_dir": str(tmp_path), "transcript_mode": "clean",
            "forced_language": "en", "threads": None,
        }), b"")


def test_registry_files_match_worker_requirements():
    from whisperstream.cohere2_onnx import REQUIRED_FILES

    assert set(REQUIRED_FILES) <= set(COHERE_TRANSCRIBE_2_FILES)
    assert set(REQUIRED_FILES) <= set(DOWNLOAD_REGISTRY[ModelId(LARGE)].files)


def test_unpublished_artifact_reports_not_yet_available(tmp_path, monkeypatch):
    from whisperstream import model_downloader as d

    monkeypatch.delitem(d.MODEL_SOURCES, NANO, raising=False)
    with pytest.raises(ValueError, match="not available to download yet"):
        d.download(ModelId(NANO), tmp_path)


# ------------------------------------------------- real export (opt-in)

_REAL_DIR = os.environ.get("WHISPERSTREAM_COHERE2_NANO_DIR")


@pytest.mark.skipif(not _REAL_DIR, reason="set WHISPERSTREAM_COHERE2_NANO_DIR to an exported Nano folder")
def test_production_worker_transcribes_a_fixture_end_to_end():
    from tests._speech_fixture import SPEECH_TEXT, speech_audio

    audio, sample_rate = speech_audio()
    assert sample_rate == 16_000
    manager = Cohere2Manager(model_name=NANO, model_dir=Path(_REAL_DIR), language="en",
                             logger=MagicMock(), timeout=0)
    try:
        assert manager.worker_pid not in (None, os.getpid())
        text = manager.transcribe_chunk(audio)
        expected = SPEECH_TEXT.read_text(encoding="utf-8").split()
        assert len(text.split()) >= len(expected) // 2
        manager.try_transcribe_preview(audio[: 16_000 * 4])
    finally:
        manager.shutdown()


# ------------------------------------------------------- language detection


def test_new_installs_follow_the_detection_default():
    assert _new_install_config().cohere_detect_language is lr.NEW_INSTALLS_DETECT_LANGUAGE


def test_detection_loads_off_unless_saved_true():
    assert _upgrade(language="fr").cohere_detect_language is False
    assert _upgrade(language="fr", cohere_detect_language=False).cohere_detect_language is False
    assert _upgrade(language="fr", cohere_detect_language="yes").cohere_detect_language is False
    assert _upgrade(language="fr", cohere_detect_language=True).cohere_detect_language is True


def _detect_config(artifact=NANO, **fields):
    return _factory_config(language="fr", stt_model_selection_mode="manual",
                           stt_backend="cohere", cohere_model=artifact,
                           cohere_detect_language=True, **fields)


@pytest.mark.parametrize("artifact,expected", [(NANO, "auto"), (LARGE, "auto"), (T1, "fr")])
def test_detection_applies_only_to_transcribe_2(artifact, expected):
    from whisperstream import stt_factory

    config = _detect_config(artifact)
    with patch("whisperstream.stt_factory.sys.platform", "win32"), \
            patch.object(lr, "DETECT_LANGUAGE_PLATFORMS", frozenset({"win32"})):
        assert stt_factory.stt_decode_language(config) == expected
        assert stt_factory.stt_decode_language(config, ModelId(artifact)) == expected
        config.cohere_detect_language = False
        assert stt_factory.stt_decode_language(config) == "fr"


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_platform_without_a_detection_runtime_keeps_the_set_language(platform):
    from whisperstream import stt_factory

    with patch("whisperstream.stt_factory.sys.platform", platform), \
            patch.object(lr, "DETECT_LANGUAGE_PLATFORMS", frozenset()):
        assert stt_factory.stt_decode_language(_detect_config()) == "fr"


def test_factory_starts_transcribe_2_with_detection():
    from whisperstream import stt_factory

    with patch("whisperstream.stt_factory.sys.platform", "win32"), \
            patch.object(lr, "DETECT_LANGUAGE_PLATFORMS", frozenset({"win32"})), \
            patch("whisperstream.stt_factory.is_present", return_value=True), \
            patch("whisperstream.cohere2_manager.Cohere2Manager") as manager:
        stt_factory.make_stt_manager(_detect_config(), logger=MagicMock(), config_manager=MagicMock())
    assert manager.call_args.kwargs["language"] == "auto"


def test_transcribe_2_accepts_detection_and_transcribe_1_does_not():
    from whisperstream.cohere2_manager import validated_cohere2_language
    from whisperstream.cohere_manager import validated_cohere_language

    assert validated_cohere2_language(" AUTO ") == "auto"
    assert validated_cohere2_language("fr") == "fr"
    with pytest.raises(ValueError):
        validated_cohere2_language("xx")
    with pytest.raises(ValueError):
        validated_cohere_language("auto")


def test_windows_is_a_detection_platform():
    assert "win32" in lr.DETECT_LANGUAGE_PLATFORMS


@pytest.mark.parametrize("language,expected", [("auto", None), ("de", "de")])
def test_worker_decodes_detection_with_unklang(language, expected):
    from whisperstream.stt_worker_cohere2 import Cohere2WorkerRuntime

    runtime = Cohere2WorkerRuntime()
    runtime._recognizer = MagicMock()
    runtime._recognizer.transcribe_timed.return_value = ("", None)
    runtime._decode(np.zeros(160, dtype=np.float32), sample_rate=16_000, language=language, align=True)
    assert runtime._recognizer.transcribe_timed.call_args.kwargs["language"] == expected


def test_worker_accepts_detection_as_its_load_language(tmp_path):
    from whisperstream.stt_worker_cohere2 import Cohere2WorkerRuntime

    runtime = Cohere2WorkerRuntime()
    runtime._apply_load_body({"model_name": NANO, "model_dir": str(tmp_path), "threads": None,
                              "transcript_mode": "clean", "forced_language": "auto"})
    assert runtime._language == "auto"


def test_detection_starts_on_for_new_installs_and_for_no_chosen_language():
    assert lr.NEW_INSTALLS_DETECT_LANGUAGE is True
    assert _new_install_config().cohere_detect_language is True
    assert _upgrade().cohere_detect_language is True
    assert _upgrade(cohere_detect_language=False).cohere_detect_language is False


def test_loaded_transcribe_1_never_receives_detection(monkeypatch):
    # During a swap to Transcribe 2 with detection on, Transcribe 1 may still
    # be loaded: callers pass the loaded artifact and get the set language.
    from whisperstream import stt_factory

    monkeypatch.setattr(lr, "DETECT_LANGUAGE_PLATFORMS", frozenset({sys.platform}))
    config = _detect_config()
    assert stt_factory.stt_decode_language(config) == "auto"
    assert stt_factory.stt_decode_language(config, stt_factory.COHERE_MODEL_NAME) == "fr"


# ------------------------------------------- Mac language detection (FluidAudio)


def _mac_cohere2(tmp_path, language):
    from whisperstream.macos_stt_manager import MacosCohere2Manager

    with patch("whisperstream.macos_stt_manager.SttWorkerSupervisor") as supervisor, \
            patch.object(MacosCohere2Manager, "_load_model_unlocked"):
        manager = MacosCohere2Manager(
            model_name=NANO, language=language, logger=MagicMock(),
            worker_path=tmp_path / "worker", worker_environment={"HOME": str(tmp_path)}, timeout=0,
        )
    return manager, supervisor.return_value


def test_mac_is_a_detection_platform():
    assert "darwin" in lr.DETECT_LANGUAGE_PLATFORMS


def test_mac_factory_starts_transcribe_2_with_detection():
    from whisperstream import stt_factory

    with patch("whisperstream.stt_factory.sys.platform", "darwin"), \
            patch("whisperstream.macos_stt_manager.macos_native_model_present", return_value=True), \
            patch("whisperstream.macos_stt_manager.MacosCohere2Manager") as manager:
        stt_factory.make_stt_manager(_detect_config(), logger=MagicMock(), config_manager=MagicMock())
    assert manager.call_args.kwargs["language"] == "auto"


def test_mac_detection_sends_no_language_to_the_worker(tmp_path):
    manager, supervisor = _mac_cohere2(tmp_path, "auto")
    assert manager._load_body()["forced_language"] is None
    # A per-call detection override is null; a profile language still forces.
    assert manager._language_body("auto") == {"language_override": None}
    assert manager._language_body("fr") == {"language_override": "fr"}
    assert manager._language_body(None) == {}
    manager._loaded = True
    manager.set_language_hint("de")
    supervisor.set_language_hint.assert_called_with("de")
    assert manager._load_body()["forced_language"] == "de"
    manager.set_language_hint("auto")
    supervisor.set_language_hint.assert_called_with(None)
    assert manager._load_body()["forced_language"] is None
    with pytest.raises(ValueError):
        manager.set_language_hint("xx")


def test_mac_set_language_still_reaches_the_worker(tmp_path):
    manager, _ = _mac_cohere2(tmp_path, "ja")
    assert manager._load_body()["forced_language"] == "ja"
    assert manager._language_body("ja") == {"language_override": "ja"}
