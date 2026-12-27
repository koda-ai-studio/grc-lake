"""Hosted-plan pricing, signup, usage, invites, and SCIM discovery."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from security_lakehouse import api_v1
from security_lakehouse.auth.dependencies import get_session, require_scope
from security_lakehouse.auth.rbac import Identity
from security_lakehouse.server_routes.payloads import _params
from security_lakehouse.server_routes.schemas.accounts import AcceptInviteRequest, CreateInviteRequest, SignupRequest

_require_admin = require_scope("auth_admin")
_require_read = require_scope("read")


def build_hosted_router() -> APIRouter:
    """Build the hosted-plan routes, which report 501 when hosting is disabled."""
    router = APIRouter()

    @router.get("/api/v1/platform/pricing", tags=["commercial"])
    def platform_pricing() -> JSONResponse:
        from security_lakehouse.commercial import pricing as pricing_services

        return JSONResponse(api_v1.envelope("platform.pricing", pricing_services.pricing_payload()))

    @router.post("/api/v1/signup", status_code=status.HTTP_201_CREATED, tags=["commercial"])
    def self_serve_signup(
        request: Request,
        body: SignupRequest,
        session: Session = Depends(get_session),
    ) -> JSONResponse:
        from security_lakehouse.commercial import signup as signup_services

        if not signup_services.self_serve_signup_enabled():
            raise HTTPException(
                status_code=status.HTTP_501_NOT_IMPLEMENTED,
                detail="self-serve signup requires GRC_LAKE_COMMERCIAL_HOSTED=1 and GRC_LAKE_SELF_SERVE_SIGNUP=1",
            )
        secret = request.headers.get("X-GRC-Lake-Signup-Secret")
        if secret is None:
            secret = request.headers.get("X-TrustOps-Signup-Secret")
        if not signup_services.verify_signup_secret(secret):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="invalid signup secret")
        try:
            data = signup_services.create_workspace(
                session,
                org_slug=body.org_slug,
                org_name=body.org_name,
                admin_email=body.admin_email,
                admin_name=body.admin_name,
                plan_tier=body.plan_tier,
            )
        except ValueError as exc:
            detail = str(exc)
            if "GRC_LAKE_" in detail or "self-serve signup requires" in detail:
                raise HTTPException(status_code=status.HTTP_501_NOT_IMPLEMENTED, detail=detail) from exc
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail) from exc
        session.commit()
        return JSONResponse(api_v1.envelope("signup", data), status_code=status.HTTP_201_CREATED)

    @router.get("/api/v1/platform/features", tags=["commercial"])
    def platform_features(identity: Identity = Depends(_require_read)) -> JSONResponse:
        """Which commercial surfaces this server serves, so clients probe once instead of collecting 501s."""
        from security_lakehouse.commercial.billing import billing_enabled
        from security_lakehouse.commercial.email import commercial_hosted_enabled
        from security_lakehouse.commercial.scim import scim_enabled

        hosted = commercial_hosted_enabled()
        data = {
            "commercial_hosted": hosted,
            "plan_usage": hosted,
            "billing": billing_enabled(),
            "scim": scim_enabled(),
        }
        return JSONResponse(api_v1.envelope("platform.features", data))

    @router.get("/api/v1/platform/usage", tags=["commercial"])
    def platform_usage(
        identity: Identity = Depends(_require_admin),
        session: Session = Depends(get_session),
    ) -> JSONResponse:
        from security_lakehouse.commercial import limits as limit_services
        from security_lakehouse.commercial.email import commercial_hosted_enabled
        from security_lakehouse.db.models import Tenant

        if not commercial_hosted_enabled():
            raise HTTPException(
                status_code=status.HTTP_501_NOT_IMPLEMENTED, detail="plan usage requires commercial hosting"
            )
        tenant = session.get(Tenant, identity.tenant_id)
        if tenant is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="tenant not found")
        return JSONResponse(api_v1.envelope("platform.usage", limit_services.usage_summary(session, tenant=tenant)))

    @router.get("/api/v1/invites", tags=["commercial"])
    def list_invites_route(
        request: Request,
        identity: Identity = Depends(_require_admin),
        session: Session = Depends(get_session),
    ) -> JSONResponse:
        from security_lakehouse.commercial import invites as invite_services

        params = _params(request)
        limit_raw = (params.get("limit") or ["100"])[0]
        try:
            limit = int(limit_raw)
        except ValueError:
            limit = 100
        rows = invite_services.list_invites(session, tenant_id=identity.tenant_id, limit=limit)
        data = [invite_services.invite_to_dict(row) for row in rows]
        return JSONResponse(api_v1.envelope("invites", data, meta={"count": len(data)}))

    @router.post("/api/v1/invites", status_code=status.HTTP_201_CREATED, tags=["commercial"])
    def create_invite_route(
        body: CreateInviteRequest,
        identity: Identity = Depends(_require_admin),
        session: Session = Depends(get_session),
    ) -> JSONResponse:
        from security_lakehouse.commercial import invites as invite_services
        from security_lakehouse.commercial.limits import UsageLimitError

        try:
            row, _token = invite_services.create_invite(
                session,
                tenant_id=identity.tenant_id,
                email=body.email,
                role=body.role,
                invited_by=identity.email,
            )
        except UsageLimitError as exc:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
        except ValueError as exc:
            detail = str(exc)
            code = (
                status.HTTP_501_NOT_IMPLEMENTED
                if "GRC_LAKE_COMMERCIAL_HOSTED" in detail
                else status.HTTP_400_BAD_REQUEST
            )
            raise HTTPException(status_code=code, detail=detail) from exc
        session.commit()
        return JSONResponse(
            api_v1.envelope("invites", invite_services.invite_to_dict(row)),
            status_code=status.HTTP_201_CREATED,
        )

    @router.post("/api/v1/invites/accept", tags=["commercial"])
    def accept_invite_route(body: AcceptInviteRequest, session: Session = Depends(get_session)) -> JSONResponse:
        from security_lakehouse.commercial import invites as invite_services
        from security_lakehouse.commercial.limits import UsageLimitError

        try:
            data = invite_services.accept_invite(session, token=body.token, display_name=body.display_name)
        except UsageLimitError as exc:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
        except invite_services.InviteConflictError as exc:
            session.rollback()
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
        except invite_services.InviteExpiredError as exc:
            session.commit()
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        except ValueError as exc:
            detail = str(exc)
            if "GRC_LAKE_COMMERCIAL_HOSTED" in detail:
                raise HTTPException(status_code=status.HTTP_501_NOT_IMPLEMENTED, detail=detail) from exc
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail) from exc
        session.commit()
        return JSONResponse(api_v1.envelope("invites.accept", data))

    @router.get("/api/v1/platform/scim", tags=["commercial"])
    def scim_platform_config(identity: Identity = Depends(_require_admin)) -> JSONResponse:
        from security_lakehouse.commercial import scim as scim_services

        return JSONResponse(api_v1.envelope("platform.scim", scim_services.scim_config()))

    return router
