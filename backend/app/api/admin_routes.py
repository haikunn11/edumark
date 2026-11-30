from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, Field

from backend.app.api.dependencies import get_client_ip, require_admin, require_admin_for_request
from backend.app.core.security import validate_device_uuid
from backend.app.services import auth_service

router = APIRouter(prefix="/admin", tags=["admin"])


class CreateUserRequest(BaseModel):
    email: str = Field(..., max_length=254)
    display_name: str = Field(..., min_length=1, max_length=100)
    role: Literal["admin", "teacher"] = "teacher"
    temporary_password: str
    max_devices: int = Field(default=3, ge=1, le=20)


class PatchUserRequest(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=100)
    role: Literal["admin", "teacher"] | None = None
    status: Literal["active", "disabled"] | None = None
    max_devices: int | None = Field(default=None, ge=1, le=20)


class IpPolicyRequest(BaseModel):
    allowed_cidrs: list[str] = Field(default_factory=list)


@router.get("/users")
def list_users(
    limit: int = Query(default=50, ge=1, le=100),
    cursor: str | None = Query(default=None),
    _: dict = Depends(require_admin),
) -> dict:
    return auth_service.admin_list_users(limit=limit, cursor=cursor)


@router.post("/users", status_code=201)
def create_user(
    payload: CreateUserRequest,
    request: Request,
    actor: dict = Depends(require_admin_for_request),
) -> dict:
    return auth_service.admin_create_user(
        actor=actor,
        email=payload.email,
        display_name=payload.display_name,
        role=payload.role,
        temporary_password=payload.temporary_password,
        max_devices=payload.max_devices,
        client_ip=get_client_ip(request),
    )


@router.get("/users/{user_id}")
def get_user(user_id: str, _: dict = Depends(require_admin)) -> dict:
    return auth_service.admin_get_user_detail(user_id)


@router.patch("/users/{user_id}")
def patch_user(
    user_id: str,
    payload: PatchUserRequest,
    request: Request,
    actor: dict = Depends(require_admin_for_request),
) -> dict:
    return auth_service.admin_patch_user(
        actor=actor,
        user_id=user_id,
        patch=payload.model_dump(exclude_unset=True),
        client_ip=get_client_ip(request),
    )


@router.delete("/users/{user_id}", status_code=204)
def disable_user(
    user_id: str,
    request: Request,
    actor: dict = Depends(require_admin_for_request),
) -> Response:
    auth_service.admin_disable_user(actor=actor, user_id=user_id, client_ip=get_client_ip(request))
    return Response(status_code=204)


@router.put("/users/{user_id}/ip-policy")
def replace_ip_policy(
    user_id: str,
    payload: IpPolicyRequest,
    request: Request,
    actor: dict = Depends(require_admin_for_request),
) -> dict:
    return auth_service.admin_replace_ip_policy(
        actor=actor,
        user_id=user_id,
        allowed_cidrs=payload.allowed_cidrs,
        client_ip=get_client_ip(request),
    )


@router.get("/users/{user_id}/devices")
def list_user_devices(user_id: str, _: dict = Depends(require_admin)) -> dict:
    return auth_service.admin_list_user_devices(user_id)


@router.delete("/users/{user_id}/devices/{device_id}", status_code=204)
def revoke_user_device(
    user_id: str,
    device_id: str,
    request: Request,
    actor: dict = Depends(require_admin_for_request),
) -> Response:
    valid_id = validate_device_uuid(device_id)
    auth_service.revoke_device(
        actor_user_id=actor["user_id"],
        target_user_id=user_id,
        device_id=valid_id,
        client_ip=get_client_ip(request),
    )
    return Response(status_code=204)
