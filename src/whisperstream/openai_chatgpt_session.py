"""Sign in with ChatGPT (plan usage) for the OpenAI enhancement provider.

The backend owns the OAuth authorization-code flow with PKCE: it builds the
authorize URL, runs the 127.0.0.1 loopback callback listener, exchanges the
code, validates the ID token, stores the session through
``openai_chatgpt_store`` and refreshes the hour-long access token. The frontend
only opens the URL in the person's browser.

First registration uses ``dynamic_agent_client``. OpenAI can reject that first
code exchange with ``invalid_grant`` even though it issued a client ID; its
documented recovery is a fresh authorization with the issued ID. The callback
handles this by redirecting the browser straight to that second authorization,
so the person sees one sign-in.

DO NOT LOG: tokens, codes, state, nonces, verifiers, emails, names or raw
provider responses. Diagnostics carry states and failure kinds only.
"""
from __future__ import annotations

import base64
import hashlib
import http.server
import json
import logging
import secrets
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from .openai_chatgpt_store import ChatGptSessionStore, StoredSession

_log = logging.getLogger(__name__)

ISSUER = "https://auth.openai.com"
AUTHORIZE_URL = "https://auth.openai.com/api/accounts/authorize"
TOKEN_URL = "https://auth.openai.com/api/accounts/oauth/token"
DISCOVERY_URL = "https://auth.openai.com/.well-known/openid-configuration"
RESOURCE = "https://api.openai.com/v1"
SCOPE = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
REQUIRED_SCOPE = "chatgpt.tokens.use.direct"
DYNAMIC_CLIENT = "dynamic_agent_client"
AGENT_NAME = "Whisperstream"
CALLBACK_PATH = "/auth/callback"
PREFERRED_PORT = 1455
SIGN_IN_TIMEOUT_SECONDS = 600
REFRESH_MARGIN_SECONDS = 120

# Session states reported to the UI.
SIGNED_OUT = "signed_out"
PENDING = "pending"
SIGNED_IN = "signed_in"
EXPIRED = "expired"
FAILED = "failed"

# Error kind raised while Lockdown blocks contact with OpenAI.
LOCKDOWN = "lockdown"

# Problems a signed-in session can report after a request.
USAGE_LIMIT = "usage_limit"
NOT_ELIGIBLE = "not_eligible"

_DONE_PAGE = (
    "<!DOCTYPE html><html><head><meta charset='utf-8'><title>Whisperstream</title></head>"
    "<body style='font-family:system-ui,sans-serif;text-align:center;padding:64px'>"
    "<h1 style='font-weight:500'>{title}</h1><p>{body}</p></body></html>"
)


class ChatGptSessionError(RuntimeError):
    """Content-free failure; ``kind`` is one of the module's state/problem names."""

    def __init__(self, kind: str) -> None:
        self.kind = kind
        super().__init__(f"chatgpt session {kind}")


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


@dataclass
class _Attempt:
    client_id: str
    first_registration: bool
    state: str
    nonce: str
    verifier: str
    redirect_uri: str
    url: str
    started_at: float
    retried: bool = False


@dataclass
class SessionStatus:
    state: str = SIGNED_OUT
    reason: str = ""
    email: str = ""
    plan: str = ""
    problem: str = ""
    authorize_url: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "reason": self.reason,
            "email": self.email,
            "plan": self.plan,
            "problem": self.problem,
            # The URL is only useful while pending ("Open sign-in page again").
            "authorize_url": self.authorize_url if self.state == PENDING else "",
        }


def _grants_plan_usage(tokens: dict[str, Any], *, required: bool) -> bool:
    """True when the token response grants plan usage. ``required`` treats a
    missing ``scope`` as a refusal (sign-in); a refresh may omit it to keep
    the original grant."""
    scope = tokens.get("scope")
    if not isinstance(scope, str):
        return not required
    return REQUIRED_SCOPE in scope.split()


class ChatGptSessionManager:
    def __init__(
        self,
        store: ChatGptSessionStore,
        *,
        http_factory: Callable[[], httpx.Client] | None = None,
        clock: Callable[[], float] = time.time,
        on_change: Callable[[dict[str, Any]], None] | None = None,
        port: int = PREFERRED_PORT,
        timeout_seconds: float = SIGN_IN_TIMEOUT_SECONDS,
    ) -> None:
        self._store = store
        self._http_factory = http_factory or (
            lambda: httpx.Client(timeout=20.0, trust_env=False, follow_redirects=False)
        )
        self._clock = clock
        self._on_change = on_change
        self._port = port
        self._timeout = timeout_seconds
        self._lock = threading.RLock()
        self._refresh_lock = threading.Lock()
        self._attempt: _Attempt | None = None
        self._server: http.server.HTTPServer | None = None
        self._server_thread: threading.Thread | None = None
        self._timer: threading.Timer | None = None
        self._jwks: dict[str, Any] | None = None
        self._status = SessionStatus()
        self._egress_blocked: Callable[[], bool] = lambda: False
        session = store.load_session()
        if session is not None:
            self._status = SessionStatus(SIGNED_IN, email=session.email, plan=session.plan)

    # ---- Lockdown -----------------------------------------------------------

    def set_egress_guard(self, blocked: Callable[[], bool]) -> None:
        """Install the Lockdown predicate. While it holds, nothing here
        contacts OpenAI: token, key, revocation and callback exchanges refuse."""
        self._egress_blocked = blocked

    def _blocked(self) -> bool:
        try:
            return bool(self._egress_blocked())
        except Exception:  # noqa: BLE001 - an unreadable state fails closed
            return True

    # ---- status -------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        with self._lock:
            return self._status.to_dict()

    def is_signed_in(self) -> bool:
        with self._lock:
            return self._status.state == SIGNED_IN

    def _set_status(self, status: SessionStatus) -> None:
        with self._lock:
            self._status = status
            snapshot = status.to_dict()
        _log.info("chatgpt session state=%s reason=%s problem=%s", status.state, status.reason or "-", status.problem or "-")
        if self._on_change is not None:
            try:
                self._on_change(snapshot)
            except Exception as error:  # noqa: BLE001 - listener failures never break sign-in
                _log.warning("chatgpt session listener failed error=%s", type(error).__name__)

    # ---- sign-in ------------------------------------------------------------

    def start(self) -> str:
        """Begin (or continue) a browser sign-in; return the authorize URL."""
        with self._lock:
            if self._attempt is not None and self._status.state == PENDING:
                return self._attempt.url
            self._open_listener()
            issued = self._store.pending_client_id()
            attempt = self._new_attempt(issued)
            self._attempt = attempt
            self._arm_timer()
        self._set_status(SessionStatus(PENDING, authorize_url=attempt.url))
        return attempt.url

    def cancel(self) -> None:
        with self._lock:
            was_pending = self._attempt is not None
            self._stop_flow()
            session = self._store.load_session()
        if was_pending:
            self._set_status(
                SessionStatus(SIGNED_IN, email=session.email, plan=session.plan)
                if session
                else SessionStatus(SIGNED_OUT)
            )

    def _new_attempt(self, issued_client_id: str | None) -> _Attempt:
        assert self._server is not None
        port = self._server.server_address[1]
        redirect_uri = f"http://127.0.0.1:{port}{CALLBACK_PATH}"
        verifier = _b64url(secrets.token_bytes(48))
        state = secrets.token_urlsafe(24)
        nonce = secrets.token_urlsafe(24)
        client_id = issued_client_id or DYNAMIC_CLIENT
        params = {
            "client_id": client_id,
            "ext_agent_host_id": self._store.host_id(),
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "scope": SCOPE,
            "resource": RESOURCE,
            "state": state,
            "nonce": nonce,
            "code_challenge_method": "S256",
            "code_challenge": _b64url(hashlib.sha256(verifier.encode("ascii")).digest()),
        }
        if issued_client_id is None:
            params["agent_name_hint"] = AGENT_NAME
        url = AUTHORIZE_URL + "?" + urllib.parse.urlencode(params, quote_via=urllib.parse.quote)
        return _Attempt(
            client_id=client_id,
            first_registration=issued_client_id is None,
            state=state,
            nonce=nonce,
            verifier=verifier,
            redirect_uri=redirect_uri,
            url=url,
            started_at=self._clock(),
        )

    def _open_listener(self) -> None:
        if self._server is not None:
            return
        manager = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 - stdlib name
                parsed = urllib.parse.urlparse(self.path)
                if parsed.path != CALLBACK_PATH:
                    self.send_response(404)
                    self.end_headers()
                    return
                query = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
                code, headers, body = manager.handle_callback(query)
                self.send_response(code)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                if body:
                    self.wfile.write(body.encode("utf-8"))

            def log_message(self, *_args: Any) -> None:
                return

        try:
            server = http.server.HTTPServer(("127.0.0.1", self._port), Handler)
        except OSError:
            server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self._server = server
        self._server_thread = threading.Thread(
            target=server.serve_forever, name="chatgpt-signin-callback", daemon=True
        )
        self._server_thread.start()

    def _arm_timer(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
        self._timer = threading.Timer(self._timeout, self._on_timeout)
        self._timer.daemon = True
        self._timer.start()

    def _on_timeout(self) -> None:
        with self._lock:
            if self._attempt is None:
                return
            self._stop_flow()
        self._set_status(SessionStatus(FAILED, reason="timeout"))

    def _stop_flow(self) -> None:
        self._attempt = None
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        server, self._server = self._server, None
        if server is not None:
            threading.Thread(target=server.shutdown, daemon=True).start()
            try:
                server.server_close()
            except OSError:
                pass

    def handle_callback(self, query: dict[str, str]) -> tuple[int, dict[str, str], str]:
        """Process the loopback callback. Returns (status, headers, html body)."""
        with self._lock:
            attempt = self._attempt
            if attempt is None or not secrets.compare_digest(query.get("state", ""), attempt.state):
                return 400, {"Content-Type": "text/html; charset=utf-8"}, _DONE_PAGE.format(
                    title="This sign-in link has expired", body="Go back to Whisperstream and try again."
                )
        if self._blocked():
            # Lockdown came on while the browser was open: drop the attempt
            # without exchanging the code.
            self.cancel()
            return 200, {"Content-Type": "text/html; charset=utf-8"}, _DONE_PAGE.format(
                title="Sign-in stopped",
                body="Lockdown is on, so Whisperstream didn't connect to OpenAI. You can close this tab.",
            )
        if query.get("error"):
            reason = "denied" if query.get("error") == "access_denied" else "failed"
            self._finish_failed(reason)
            return 200, {"Content-Type": "text/html; charset=utf-8"}, _DONE_PAGE.format(
                title="Sign-in didn't finish", body="You can close this tab and go back to Whisperstream."
            )
        issued = query.get("client_id") or ""
        if issued:
            self._store.set_pending_client_id(issued)
        client_id = issued or attempt.client_id
        if client_id == DYNAMIC_CLIENT:
            self._finish_failed("failed")
            return 200, {"Content-Type": "text/html; charset=utf-8"}, _DONE_PAGE.format(
                title="Sign-in didn't finish", body="You can close this tab and go back to Whisperstream."
            )
        granted = set((query.get("scope") or "").split())
        if granted and REQUIRED_SCOPE not in granted:
            self._finish_failed("scope")
            return 200, {"Content-Type": "text/html; charset=utf-8"}, _DONE_PAGE.format(
                title="Sign-in didn't finish", body="You can close this tab and go back to Whisperstream."
            )
        try:
            tokens = self._exchange(attempt, client_id, query.get("code", ""))
        except ChatGptSessionError as error:
            if error.kind == "invalid_grant" and attempt.first_registration and not attempt.retried:
                with self._lock:
                    retry = self._new_attempt(client_id)
                    retry.retried = True
                    self._attempt = retry
                    self._arm_timer()
                self._set_status(SessionStatus(PENDING, authorize_url=retry.url))
                return 302, {"Location": retry.url}, ""
            self._finish_failed("failed")
            return 200, {"Content-Type": "text/html; charset=utf-8"}, _DONE_PAGE.format(
                title="Sign-in didn't finish", body="You can close this tab and go back to Whisperstream."
            )
        if not _grants_plan_usage(tokens, required=True):
            # OpenAI enables plan usage only when the token response itself
            # grants the scope; a valid ID token alone is not enough.
            self._finish_failed("scope")
            return 200, {"Content-Type": "text/html; charset=utf-8"}, _DONE_PAGE.format(
                title="Sign-in didn't finish", body="You can close this tab and go back to Whisperstream."
            )
        try:
            claims = self._validate_id_token(tokens.get("id_token", ""), client_id, attempt.nonce)
        except ChatGptSessionError:
            self._finish_failed("failed")
            return 200, {"Content-Type": "text/html; charset=utf-8"}, _DONE_PAGE.format(
                title="Sign-in didn't finish", body="You can close this tab and go back to Whisperstream."
            )
        session = self._session_from(tokens, client_id, claims)
        self._store.save_session(session)
        with self._lock:
            self._stop_flow()
        self._set_status(SessionStatus(SIGNED_IN, email=session.email, plan=session.plan))
        return 200, {"Content-Type": "text/html; charset=utf-8"}, _DONE_PAGE.format(
            title="You're signed in", body="You can close this tab and go back to Whisperstream."
        )

    def _finish_failed(self, reason: str) -> None:
        with self._lock:
            self._stop_flow()
        self._set_status(SessionStatus(FAILED, reason=reason))

    # ---- token endpoint -----------------------------------------------------

    def _post_token(self, fields: dict[str, str]) -> dict[str, Any]:
        if self._blocked():
            raise ChatGptSessionError(LOCKDOWN)
        try:
            with self._http_factory() as client:
                response = client.post(TOKEN_URL, data=fields)
        except httpx.HTTPError as error:
            raise ChatGptSessionError("network") from error
        try:
            body = response.json()
        except ValueError:
            body = {}
        if response.status_code != 200:
            code = body.get("error") if isinstance(body, dict) else None
            raise ChatGptSessionError(code if isinstance(code, str) and code else f"http_{response.status_code}")
        if not isinstance(body, dict) or not body.get("access_token"):
            raise ChatGptSessionError("malformed")
        return body

    def _exchange(self, attempt: _Attempt, client_id: str, code: str) -> dict[str, Any]:
        return self._post_token({
            "grant_type": "authorization_code",
            "client_id": client_id,
            "code": code,
            "code_verifier": attempt.verifier,
            "redirect_uri": attempt.redirect_uri,
            "resource": RESOURCE,
        })

    def _session_from(self, tokens: dict[str, Any], client_id: str, claims: dict[str, Any]) -> StoredSession:
        expires_in = tokens.get("expires_in")
        lifetime = float(expires_in) if isinstance(expires_in, (int, float)) else 3600.0
        auth = claims.get("https://api.openai.com/auth")
        plan = auth.get("chatgpt_plan_type", "") if isinstance(auth, dict) else ""
        return StoredSession(
            client_id=client_id,
            access_token=str(tokens["access_token"]),
            refresh_token=str(tokens.get("refresh_token") or ""),
            id_token=str(tokens.get("id_token") or ""),
            expires_at=self._clock() + lifetime,
            email=str(claims.get("email") or ""),
            plan=plan if isinstance(plan, str) else "",
        )

    # ---- ID token -----------------------------------------------------------

    def _load_jwks(self, *, force: bool = False) -> dict[str, Any]:
        if self._jwks is not None and not force:
            return self._jwks
        if self._blocked():
            raise ChatGptSessionError(LOCKDOWN)
        try:
            with self._http_factory() as client:
                discovery = client.get(DISCOVERY_URL).json()
                jwks = client.get(discovery["jwks_uri"]).json()
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
            raise ChatGptSessionError("jwks") from error
        self._jwks = jwks
        return jwks

    def _validate_id_token(self, token: str, client_id: str, nonce: str) -> dict[str, Any]:
        try:
            header_b64, payload_b64, sig_b64 = token.split(".")
            header = json.loads(_b64url_decode(header_b64))
            claims = json.loads(_b64url_decode(payload_b64))
            signature = _b64url_decode(sig_b64)
        except (ValueError, TypeError) as error:
            raise ChatGptSessionError("id_token") from error
        if header.get("alg") != "RS256":
            raise ChatGptSessionError("id_token")
        key = self._find_key(header.get("kid"))
        try:
            key.verify(signature, f"{header_b64}.{payload_b64}".encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
        except Exception as error:  # noqa: BLE001 - cryptography raises InvalidSignature
            raise ChatGptSessionError("id_token") from error
        aud = claims.get("aud")
        audiences = aud if isinstance(aud, list) else [aud]
        now = self._clock()
        if (
            claims.get("iss") != ISSUER
            or client_id not in audiences
            or not secrets.compare_digest(str(claims.get("nonce", "")), nonce)
            or not isinstance(claims.get("exp"), (int, float))
            or claims["exp"] < now - 60
        ):
            raise ChatGptSessionError("id_token")
        return claims

    def _find_key(self, kid: Any) -> rsa.RSAPublicKey:
        for force in (False, True):
            for jwk in self._load_jwks(force=force).get("keys", []):
                if jwk.get("kid") == kid and jwk.get("kty") == "RSA":
                    numbers = rsa.RSAPublicNumbers(
                        int.from_bytes(_b64url_decode(jwk["e"]), "big"),
                        int.from_bytes(_b64url_decode(jwk["n"]), "big"),
                    )
                    return numbers.public_key()
        raise ChatGptSessionError("id_token")

    # ---- use ----------------------------------------------------------------

    def access_token(self) -> str:
        """Return a valid access token, refreshing it if needed.

        Raises ChatGptSessionError("signed_out"/"expired"/"network").
        """
        with self._refresh_lock:
            session = self._store.load_session()
            if session is None:
                raise ChatGptSessionError(EXPIRED if self.status()["state"] == EXPIRED else SIGNED_OUT)
            if self._clock() < session.expires_at - REFRESH_MARGIN_SECONDS:
                return session.access_token
            try:
                tokens = self._post_token({
                    "grant_type": "refresh_token",
                    "client_id": session.client_id,
                    "refresh_token": session.refresh_token,
                    "resource": RESOURCE,
                })
            except ChatGptSessionError as error:
                if error.kind == LOCKDOWN:
                    raise
                if error.kind in ("network",) or error.kind.startswith("http_5"):
                    if self._clock() < session.expires_at:
                        return session.access_token
                    raise
                self.mark_expired()
                raise ChatGptSessionError(EXPIRED) from error
            if not _grants_plan_usage(tokens, required=False):
                self.mark_expired()
                raise ChatGptSessionError(EXPIRED)
            refreshed = StoredSession(
                client_id=session.client_id,
                access_token=str(tokens["access_token"]),
                refresh_token=str(tokens.get("refresh_token") or session.refresh_token),
                id_token=str(tokens.get("id_token") or session.id_token),
                expires_at=self._clock() + float(tokens.get("expires_in") or 3600),
                email=session.email,
                plan=session.plan,
            )
            self._store.save_session(refreshed)
            return refreshed.access_token

    def mark_expired(self) -> None:
        session = self._store.load_session()
        email = session.email if session else self._status.email
        self._set_status(SessionStatus(EXPIRED, email=email, plan=self._status.plan))

    def note_problem(self, problem: str) -> None:
        """Record a request-level plan problem (usage limit, not eligible)."""
        with self._lock:
            current = self._status
            if current.state != SIGNED_IN or current.problem == problem:
                return
            updated = SessionStatus(SIGNED_IN, email=current.email, plan=current.plan, problem=problem)
        self._set_status(updated)

    def note_success(self) -> None:
        with self._lock:
            current = self._status
            if current.state != SIGNED_IN or not current.problem:
                return
            updated = SessionStatus(SIGNED_IN, email=current.email, plan=current.plan)
        self._set_status(updated)

    def sign_out(self, *, revoke: bool = True) -> None:
        """End the session and forget this install's ID. ``revoke=False``
        deletes it locally without contacting OpenAI (Lockdown); the refresh
        token then simply expires on OpenAI's side."""
        with self._lock:
            self._stop_flow()
        session = self._store.load_session()
        if revoke and session is not None and session.refresh_token:
            self._revoke(session)
        self._store.clear_session(forget_host=True)
        self._set_status(SessionStatus(SIGNED_OUT))

    def _revoke(self, session: StoredSession) -> None:
        if self._blocked():
            return
        try:
            with self._http_factory() as client:
                endpoint = client.get(DISCOVERY_URL).json().get("revocation_endpoint")
                if isinstance(endpoint, str) and endpoint.startswith(ISSUER + "/"):
                    client.post(endpoint, data={
                        "token": session.refresh_token,
                        "token_type_hint": "refresh_token",
                        "client_id": session.client_id,
                    })
        except (httpx.HTTPError, ValueError, AttributeError) as error:
            _log.warning("chatgpt session revoke failed error=%s", type(error).__name__)

    def close(self) -> None:
        with self._lock:
            self._stop_flow()
