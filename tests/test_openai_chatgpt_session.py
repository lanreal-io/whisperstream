"""ChatGPT sign-in session: OAuth flow, ID token checks, refresh and sign-out."""
from __future__ import annotations

import base64
import json
import urllib.parse

import httpx
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from tests.test_openai_chatgpt_config import FakeStore
from whisperstream import openai_chatgpt_session as mod
from whisperstream.openai_chatgpt_session import ChatGptSessionError, ChatGptSessionManager
from whisperstream.openai_chatgpt_store import ChatGptSessionStore, StoredSession

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _int_b64(n: int) -> str:
    return _b64(n.to_bytes((n.bit_length() + 7) // 8, "big"))


JWKS = {"keys": [{"kty": "RSA", "kid": "k1", "n": _int_b64(KEY.public_key().public_numbers().n),
                  "e": _int_b64(KEY.public_key().public_numbers().e)}]}


def make_id_token(*, aud, nonce, iss=mod.ISSUER, exp=10_000.0, key=KEY, kid="k1", email="sam@example.com"):
    header = _b64(json.dumps({"alg": "RS256", "kid": kid}).encode())
    payload = _b64(json.dumps({"iss": iss, "aud": [aud], "nonce": nonce, "exp": exp, "email": email}).encode())
    sig = key.sign(f"{header}.{payload}".encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{header}.{payload}.{_b64(sig)}"


class FakeAuth:
    """Programmable stand-in for auth.openai.com."""

    def __init__(self):
        self.token_calls: list[dict] = []
        self.token_responses: list[tuple[int, dict]] = []
        self.nonce = ""
        self.client_id = "oaiapp_issued"
        self.revoked: list[dict] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == mod.DISCOVERY_URL:
            return httpx.Response(200, json={"jwks_uri": "https://auth.openai.com/jwks",
                                             "revocation_endpoint": "https://auth.openai.com/oauth/revoke"})
        if url == "https://auth.openai.com/jwks":
            return httpx.Response(200, json=JWKS)
        if url == "https://auth.openai.com/oauth/revoke":
            self.revoked.append(dict(urllib.parse.parse_qsl(request.content.decode())))
            return httpx.Response(200)
        if url == mod.TOKEN_URL:
            fields = dict(urllib.parse.parse_qsl(request.content.decode()))
            self.token_calls.append(fields)
            status, body = self.token_responses.pop(0)
            if body.get("id_token") == "SIGN":
                body = {**body, "id_token": make_id_token(aud=self.client_id, nonce=self.nonce)}
            return httpx.Response(status, json=body)
        return httpx.Response(404)

    def factory(self):
        return lambda: httpx.Client(transport=httpx.MockTransport(self.handler))


@pytest.fixture
def env(tmp_path):
    auth = FakeAuth()
    events: list[dict] = []
    clock = {"t": 1000.0}
    store = ChatGptSessionStore(tmp_path, secret_store=FakeStore())
    mgr = ChatGptSessionManager(store, http_factory=auth.factory(), clock=lambda: clock["t"],
                                on_change=events.append, port=0, timeout_seconds=60)
    yield auth, mgr, store, events, clock
    mgr.close()


def _params(url):
    return dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))


def _ok_tokens():
    return (200, {"access_token": "at1", "refresh_token": "rt1", "id_token": "SIGN", "expires_in": 3600,
                  "scope": mod.SCOPE})


def test_start_builds_dynamic_registration_url(env):
    auth, mgr, store, events, _ = env
    p = _params(mgr.start())
    assert p["client_id"] == "dynamic_agent_client"
    assert p["agent_name_hint"] == "Whisperstream"
    assert p["ext_agent_host_id"] == store.host_id()
    assert p["code_challenge_method"] == "S256"
    assert p["redirect_uri"].startswith("http://127.0.0.1:") and p["redirect_uri"].endswith("/auth/callback")
    assert "chatgpt.tokens.use.direct" in p["scope"]
    assert events[-1]["state"] == "pending"


def test_happy_path_with_reauthorization_client(env):
    auth, mgr, store, events, _ = env
    store.set_pending_client_id("oaiapp_issued")
    p = _params(mgr.start())
    assert p["client_id"] == "oaiapp_issued" and "agent_name_hint" not in p
    auth.nonce = p["nonce"]
    auth.token_responses.append(_ok_tokens())
    status, _, body = mgr.handle_callback({"state": p["state"], "code": "c1", "scope": mod.SCOPE})
    assert status == 200 and "signed in" in body
    assert auth.token_calls[0]["client_id"] == "oaiapp_issued"
    assert auth.token_calls[0]["redirect_uri"] == p["redirect_uri"]
    assert mgr.status()["state"] == "signed_in"
    assert mgr.status()["email"] == "sam@example.com"
    assert store.load_session().access_token == "at1"


def test_first_exchange_invalid_grant_redirects_to_reauthorization(env):
    auth, mgr, store, events, _ = env
    first = _params(mgr.start())
    auth.token_responses.append((400, {"error": "invalid_grant"}))
    status, headers, _ = mgr.handle_callback({"state": first["state"], "code": "c1", "client_id": "oaiapp_issued"})
    assert status == 302
    retry = _params(headers["Location"])
    assert retry["client_id"] == "oaiapp_issued" and "agent_name_hint" not in retry
    assert mgr.status()["state"] == "pending"
    auth.nonce = retry["nonce"]
    auth.token_responses.append(_ok_tokens())
    status, _, _ = mgr.handle_callback({"state": retry["state"], "code": "c2"})
    assert status == 200 and mgr.status()["state"] == "signed_in"
    # A second invalid_grant on the retry fails instead of looping.


def test_retry_failure_does_not_loop(env):
    auth, mgr, store, events, _ = env
    first = _params(mgr.start())
    auth.token_responses += [(400, {"error": "invalid_grant"}), (400, {"error": "invalid_grant"})]
    _, headers, _ = mgr.handle_callback({"state": first["state"], "code": "c1", "client_id": "oaiapp_issued"})
    retry = _params(headers["Location"])
    status, _, _ = mgr.handle_callback({"state": retry["state"], "code": "c2"})
    assert status == 200 and mgr.status() == {**mgr.status(), "state": "failed", "reason": "failed"}


def test_state_mismatch_is_rejected(env):
    auth, mgr, *_ = env
    mgr.start()
    status, _, _ = mgr.handle_callback({"state": "nope", "code": "c1"})
    assert status == 400 and mgr.status()["state"] == "pending"
    assert auth.token_calls == []


def test_access_denied_fails_without_exchange(env):
    auth, mgr, *_ = env
    p = _params(mgr.start())
    mgr.handle_callback({"state": p["state"], "error": "access_denied"})
    assert mgr.status()["state"] == "failed" and mgr.status()["reason"] == "denied"
    assert auth.token_calls == []


@pytest.mark.parametrize("bad", ["wrong_nonce", "wrong_aud", "wrong_iss", "wrong_key", "expired"])
def test_id_token_rejections(env, bad):
    auth, mgr, store, events, clock = env
    store.set_pending_client_id("oaiapp_issued")
    p = _params(mgr.start())
    kwargs = dict(aud="oaiapp_issued", nonce=p["nonce"])
    if bad == "wrong_nonce": kwargs["nonce"] = "x"
    if bad == "wrong_aud": kwargs["aud"] = "other"
    if bad == "wrong_iss": kwargs["iss"] = "https://evil.example"
    if bad == "wrong_key": kwargs["key"] = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    if bad == "expired": kwargs["exp"] = clock["t"] - 3600
    auth.token_responses.append((200, {"access_token": "a", "id_token": make_id_token(**kwargs)}))
    mgr.handle_callback({"state": p["state"], "code": "c"})
    assert mgr.status()["state"] == "failed"
    assert store.load_session() is None


def _signed_in(store, clock, **over):
    base = dict(client_id="oaiapp_issued", access_token="at1", refresh_token="rt1", id_token="i",
                expires_at=clock["t"] + 3600, email="sam@example.com")
    base.update(over)
    store.save_session(StoredSession(**base))


def test_access_token_refreshes_and_rotates(env):
    auth, mgr, store, events, clock = env
    _signed_in(store, clock)
    assert mgr.access_token() == "at1"
    clock["t"] += 3550
    auth.token_responses.append((200, {"access_token": "at2", "refresh_token": "rt2", "expires_in": 3600}))
    assert mgr.access_token() == "at2"
    assert auth.token_calls[-1] == {"grant_type": "refresh_token", "client_id": "oaiapp_issued",
                                    "refresh_token": "rt1", "resource": mod.RESOURCE}
    assert store.load_session().refresh_token == "rt2"


def test_refresh_rejection_marks_expired(env):
    auth, mgr, store, events, clock = env
    _signed_in(store, clock, expires_at=clock["t"])
    auth.token_responses.append((400, {"error": "invalid_grant"}))
    with pytest.raises(ChatGptSessionError) as err:
        mgr.access_token()
    assert err.value.kind == "expired"
    assert mgr.status()["state"] == "expired"


def test_refresh_network_error_keeps_unexpired_token(env):
    auth, mgr, store, events, clock = env
    _signed_in(store, clock, expires_at=clock["t"] + 60)
    auth.token_responses.append((503, {}))
    assert mgr.access_token() == "at1"


def test_signed_out_access_raises(env):
    _, mgr, *_ = env
    with pytest.raises(ChatGptSessionError) as err:
        mgr.access_token()
    assert err.value.kind == "signed_out"


def test_problem_and_success_notes(env):
    auth, mgr, store, events, clock = env
    _signed_in(store, clock)
    mgr2 = ChatGptSessionManager(store, http_factory=auth.factory(), clock=lambda: clock["t"], on_change=events.append, port=0)
    mgr2.note_problem("usage_limit")
    assert mgr2.status()["problem"] == "usage_limit"
    mgr2.note_success()
    assert mgr2.status()["problem"] == ""


def test_cancel_and_timeout(env):
    auth, mgr, store, events, clock = env
    mgr.start()
    mgr.cancel()
    assert mgr.status()["state"] == "signed_out"
    mgr.start()
    mgr._on_timeout()
    assert mgr.status() ["state"] == "failed" and mgr.status()["reason"] == "timeout"


def test_sign_out_revokes_and_clears(env):
    auth, mgr, store, events, clock = env
    _signed_in(store, clock)
    mgr.sign_out()
    assert auth.revoked == [{"token": "rt1", "token_type_hint": "refresh_token", "client_id": "oaiapp_issued"}]
    assert store.load_session() is None and mgr.status()["state"] == "signed_out"


def test_loopback_listener_serves_callback(env):
    auth, mgr, store, events, _ = env
    store.set_pending_client_id("oaiapp_issued")
    p = _params(mgr.start())
    auth.nonce = p["nonce"]
    auth.token_responses.append(_ok_tokens())
    real = httpx.get(p["redirect_uri"] + "?" + urllib.parse.urlencode({"state": p["state"], "code": "c"}), timeout=5)
    assert real.status_code == 200 and "signed in" in real.text
    assert mgr.status()["state"] == "signed_in"


def test_status_never_contains_tokens(env):
    auth, mgr, store, events, clock = env
    _signed_in(store, clock)
    assert "at1" not in json.dumps(events) and "rt1" not in json.dumps(mgr.status())


def test_lockdown_drops_a_pending_sign_in_without_exchanging_the_code(env):
    auth, mgr, store, events, clock = env
    locked = {"on": False}
    mgr.set_egress_guard(lambda: locked["on"])
    store.set_pending_client_id("oaiapp_issued")
    p = _params(mgr.start())
    locked["on"] = True
    status, _, page = mgr.handle_callback({"state": p["state"], "code": "c"})
    assert status == 200 and "Lockdown is on" in page
    assert auth.token_calls == [] and store.load_session() is None
    assert mgr.status()["state"] == "signed_out"


def test_lockdown_refreshes_and_revokes_nothing(env):
    auth, mgr, store, events, clock = env
    mgr.set_egress_guard(lambda: True)
    _signed_in(store, clock, expires_at=clock["t"])
    with pytest.raises(ChatGptSessionError) as err:
        mgr.access_token()
    # Refused, not expired: the session is still good once Lockdown ends.
    assert err.value.kind == "lockdown" and mgr.status()["state"] != "expired"
    mgr.sign_out()
    assert auth.token_calls == [] and auth.revoked == []
    assert store.load_session() is None


def test_unreadable_lockdown_state_fails_closed(env):
    auth, mgr, store, events, clock = env

    def broken():
        raise OSError("unreadable")

    mgr.set_egress_guard(broken)
    _signed_in(store, clock, expires_at=clock["t"])
    with pytest.raises(ChatGptSessionError):
        mgr.access_token()
    assert auth.token_calls == []


@pytest.mark.parametrize("scope", [None, "openid profile email offline_access"])
def test_sign_in_needs_the_plan_scope_in_the_token_response(env, scope):
    auth, mgr, store, events, clock = env
    store.set_pending_client_id("oaiapp_issued")
    p = _params(mgr.start())
    auth.nonce = p["nonce"]
    status, body = _ok_tokens()
    body = {k: v for k, v in body.items() if k != "scope"}
    if scope is not None:
        body["scope"] = scope
    auth.token_responses.append((status, body))
    mgr.handle_callback({"state": p["state"], "code": "c"})
    assert mgr.status()["state"] == "failed" and mgr.status()["reason"] == "scope"
    assert store.load_session() is None


def test_refresh_that_drops_the_plan_scope_ends_the_session(env):
    auth, mgr, store, events, clock = env
    _signed_in(store, clock, expires_at=clock["t"])
    auth.token_responses.append((200, {"access_token": "at2", "expires_in": 3600, "scope": "openid email"}))
    with pytest.raises(ChatGptSessionError) as err:
        mgr.access_token()
    assert err.value.kind == "expired" and mgr.status()["state"] == "expired"
