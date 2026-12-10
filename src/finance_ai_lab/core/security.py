import hmac
import re
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated

from fastapi import Depends, Header, HTTPException, status
from pydantic import SecretStr

from finance_ai_lab.core.config import Settings, get_settings


class ActorRole(StrEnum):
    MAKER = "MAKER"  # Creates invoice / service request drafts
    CHECKER = "CHECKER"  # Finance reviewer / approver (subject to SoD)
    ADMIN = "ADMIN"  # System / finance admin
    N8N_BOT = "N8N_BOT"  # Automation service account (never allowed to approve)


class ApiClient(StrEnum):
    N8N = "N8N"  # Automation engine: always acts as N8N_BOT
    PORTAL = "PORTAL"  # Internal portal/BFF that already authenticated a human user


N8N_ACTOR_ID = "svc-n8n"
PORTAL_ROLES = frozenset({ActorRole.MAKER, ActorRole.CHECKER, ActorRole.ADMIN})
ACTOR_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:@-]{1,64}\Z")


@dataclass(frozen=True)
class ActorContext:
    actor_id: str
    role: ActorRole


SettingsDep = Annotated[Settings, Depends(get_settings)]


def _key_matches(provided: bytes, expected: SecretStr) -> bool:
    # Compare bytes: str compare_digest raises TypeError on non-ASCII header values.
    return hmac.compare_digest(provided, expected.get_secret_value().encode("utf-8"))


def authenticate_client(
    settings: SettingsDep,
    x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
) -> ApiClient:
    """Constant-time service-to-service API key check; the key identifies the client."""
    provided = (x_api_key or "").encode("utf-8")
    # Evaluate both comparisons so timing does not reveal which key was close.
    is_n8n = _key_matches(provided, settings.n8n_api_key)
    is_portal = _key_matches(provided, settings.portal_api_key)
    if is_n8n:
        return ApiClient.N8N
    if is_portal:
        return ApiClient.PORTAL
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail={"code": "UNAUTHORIZED_API_KEY", "message": "Invalid or missing X-API-Key"},
    )


def get_actor(
    client: Annotated[ApiClient, Depends(authenticate_client)],
    x_actor_id: Annotated[str | None, Header(alias="X-Actor-Id")] = None,
    x_actor_role: Annotated[str | None, Header(alias="X-Actor-Role")] = None,
) -> ActorContext:
    """Resolves the actor. n8n cannot choose its role; only the portal forwards a user.

    Production: the portal would forward a signed SSO/OIDC token instead of plain headers.
    """
    if client is ApiClient.N8N:
        return ActorContext(actor_id=N8N_ACTOR_ID, role=ActorRole.N8N_BOT)

    actor_id = (x_actor_id or "").strip(" ")
    if not actor_id or not x_actor_role:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "code": "MISSING_ACTOR_HEADERS",
                "message": "X-Actor-Id and X-Actor-Role are required",
            },
        )
    if not ACTOR_ID_PATTERN.fullmatch(actor_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "INVALID_ACTOR_ID",
                "message": "X-Actor-Id must be 1-64 characters matching [A-Za-z0-9._:@-]",
            },
        )
    role: ActorRole | None
    try:
        role = ActorRole(x_actor_role.strip().upper())
    except ValueError:
        role = None
    if role is None or role not in PORTAL_ROLES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "INVALID_ACTOR_ROLE", "message": f"Unsupported role: {x_actor_role}"},
        )
    return ActorContext(actor_id=actor_id, role=role)


def require_roles(*allowed: ActorRole) -> Callable[..., ActorContext]:
    """Modern FastAPI RBAC dependency factory using Annotated dependencies."""

    def _checker(actor: Annotated[ActorContext, Depends(get_actor)]) -> ActorContext:
        if actor.role not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "FORBIDDEN_ROLE",
                    "message": f"Role {actor.role.value} is not allowed for this operation",
                },
            )
        return actor

    return _checker
