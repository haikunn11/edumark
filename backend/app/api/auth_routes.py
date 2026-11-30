from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field

from backend.app.api.dependencies import (
    get_client_ip,
    require_session_allow_pwd_change,
    require_session_mutation_allow_pwd_change,
    require_teacher_or_admin,
    require_teacher_or_admin_for_request,
)
from backend.app.core.config import settings
from backend.app.core.security import validate_device_uuid
from backend.app.services import auth_service

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginRequest(BaseModel):
    email: str = Field(..., max_length=254)
    password: str
    device_id: str
    device_label: str = Field(default="Trình duyệt", max_length=80)


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str


@router.post("/login")
def login(payload: LoginRequest, request: Request, response: Response) -> dict:
    client_ip = get_client_ip(request)
    res = auth_service.login_user(
        email=payload.email,
        password=payload.password,
        device_id=payload.device_id,
        device_label=payload.device_label,
        client_ip=client_ip,
    )
    response.set_cookie(
        key=settings.SESSION_COOKIE_NAME,
        value=res["session_secret"],
        httponly=True,
        secure=settings.is_cookie_secure,
        samesite="lax",
        path="/",
        max_age=settings.SESSION_ABSOLUTE_DAYS * 86400,
    )
    return {
        "user": res["user"],
        "csrf_token": res["csrf_token"],
        "session_expires_at": res["session_expires_at"],
    }


@router.post("/logout", status_code=204)
def logout(
    request: Request,
    response: Response,
    session: dict = Depends(require_session_mutation_allow_pwd_change),
) -> Response:
    auth_service.logout_session(session["session_id"], session["user_id"], get_client_ip(request))
    response.delete_cookie(key=settings.SESSION_COOKIE_NAME, path="/")
    return Response(status_code=204)


@router.get("/me")
def get_me(session: dict = Depends(require_session_allow_pwd_change)) -> dict:
    return {
        "user": {
            "user_id": session["user_id"],
            "email": session["email"],
            "display_name": session["display_name"],
            "role": session["role"],
            "must_change_password": session["must_change_password"],
        },
        "session_expires_at": session["session_expires_at"],
    }


@router.post("/password", status_code=204)
def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    session: dict = Depends(require_session_mutation_allow_pwd_change),
) -> Response:
    auth_service.change_own_password(
        user_id=session["user_id"],
        email_normalized=session["email"],
        current_session_id=session["session_id"],
        current_password=payload.current_password,
        new_password=payload.new_password,
        client_ip=get_client_ip(request),
    )
    return Response(status_code=204)


@router.get("/devices")
def list_devices(session: dict = Depends(require_teacher_or_admin)) -> dict:
    return auth_service.list_own_devices(
        user_id=session["user_id"],
        current_device_id=session.get("device_id", ""),
        max_devices=session.get("max_devices", 3),
    )


@router.delete("/devices/{device_id}", status_code=204)
def revoke_own_device(
    device_id: str,
    request: Request,
    session: dict = Depends(require_teacher_or_admin_for_request),
) -> Response:
    valid_id = validate_device_uuid(device_id)
    auth_service.revoke_device(
        actor_user_id=session["user_id"],
        target_user_id=session["user_id"],
        device_id=valid_id,
        client_ip=get_client_ip(request),
    )
    return Response(status_code=204)
