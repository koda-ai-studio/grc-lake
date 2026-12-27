"""Bounded request schemas for accounts, invites, and signup."""

from __future__ import annotations

from pydantic import Field, field_validator

from security_lakehouse.db.models import USER_ROLES
from security_lakehouse.server_routes.schemas.base import EmailStr, IdStr, NameStr, SecretStr, TokenStr
from security_lakehouse.server_routes.schemas.base import StrictModel as _StrictModel


class CreateKeyRequest(_StrictModel):
    user_email: str = Field(min_length=3, max_length=320)
    name: str = Field(default="", max_length=80)
    expires_in_days: int | None = Field(default=None, ge=1, le=3660)


class UpdateUserRequest(_StrictModel):
    role: TokenStr | None = None
    is_active: bool | None = None
    display_name: str | None = Field(default=None, max_length=120)


class SessionFromKeyRequest(_StrictModel):
    api_key: str = Field(min_length=8, max_length=512)


class CreateInviteRequest(_StrictModel):
    email: EmailStr
    role: TokenStr = "contributor"

    @field_validator("role")
    @classmethod
    def _known_role(cls, value: str) -> str:
        if value not in USER_ROLES:
            raise ValueError(f"role must be one of {list(USER_ROLES)}")
        return value


class AcceptInviteRequest(_StrictModel):
    token: SecretStr
    display_name: NameStr = ""


class SignupRequest(_StrictModel):
    org_slug: IdStr
    org_name: NameStr
    admin_email: EmailStr
    admin_name: NameStr = ""
    plan_tier: TokenStr = "starter"
