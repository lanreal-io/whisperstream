"""The app's own <audio> requests must pass loopback admission.

The packaged page (http://tauri.localhost) and the backend (localhost) are
different sites, so a media element's request arrives originless and
cross-site. Loopback admission rejects that shape (#586), which silently broke
transcript and meeting playback in installed builds while dev, where both run on
localhost, kept working. These tests pin both halves: a tokened media request is
admitted, and nothing else about the boundary is loosened.
"""

import logging
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from starlette.testclient import TestClient

from whisperstream.server import playback_tokens
from whisperstream.server.middleware import install_middleware
from tests.test_eula_server_boundary import ACCEPTED, _make_server

# What WebView2 sends for an <audio src> on the packaged page.
MEDIA_HEADERS = {
    "sec-fetch-site": "cross-site",
    "sec-fetch-mode": "no-cors",
    "sec-fetch-dest": "audio",
    "range": "bytes=0-",
}
APP_ORIGIN = {"origin": "http://tauri.localhost"}


def _client():
    api = FastAPI()
    calls = []
    install_middleware(
        api, logger=logging.getLogger(__name__),
        current_acceptance_grant=lambda: None,
        acceptance_is_current=lambda grant: True,
        content_blocked_response=lambda path: JSONResponse({}, status_code=403),
        history_startup_busy_response=lambda: None,
        experimental_enabled=lambda: False,
    )

    @api.get("/api/meetings/{meeting_id}/audio")
    async def meeting_audio(meeting_id: str):
        calls.append(("meetings", meeting_id))
        return {"ok": True}

    @api.get("/api/meetings/{meeting_id}/audio/token")
    async def meeting_token(meeting_id: str):
        calls.append(("token", meeting_id))
        return {"token": playback_tokens.mint("meetings", meeting_id)}

    @api.get("/api/meetings/{meeting_id}")
    async def meeting(meeting_id: str):
        calls.append(("record", meeting_id))
        return {"ok": True}

    return TestClient(api, base_url="http://localhost:38420"), calls


def test_tokens_are_bound_to_kind_and_recording():
    token = playback_tokens.mint("meetings", "abc")
    assert token == playback_tokens.mint("meetings", "abc")
    assert token != playback_tokens.mint("meetings", "abd")
    assert token != playback_tokens.mint("transcripts", "abc")


def test_tokened_media_request_from_the_packaged_page_is_admitted():
    client, calls = _client()
    token = playback_tokens.mint("meetings", "m1")
    response = client.get(f"/api/meetings/m1/audio?playback={token}", headers=MEDIA_HEADERS)
    assert response.status_code == 200
    assert calls == [("meetings", "m1")]


@pytest.mark.parametrize(
    "query",
    [
        "",
        "?playback=",
        "?playback=not-a-token",
        "?playback={other}",
        "?playback={transcript}",
        "?playback={token}&playback={token}",
    ],
)
def test_media_request_without_a_valid_token_is_still_rejected(query):
    client, calls = _client()
    query = query.format(
        token=playback_tokens.mint("meetings", "m1"),
        other=playback_tokens.mint("meetings", "m2"),
        transcript=playback_tokens.mint("transcripts", "m1"),
    )
    assert client.get(f"/api/meetings/m1/audio{query}", headers=MEDIA_HEADERS).status_code == 403
    assert calls == []


def test_token_admits_only_the_audio_route():
    client, calls = _client()
    token = playback_tokens.mint("meetings", "m1")
    assert client.get(f"/api/meetings/m1?playback={token}", headers=MEDIA_HEADERS).status_code == 403
    assert client.post(f"/api/meetings/m1/audio?playback={token}", headers=MEDIA_HEADERS).status_code == 403
    assert calls == []


def test_a_web_page_cannot_mint_or_use_a_token():
    client, calls = _client()
    token = playback_tokens.mint("meetings", "m1")
    # Minting needs an Origin check; neither a foreign Origin nor an originless
    # cross-site request gets one.
    assert client.get("/api/meetings/m1/audio/token", headers={"origin": "https://attacker.example"}).status_code == 403
    assert client.get("/api/meetings/m1/audio/token", headers={"sec-fetch-site": "cross-site"}).status_code == 403
    # A valid token does not override a foreign Origin.
    assert client.get(
        f"/api/meetings/m1/audio?playback={token}",
        headers={**MEDIA_HEADERS, "origin": "https://attacker.example"},
    ).status_code == 403
    assert calls == []


def test_packaged_page_can_mint_then_play_a_transcript():
    """End to end through the real server: fetch a token, then play with it."""
    server, app, _current = _make_server(ACCEPTED)
    app.transcript_store.get_audio_bytes.return_value = b"RIFF" + b"\x00" * 60
    with TestClient(server.fastapi, base_url="http://localhost:38420") as client:
        blocked = client.get("/api/transcripts/t1/audio", headers=MEDIA_HEADERS)
        assert blocked.status_code == 403

        minted = client.get("/api/transcripts/t1/audio/token", headers=APP_ORIGIN)
        assert minted.status_code == 200
        token = minted.json()["token"]

        played = client.get(f"/api/transcripts/t1/audio?playback={token}", headers=MEDIA_HEADERS)
        assert played.status_code == 206
        assert played.headers["content-type"] == "audio/wav"


def test_meeting_token_route_is_served_by_the_real_server():
    server, _app, _current = _make_server(ACCEPTED)
    paths = {getattr(route, "path", None) for route in server.fastapi.routes}
    assert "/api/meetings/{meeting_id}/audio/token" in paths
    assert "/api/transcripts/{id}/audio/token" in paths


def test_token_route_respects_acceptance_gate():
    server, _app, _current = _make_server()
    with TestClient(server.fastapi, base_url="http://localhost:38420") as client:
        response = client.get("/api/transcripts/t1/audio/token", headers=APP_ORIGIN)
    assert response.status_code == 403
    assert response.json() == {"error": "eula_acceptance_required"}
