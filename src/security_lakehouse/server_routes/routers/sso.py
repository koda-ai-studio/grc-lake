"""OIDC and SAML sign-in, logout, and sign-in method discovery."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from secrets import token_urlsafe

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy.orm import Session
from starlette.datastructures import State

from security_lakehouse import api_v1
from security_lakehouse.auth.dependencies import get_session
from security_lakehouse.auth.oidc import OIDCLoginError, complete_oidc_login
from security_lakehouse.auth.presentation import build_auth_methods_payload
from security_lakehouse.auth.saml import (
    SAML_REQUEST_COOKIE,
    SAML_REQUEST_MAX_AGE_SECONDS,
    SAMLLoginError,
    complete_saml_login,
    decode_saml_request_id,
    email_from_saml_assertion,
    encode_saml_request_id,
    groups_from_saml_assertion,
    saml_request_data,
)
from security_lakehouse.auth.sessions import SESSION_COOKIE, decode_session_cookie, encode_session_cookie
from security_lakehouse.db import repository
from security_lakehouse.runtime_environment import runtime_env


def build_sso_router(*, app_state: State, cookie_secure: bool) -> APIRouter:
    """Build the sign-in routes from the identity providers configured on ``app_state``."""
    router = APIRouter()

    # --- SSO (OIDC) ---
    @router.get("/api/v1/auth/login")
    async def sso_login(request: Request):
        if app_state.oauth is None:
            raise HTTPException(status_code=status.HTTP_501_NOT_IMPLEMENTED, detail="OIDC SSO is not configured")
        redirect_uri = runtime_env().get("GRC_LAKE_OIDC_REDIRECT_URL") or str(request.url_for("sso_callback"))
        from security_lakehouse.auth.return_path import console_return_path

        state = token_urlsafe(32)
        targets = request.session.setdefault("console_return_paths", {})
        while len(targets) >= 8:
            targets.pop(next(iter(targets)))
        targets[state] = console_return_path(request.query_params.get("return_to"))
        while len(targets) > 1 and len(json.dumps(targets)) > 2200:
            targets.pop(next(iter(targets)))
        return await app_state.oauth.oidc.authorize_redirect(request, redirect_uri, state=state)

    @router.get("/api/v1/auth/callback", name="sso_callback")
    async def sso_callback(request: Request, session: Session = Depends(get_session)):
        if app_state.oauth is None:
            raise HTTPException(status_code=status.HTTP_501_NOT_IMPLEMENTED, detail="OIDC SSO is not configured")
        from security_lakehouse.auth.return_path import console_return_path

        targets = request.session.get("console_return_paths", {})
        try:
            token = await app_state.oauth.oidc.authorize_access_token(request)
        except Exception:  # noqa: BLE001 - authlib surfaces several OAuth error types
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="OIDC token exchange failed") from None
        email = (token.get("userinfo") or {}).get("email", "")
        email_verified = (token.get("userinfo") or {}).get("email_verified")
        userinfo = token.get("userinfo") or {}
        from security_lakehouse.auth.idp_roles import extract_claim_values

        oidc_config = app_state.oidc_config
        claim_values = extract_claim_values(userinfo, oidc_config.role_claim) if oidc_config else []
        try:
            _user, sess_token = complete_oidc_login(
                session,
                config=oidc_config,
                email=email,
                email_verified=email_verified,
                idp_claim_values=claim_values,
            )
        except OIDCLoginError:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="OIDC login rejected") from None
        session.commit()
        target = targets.pop(request.query_params.get("state", ""), None)
        response = RedirectResponse(url=console_return_path(target), status_code=status.HTTP_302_FOUND)
        response.set_cookie(
            SESSION_COOKIE,
            encode_session_cookie(sess_token),
            httponly=True,
            secure=cookie_secure,
            samesite="lax",
            path="/",
        )
        return response

    @router.post("/api/v1/auth/logout")
    def sso_logout(request: Request, session: Session = Depends(get_session)) -> JSONResponse:
        cookie_raw = request.cookies.get(SESSION_COOKIE)
        if cookie_raw:
            session_token = decode_session_cookie(cookie_raw)
            if session_token:
                repository.revoke_user_session(session, session_token, now=datetime.now(UTC))
                session.commit()
        response = JSONResponse(api_v1.envelope("auth.logout", {"ok": True}))
        response.delete_cookie(SESSION_COOKIE, path="/")
        return response

    # --- SSO (SAML) ---
    @router.get("/api/v1/auth/saml/login")
    def saml_login(request: Request):
        if app_state.saml_config is None:
            raise HTTPException(status_code=status.HTTP_501_NOT_IMPLEMENTED, detail="SAML SSO is not configured")
        auth = app_state.saml_auth_factory(
            app_state.saml_config,
            saml_request_data(
                scheme=request.url.scheme,
                host=request.url.netloc,
                port=request.url.port,
                path=request.url.path,
                query=dict(request.query_params),
            ),
        )
        response = RedirectResponse(url=auth.login(), status_code=status.HTTP_302_FOUND)
        # The IdP returns the user with a cross-site POST, which drops a Lax cookie.
        response.set_cookie(
            SAML_REQUEST_COOKIE,
            encode_saml_request_id(auth.get_last_request_id()),
            max_age=SAML_REQUEST_MAX_AGE_SECONDS,
            httponly=True,
            secure=True,
            samesite="none",
            path="/api/v1/auth/saml",
        )
        return response

    @router.get("/api/v1/auth/saml/metadata")
    def saml_metadata(request: Request):
        if app_state.saml_config is None:
            raise HTTPException(status_code=status.HTTP_501_NOT_IMPLEMENTED, detail="SAML SSO is not configured")
        auth = app_state.saml_auth_factory(
            app_state.saml_config,
            saml_request_data(
                scheme=request.url.scheme,
                host=request.url.netloc,
                port=request.url.port,
                path=request.url.path,
                query=dict(request.query_params),
            ),
        )
        metadata = auth.get_settings().get_sp_metadata()
        errors = auth.get_settings().validate_metadata(metadata)
        if errors:
            raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="invalid SAML metadata")
        return HTMLResponse(metadata, media_type="application/xml")

    @router.post("/api/v1/auth/saml/acs")
    async def saml_acs(request: Request, session: Session = Depends(get_session)):
        if app_state.saml_config is None:
            raise HTTPException(status_code=status.HTTP_501_NOT_IMPLEMENTED, detail="SAML SSO is not configured")
        body = await request.body()
        auth = app_state.saml_auth_factory(
            app_state.saml_config,
            saml_request_data(
                scheme=request.url.scheme,
                host=request.url.netloc,
                port=request.url.port,
                path=request.url.path,
                query=dict(request.query_params),
                body=body,
            ),
        )
        saml_config = app_state.saml_config
        request_id = decode_saml_request_id(request.cookies.get(SAML_REQUEST_COOKIE))
        if request_id is None and not saml_config.allow_idp_initiated:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="SAML response rejected")
        auth.process_response(request_id=request_id)
        errors = auth.get_errors()
        if errors or not auth.is_authenticated():
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="SAML response rejected")
        # python3-saml only compares InResponseTo when the response carries one.
        if request_id is not None and auth.get_last_response_in_response_to() != request_id:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="SAML response rejected")
        assertion_id = auth.get_last_assertion_id()
        if not assertion_id or not await run_in_threadpool(
            app_state.saml_replay_cache.check_and_store,
            str(assertion_id),
            not_on_or_after=auth.get_last_assertion_not_on_or_after(),
            issuer=saml_config.idp_entity_id,
        ):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="SAML response rejected")
        try:
            claim_values = groups_from_saml_assertion(
                auth,
                attribute_name=saml_config.role_attribute,
            )
            _user, sess_token = complete_saml_login(
                session,
                config=saml_config,
                email=email_from_saml_assertion(auth),
                idp_claim_values=claim_values,
            )
        except SAMLLoginError:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="SAML login rejected") from None
        session.commit()
        response = RedirectResponse(url="/console", status_code=status.HTTP_302_FOUND)
        response.delete_cookie(SAML_REQUEST_COOKIE, path="/api/v1/auth/saml", secure=True, samesite="none")
        response.set_cookie(
            SESSION_COOKIE,
            encode_session_cookie(sess_token),
            httponly=True,
            secure=cookie_secure,
            samesite="lax",
            path="/",
        )
        return response

    # --- auth surface ---
    @router.get("/api/v1/auth/methods")
    def auth_methods() -> JSONResponse:
        return JSONResponse(
            api_v1.envelope(
                "auth.methods",
                build_auth_methods_payload(
                    require_auth=bool(app_state.require_auth),
                    oidc_config=app_state.oidc_config,
                    saml_config=app_state.saml_config,
                ),
            )
        )

    return router
