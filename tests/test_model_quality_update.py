"""Replacing an installed speech model with its corrected version."""
import copy
import hashlib
import threading
import time
from contextlib import contextmanager
from dataclasses import replace
from unittest.mock import MagicMock, patch

import httpx
import pytest

from tests.test_server_endpoints import _make_client
from whisperstream import config_manager, model_sources
from whisperstream import model_downloader as d
from whisperstream import model_quality_update as q
from whisperstream.main import SttActivationBusyError

NANO = d.ModelId.COHERE_TRANSCRIBE_2_NANO_INT8
LARGE = d.ModelId.COHERE_TRANSCRIBE_2_INT8
OLD = {"encoder.int8.onnx": b"old encoder with weights", "tokens.txt": b"tokens"}
NEW = {"encoder.int8.onnx": b"new encoder", "encoder.int8.onnx.data": b"new weights", "tokens.txt": b"tokens"}


def pins(payloads):
    return {name: {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()} for name, data in payloads.items()}


def write(directory, payloads):
    directory.mkdir(parents=True, exist_ok=True)
    for name, data in payloads.items():
        (directory / name).write_bytes(data)


def read(directory):
    return {path.name: path.read_bytes() for path in directory.iterdir()}


@pytest.fixture
def models(monkeypatch, tmp_path):
    """Both models have a small old version installed and a corrected one to fetch."""
    monkeypatch.setattr(config_manager, "get_models_root", lambda: tmp_path)
    monkeypatch.setattr(q, "RENAME_TIMEOUT_SECONDS", 0)
    for model in (NANO, LARGE):
        monkeypatch.setitem(d.SUPERSEDED_STT_FILES, model.value, pins(OLD))
        monkeypatch.setitem(d.MODEL_SOURCES, model.value, {"repo": "test/model", "revision": "a" * 40, "files": pins(NEW)})
        monkeypatch.setitem(d.DOWNLOAD_REGISTRY, model, replace(d.DOWNLOAD_REGISTRY[model], files=tuple(NEW)))
    write(d.model_dir(NANO), OLD)
    requests = []

    def handle(request):
        name = request.url.path.rsplit("/", 1)[1]
        requests.append(name)
        return httpx.Response(200, content=NEW[name])

    monkeypatch.setattr(d, "new_http_client", lambda: httpx.Client(transport=httpx.MockTransport(handle)))
    return requests


def prepare(model=NANO, **kwargs):
    return q.prepare_update(model, cancel_event=threading.Event(), **kwargs)


def test_shipped_pins_offer_nothing_until_they_move_past_the_faulty_version(monkeypatch, tmp_path):
    monkeypatch.setattr(config_manager, "get_models_root", lambda: tmp_path)
    for artifact, old in model_sources.SUPERSEDED_STT_FILES.items():
        current = d.MODEL_SOURCES[artifact]["files"]
        assert set(current) == set(d.DOWNLOAD_REGISTRY[d.ModelId(artifact)].files)
        # Installs are told apart by size, so a corrected version must change one.
        assert current == old or any(name in current and current[name]["size"] != pin["size"] for name, pin in old.items())


def test_old_version_stays_installed_when_the_corrected_one_adds_a_file(models):
    assert d.is_present(NANO)
    assert q.available_updates() == [{"id": NANO.value, "download_bytes": 22}]
    d.download(NANO, d.model_dir(NANO))
    assert models == []
    assert read(d.model_dir(NANO)) == OLD


def test_current_custom_and_missing_installs_are_not_offered_an_update(models):
    assert not q.update_available(LARGE)
    write(d.model_dir(NANO), NEW)
    assert not q.update_available(NANO)
    write(d.model_dir(NANO), {"encoder.int8.onnx": b"custom"})
    assert not q.update_available(NANO)


def test_repairing_a_damaged_old_version_never_mixes_versions(models):
    (d.model_dir(NANO) / "tokens.txt").unlink()
    assert not d.is_present(NANO)
    d.download(NANO, d.model_dir(NANO))
    assert read(d.model_dir(NANO)) == NEW


@pytest.mark.parametrize("complete", [True, False])
def test_the_first_export_is_recognized_by_its_encoder(models, monkeypatch, complete):
    live = d.model_dir(NANO)
    first = b"first encoder"
    monkeypatch.setitem(d.SUPERSEDED_STT_EARLIER_SIZES, NANO.value, {"encoder.int8.onnx": len(first)})
    write(live, {"encoder.int8.onnx": first})
    if complete:
        assert q.update_available(NANO)
        assert read(prepare()) == NEW
    else:
        # It lacked files that later versions need, so a normal download replaces it.
        (live / "tokens.txt").unlink()
        assert not d.is_present(NANO)
        d.download(NANO, live)
        assert read(live) == NEW


def test_update_downloads_only_changed_files_and_replaces_the_bundle(models):
    progress = []
    stage = prepare(progress_callback=lambda done, total: progress.append((done, total)))
    assert models == ["encoder.int8.onnx", "encoder.int8.onnx.data"]
    assert progress[-1] == (22, 22)
    assert read(d.model_dir(NANO)) == OLD
    with q.installed_update(NANO, stage):
        assert read(d.model_dir(NANO)) == NEW
    assert not q.update_available(NANO)
    assert [path.name for path in d.model_dir(NANO).parent.iterdir()] == [d.model_dir(NANO).name]


def test_a_corrupt_unchanged_file_is_downloaded_again(models):
    (d.model_dir(NANO) / "tokens.txt").write_bytes(b"tokenz")
    assert read(prepare()) == NEW


def test_cancel_and_failure_leave_only_the_old_version(models, monkeypatch):
    cancelled = threading.Event()
    cancelled.set()
    with pytest.raises(d.DownloadCancelled):
        q.prepare_update(NANO, cancel_event=cancelled)
    monkeypatch.setattr(d, "new_http_client", lambda: httpx.Client(
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, content=b"tampered!!!"))))
    with pytest.raises(RuntimeError):
        prepare()
    assert [path.name for path in d.model_dir(NANO).parent.iterdir()] == [d.model_dir(NANO).name]
    assert read(d.model_dir(NANO)) == OLD


def test_failed_install_restores_the_old_version_and_keeps_the_download(models):
    stage = prepare()
    with pytest.raises(RuntimeError, match="cannot load"), q.installed_update(NANO, stage):
        raise RuntimeError("cannot load")
    assert read(d.model_dir(NANO)) == OLD
    assert read(stage) == NEW


def test_a_locked_old_bundle_is_left_alone(models, monkeypatch):
    stage = prepare()
    monkeypatch.setattr(q.os, "rename", MagicMock(side_effect=PermissionError))
    with pytest.raises(PermissionError), q.installed_update(NANO, stage):
        pytest.fail("installed over a locked model")
    assert read(d.model_dir(NANO)) == OLD


@pytest.mark.parametrize("swapped", [False, True])
def test_startup_recovers_an_interrupted_swap(models, swapped):
    live = d.model_dir(NANO)
    stage = prepare()
    live.rename(q._previous_dir(NANO))
    if swapped:
        stage.rename(live)
    q.recover_interrupted_updates()
    assert read(live) == (NEW if swapped else OLD)
    assert [path.name for path in live.parent.iterdir()] == [live.name]


# --- server ---------------------------------------------------------------


@pytest.fixture
def server(models):
    client, server = _make_client()
    app = server._app
    app.configured_stt_artifact_id = app.loaded_stt_artifact_id = d.ModelId.PARAKEET_V3_INT8.value
    app.stt_activation_busy.return_value = False
    server._model_lifecycle = object()
    server.broadcast = MagicMock()
    return client, server


def run(client, server, *ids):
    response = client.post("/api/stt/quality-update", json={"model_ids": [model.value for model in ids]})
    thread = server._download_thread
    if thread is not None:
        thread.join(10)
    return response


def last_event(server):
    return server.broadcast.call_args.args[0]


def test_updates_unused_models_without_touching_the_engine(server):
    client, srv = server
    write(d.model_dir(LARGE), OLD)
    assert len(client.get("/api/stt/status").json()["quality_updates"]) == 2
    assert run(client, srv, NANO, LARGE).status_code == 200
    assert last_event(srv) == {"type": "download.complete", "kind": "stt_quality_update"}
    progress = [c.args[0] for c in srv.broadcast.call_args_list if c.args[0]["type"] == "download.progress"]
    assert [event["downloaded"] for event in progress] == [11, 22, 33, 44]
    assert {event["total"] for event in progress} == {44}
    srv._app.stt_replacement.assert_not_called()
    assert client.get("/api/stt/status").json()["quality_updates"] == []
    assert not srv._model_operation_lock.locked()


@pytest.mark.parametrize("fails", [False, True])
def test_model_in_use_is_swapped_while_unloaded(server, fails):
    client, srv = server
    app = srv._app
    app.configured_stt_artifact_id = app.loaded_stt_artifact_id = NANO.value
    events = []

    @contextmanager
    def stt_replacement():
        # A dictation that starts as the download ends delays the swap.
        if not events:
            events.append("busy")
            raise SttActivationBusyError("dictation is active")
        events.append("unload")
        try:
            yield
        except RuntimeError:
            events.append(("reload", read(d.model_dir(NANO)) == OLD))
            raise

    def make_manager(*_args, **_kwargs):
        events.append(("load", read(d.model_dir(NANO)) == NEW))
        if fails:
            raise RuntimeError("cannot load")
        return MagicMock()

    app.stt_replacement = stt_replacement
    with patch("whisperstream.stt_factory.make_stt_manager", side_effect=make_manager):
        run(client, srv, NANO)
    if fails:
        assert events == ["busy", "unload", ("load", True), ("reload", True)]
        assert last_event(srv)["reason"] == "install_failed"
        assert last_event(srv)["restored"] is True
        assert q.update_available(NANO)
    else:
        assert events == ["busy", "unload", ("load", True)]
        app.install_stt_manager.assert_called_once()
        assert last_event(srv)["type"] == "download.complete"


def test_refuses_unavailable_models_full_disks_and_concurrent_changes(server):
    client, srv = server
    assert run(client, srv, LARGE).json()["reason"] == "not_available"
    assert run(client, srv).json()["reason"] == "not_available"
    with patch("whisperstream.server.app.shutil.disk_usage", return_value=MagicMock(free=0)):
        response = run(client, srv, NANO)
    assert response.status_code == 412
    assert response.json()["missing_bytes"] > 0
    with srv._model_operation_lock:
        assert run(client, srv, NANO).status_code == 409
    assert read(d.model_dir(NANO)) == OLD


def wait_for(condition):
    deadline = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.01)


@pytest.mark.parametrize("cancel", [False, True])
def test_downloads_during_the_startup_load_and_installs_after_it(server, cancel):
    client, srv = server
    srv._app.stt_startup_loading = True
    srv._model_operation_lock.acquire()
    response = client.post("/api/stt/quality-update", json={"model_ids": [NANO.value]})
    assert response.status_code == 200
    thread = srv._download_thread
    wait_for(lambda: {path.name for path in q._stage_dir(NANO).glob("*")} == set(NEW))
    assert read(d.model_dir(NANO)) == OLD
    if cancel:
        srv._download_cancel_event.set()
        thread.join(10)
        assert srv._model_operation_lock.locked()  # Still the load's lock.
    srv._app.stt_startup_loading = False
    srv._model_operation_lock.release()
    thread.join(10)
    assert not srv._model_operation_lock.locked()
    assert read(d.model_dir(NANO)) == (OLD if cancel else NEW)
    assert not q._stage_dir(NANO).exists()
    assert last_event(srv)["type"] == ("download.cancelled" if cancel else "download.complete")


def test_mac_native_models_are_never_offered_an_update(server):
    client, srv = server
    srv._model_lifecycle = MagicMock(stt_asset_id=None)
    srv._model_lifecycle.stt_asset_for_model.return_value = "cohere2-nano"
    assert client.get("/api/stt/status").json()["quality_updates"] == []
