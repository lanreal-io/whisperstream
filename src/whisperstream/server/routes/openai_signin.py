"""Sign in with ChatGPT routes for the OpenAI enhancement provider.

The session manager owns the OAuth flow and tokens; these routes only start,
cancel and end it, and report its content-free status. Every route refuses in
Lockdown Mode, matching the cloud provider catalog refusal.
"""
from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from ...byok_consent import remove_provider
from ...config_manager import WhisperstreamConfig
from ...openai_chatgpt_session import ChatGptSessionError, ChatGptSessionManager

LOCKDOWN_REFUSAL = {
    "error_code": "lockdown_provider_unavailable",
    "message": "Cloud and remote providers are unavailable in Lockdown Mode.",
}


def _openai_key_remains(cfg: WhisperstreamConfig) -> bool:
    from ...config_manager import _PROVIDER_KEY_SLOT  # noqa: PLC0415

    slot = _PROVIDER_KEY_SLOT.get("openai")
    if slot and getattr(cfg, slot, ""):
        return True
    return (cfg.enhancement_provider or "").lower() == "openai" and bool(cfg.enhancement_api_key)


def register_openai_signin_routes(
    api: FastAPI,
    *,
    current_session: Callable[[], ChatGptSessionManager],
    current_config: Callable[[], WhisperstreamConfig],
    save_config: Callable[[WhisperstreamConfig], None],
    reload_config: Callable[[WhisperstreamConfig], None],
    locked: Callable[[], bool],
) -> None:
    def refused() -> JSONResponse:
        return JSONResponse(status_code=403, content=LOCKDOWN_REFUSAL)

    @api.get("/api/enhancement/openai/sign-in")
    async def get_signin_status():
        session = current_session()
        if locked() and session.status().get("state") == "pending":
            # Managed Lockdown can arrive without the enable route; never
            # report a sign-in that can no longer finish.
            session.cancel()
        status = session.status()
        status["locked"] = locked()
        return status

    @api.post("/api/enhancement/openai/sign-in")
    async def start_signin():
        if locked():
            return refused()
        try:
            url = current_session().start()
        except ChatGptSessionError as error:
            return JSONResponse(status_code=503, content={"error_code": error.kind})
        except OSError:
            return JSONResponse(status_code=503, content={"error_code": "listener_unavailable"})
        return {"authorize_url": url, **current_session().status()}

    @api.post("/api/enhancement/openai/sign-in/cancel")
    async def cancel_signin():
        current_session().cancel()
        return current_session().status()

    @api.get("/api/enhancement/openai/models")
    async def account_models():
        """Models the signed-in ChatGPT account can use (never a key request)."""
        if locked():
            return refused()
        import asyncio

        import httpx

        from ...openai_chatgpt_responses import ChatGptPlanFailure, list_account_models
        from ...openai_chatgpt_session import ChatGptSessionError

        session = current_session()
        try:
            token = await asyncio.to_thread(session.access_token)
        except ChatGptSessionError as error:
            return JSONResponse(status_code=409, content={"error_code": error.kind})
        try:
            async with httpx.AsyncClient(timeout=10.0, trust_env=False, follow_redirects=False) as client:
                models = await list_account_models(client, token)
        except ChatGptPlanFailure as failure:
            if failure.error_code == "expired":
                session.mark_expired()
            return JSONResponse(status_code=409, content={"error_code": failure.error_code})
        except Exception:  # noqa: BLE001 - any other failure falls back to the catalog
            models = []
        return {"models": models, "source": "account" if models else "catalog"}

    @api.post("/api/enhancement/openai/sign-out")
    async def sign_out():
        # Allowed under Lockdown as a local-only delete: nothing is sent, so
        # the session can always be removed from the device.
        import asyncio

        revoke = not locked()
        await asyncio.to_thread(lambda: current_session().sign_out(revoke=revoke))
        cfg = deepcopy(current_config())
        removed = 0
        if not _openai_key_remains(cfg):
            # Same contract as remove-key: ending the last OpenAI credential
            # revokes consent so a later connection asks again.
            removed = remove_provider("openai")
        # The connect choice stays on ChatGPT plan so the card offers
        # "Continue with ChatGPT" again; only an active ChatGPT route stops.
        if (
            (cfg.enhancement_provider or "").lower() == "openai"
            and cfg.enhancement_openai_auth == "chatgpt"
            and cfg.enhancement_enabled
        ):
            cfg.enhancement_enabled = False
            cfg.validate()
            save_config(cfg)
            reload_config(cfg)
        return {"status": "ok", "consent_records_removed": removed, **current_session().status()}
