"""Current identity, API keys, tenant users, and API-key browser sessions."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from security_lakehouse import api_v1
from security_lakehouse.auth.api_key_session import ApiKeySessionError, exchange_api_key_for_browser_session
from security_lakehouse.auth.dependencies import get_session, require_scope
from security_lakehouse.auth.rbac import Identity, scopes_for_role
from security_lakehouse.auth.sessions import SESSION_COOKIE, encode_session_cookie
from security_lakehouse.db import repository
from security_lakehouse.execution_mode import server_execution
from security_lakehouse.server_routes.payloads import _page_window, _params
from security_lakehouse.server_routes.schemas.accounts import CreateKeyRequest, SessionFromKeyRequest, UpdateUserRequest

_require_admin = require_scope("auth_admin")
_require_read = require_scope("read")


def build_accounts_router(*, cookie_secure: bool) -> APIRouter:
    """Build the identity, key, and user administration routes."""
    router = APIRouter()

    @router.get("/api/v1/auth/whoami")
    def whoami(identity: Identity = Depends(_require_read)) -> JSONResponse:
        from security_lakehouse.cloud_linking import link_delegation

        with server_execution(identity.tenant_id):
            delegation = link_delegation()
        return JSONResponse(
            api_v1.envelope(
                "auth.whoami",
                {
                    "user_id": identity.user_id,
                    "tenant_id": identity.tenant_id,
                    "email": identity.email,
                    "role": identity.role,
                    "scopes": sorted(identity.scopes),
                    "auth_method": identity.auth_method,
                    # Connector forms need these to ask for delegated access and
                    # suggest env-var names the hosted secret-ref policy accepts.
                    "hosted": delegation["required"],
                    "secret_ref_prefix": delegation["secret_ref_prefix"],
                },
            )
        )

    @router.get("/api/v1/auth/keys")
    def list_keys(
        identity: Identity = Depends(_require_admin),
        session: Session = Depends(get_session),
    ) -> JSONResponse:
        keys = repository.list_api_keys(session, tenant_id=identity.tenant_id)
        rows = [
            {
                "id": key.id,
                "name": key.name,
                "prefix": key.prefix,
                "user_email": key.user.email,
                "role": key.role,
                "created_at": key.created_at.isoformat() if key.created_at else None,
                "last_used_at": key.last_used_at.isoformat() if key.last_used_at else None,
                "expires_at": key.expires_at.isoformat() if key.expires_at else None,
                "revoked": key.revoked_at is not None,
            }
            for key in keys
        ]
        return JSONResponse(api_v1.envelope("auth.keys", rows, meta={"count": len(rows)}))

    @router.post("/api/v1/auth/keys", status_code=status.HTTP_201_CREATED)
    def create_key(
        body: CreateKeyRequest,
        identity: Identity = Depends(_require_admin),
        session: Session = Depends(get_session),
    ) -> JSONResponse:
        user = repository.get_user_by_email(session, tenant_id=identity.tenant_id, email=body.user_email)
        if user is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="user not found in tenant")
        if user.id != identity.user_id:
            raise HTTPException(status_code=403, detail="API keys can only be issued for the authenticated user")
        from security_lakehouse.commercial.limits import UsageLimitError, assert_within_limit
        from security_lakehouse.db.models import Tenant

        tenant = session.get(Tenant, identity.tenant_id)
        if tenant is not None:
            try:
                assert_within_limit(session, tenant=tenant, resource="api_keys")
            except UsageLimitError as exc:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
        expires_at = None
        if body.expires_in_days is not None:
            expires_at = datetime.now(UTC) + timedelta(days=body.expires_in_days)
        key, token = repository.create_api_key(
            session, tenant_id=identity.tenant_id, user_id=user.id, name=body.name, expires_at=expires_at
        )
        session.commit()
        return JSONResponse(
            api_v1.envelope(
                "auth.keys",
                {
                    "id": key.id,
                    "name": key.name,
                    "prefix": key.prefix,
                    "user_email": user.email,
                    "role": key.role,
                    "created_at": key.created_at.isoformat() if key.created_at else None,
                    "last_used_at": key.last_used_at.isoformat() if key.last_used_at else None,
                    "expires_at": key.expires_at.isoformat() if key.expires_at else None,
                    "revoked": key.revoked_at is not None,
                    "token": token,
                },
            ),
            status_code=status.HTTP_201_CREATED,
        )

    @router.delete("/api/v1/auth/keys/{key_id}")
    def revoke_key(
        key_id: str,
        identity: Identity = Depends(_require_admin),
        session: Session = Depends(get_session),
    ) -> JSONResponse:
        revoked = repository.revoke_api_key(session, tenant_id=identity.tenant_id, key_id=key_id, now=datetime.now(UTC))
        if not revoked:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="key not found or already revoked")
        session.commit()
        return JSONResponse(api_v1.envelope("auth.keys", {"id": key_id, "revoked": True}))

    @router.get("/api/v1/auth/users")
    def list_users(
        request: Request,
        identity: Identity = Depends(_require_admin),
        session: Session = Depends(get_session),
    ) -> JSONResponse:
        from security_lakehouse.auth.users_admin import list_tenant_users, user_to_dict

        limit, offset = _page_window(_params(request))
        data = [user_to_dict(row) for row in list_tenant_users(session, tenant_id=identity.tenant_id)]
        return JSONResponse(
            api_v1.collection_page_response(
                "auth.users",
                data[offset : offset + limit],
                count=len(data),
                limit=limit,
                offset=offset,
                sort=None,
                filters={},
            )
        )

    @router.patch("/api/v1/auth/users/{user_id}")
    def update_user(
        user_id: str,
        body: UpdateUserRequest,
        identity: Identity = Depends(_require_admin),
        session: Session = Depends(get_session),
    ) -> JSONResponse:
        from security_lakehouse.auth.users_admin import (
            UserAdminError,
            UserNotFoundError,
            update_tenant_user,
            user_to_dict,
        )

        try:
            row = update_tenant_user(
                session,
                tenant_id=identity.tenant_id,
                user_id=user_id,
                actor_user_id=identity.user_id,
                role=body.role,
                is_active=body.is_active,
                display_name=body.display_name,
            )
        except UserNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except UserAdminError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        session.commit()
        return JSONResponse(api_v1.envelope("auth.users", user_to_dict(row)))

    @router.post("/api/v1/auth/session-from-key")
    def session_from_key(
        body: SessionFromKeyRequest,
        session: Session = Depends(get_session),
    ) -> JSONResponse:
        """Exchange a valid API key for a browser session cookie."""
        try:
            user, sess_token = exchange_api_key_for_browser_session(session, raw_token=body.api_key)
        except ApiKeySessionError as exc:
            detail = str(exc)
            code = status.HTTP_403_FORBIDDEN if detail == "user is disabled" else status.HTTP_401_UNAUTHORIZED
            raise HTTPException(status_code=code, detail=detail) from exc
        session.commit()
        response = JSONResponse(
            api_v1.envelope(
                "auth.session",
                {
                    "user_id": user.id,
                    "tenant_id": user.tenant_id,
                    "email": user.email,
                    "role": user.role,
                    "scopes": sorted(scopes_for_role(user.role)),
                },
            )
        )
        response.set_cookie(
            SESSION_COOKIE,
            encode_session_cookie(sess_token),
            httponly=True,
            secure=cookie_secure,
            samesite="lax",
            path="/",
        )
        return response

    return router
