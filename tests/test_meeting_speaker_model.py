"""The speaker model downloads once, ahead of the first meeting, on both platforms."""
from __future__ import annotations

import threading

import pytest

from whisperstream.meetings.diarizer_registry import DiarizerEngine
from whisperstream.meetings.speaker_model import SpeakerModelDownloads


class FakeDownload:
    """An engine whose ensure blocks until released and counts real downloads."""

    def __init__(self, *, present: bool = False, fail: int = 0) -> None:
        self.present = present
        self.fail = fail
        self.downloads = 0
        self.calls = 0
        self.started = threading.Event()
        self.release = threading.Event()
        self.release.set()
        self.cancel_seen: list[threading.Event | None] = []

    def engine(self, *, probe: bool = True) -> DiarizerEngine:
        return DiarizerEngine(
            id="nemotron3", available=lambda: True, ensure=self.ensure,
            make=lambda: None, models_present=(lambda: self.present) if probe else None,
        )

    def ensure(self, progress_callback=None, cancel_event=None):
        self.calls += 1
        self.cancel_seen.append(cancel_event)
        if not self.present:
            self.started.set()
            self.release.wait(5)
            if self.fail:
                self.fail -= 1
                raise RuntimeError("offline")
            self.downloads += 1
            self.present = True
        return "options"


def test_prefetch_downloads_once_and_reports_state():
    fake = FakeDownload()
    fake.release.clear()
    downloads = SpeakerModelDownloads()
    engine = fake.engine()
    assert downloads.state(engine) == "missing"
    assert downloads.prefetch(engine) is True
    assert fake.started.wait(5)
    assert downloads.state(engine) == "downloading"
    assert downloads.prefetch(engine) is False  # already running
    fake.release.set()
    assert downloads.wait(engine, 5)
    assert downloads.state(engine) == "ready"
    assert fake.downloads == 1
    assert downloads.prefetch(engine) is False  # present


def test_a_meeting_waits_on_the_running_prefetch_instead_of_downloading_again():
    fake = FakeDownload()
    fake.release.clear()
    downloads = SpeakerModelDownloads()
    engine = fake.engine()
    downloads.prefetch(engine)
    assert fake.started.wait(5)
    result: list[object] = []
    waiter = threading.Thread(target=lambda: result.append(downloads.ensure(engine)))
    waiter.start()
    waiter.join(0.2)
    assert waiter.is_alive()  # blocked behind the prefetch
    fake.release.set()
    waiter.join(5)
    assert result == ["options"]
    assert fake.downloads == 1


def test_a_failed_prefetch_is_not_repeated_but_a_meeting_retries():
    fake = FakeDownload(fail=1)
    downloads = SpeakerModelDownloads()
    engine = fake.engine()
    downloads.prefetch(engine)
    assert downloads.wait(engine, 5)
    assert downloads.state(engine) == "missing"
    assert downloads.prefetch(engine) is False  # no retry loop on config saves
    assert downloads.ensure(engine) == "options"  # the meeting's own attempt
    assert fake.downloads == 1


def test_a_failed_meeting_ensure_raises_to_its_caller():
    downloads = SpeakerModelDownloads()
    with pytest.raises(RuntimeError):
        downloads.ensure(FakeDownload(fail=1).engine())


def test_an_engine_without_a_presence_probe_is_never_prefetched():
    fake = FakeDownload()
    downloads = SpeakerModelDownloads()
    engine = fake.engine(probe=False)
    assert downloads.prefetch(engine) is False
    assert downloads.state(engine) == "ready"
    assert fake.calls == 0


def test_close_cancels_the_prefetch_only():
    fake = FakeDownload()
    downloads = SpeakerModelDownloads()
    engine = fake.engine()
    downloads.prefetch(engine)
    assert downloads.wait(engine, 5)
    prefetch_cancel = fake.cancel_seen[0]
    assert isinstance(prefetch_cancel, threading.Event) and not prefetch_cancel.is_set()
    downloads.close()
    assert prefetch_cancel.is_set()
    assert downloads.prefetch(FakeDownload().engine()) is False  # closed


def test_both_platform_engines_can_say_whether_the_model_is_present():
    from whisperstream.meetings import diarizer_nemotron_mac, diarizer_nemotron_windows

    assert diarizer_nemotron_mac.engine().models_present is diarizer_nemotron_mac.models_present
    assert diarizer_nemotron_windows.nemotron_engine().models_present is diarizer_nemotron_windows.models_present


class _Controller:
    def __init__(self, error: Exception | None = None) -> None:
        self.calls = 0
        self.error = error

    def prefetch_speaker_model(self) -> bool:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return True


def test_the_server_syncs_the_prefetch_at_startup_and_after_config_saves():
    from fastapi.testclient import TestClient

    from tests._platform_test_support import _make_server
    from whisperstream.config_manager import WhisperstreamConfig

    server = _make_server(config=WhisperstreamConfig())
    controller = _Controller()
    server._app.meeting_controller = controller
    with TestClient(server.fastapi):
        assert controller.calls == 1  # startup
        server._publish_config_change(server._app.config, False, False)
        assert controller.calls == 2
    server._app.meeting_controller = _Controller(error=RuntimeError("boom"))
    server._sync_speaker_model_prefetch()  # never raises into the save
