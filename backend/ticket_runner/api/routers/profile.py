"""The signed-in person's notification email, and the confirmation link sent to a new address."""

from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from ...db import Connection
from ..deps import SIGNED_IN, ApiError, Db, WebUser, ok
from ..forms import read_body, text
from ..openapi import ANY, PUBLIC, PUBLIC_OP, SIGNED_IN_ERRORS, describe
from .. import schemas as s
from ..schemas import json_body

router = APIRouter(prefix="/api/profile", tags=["session"], dependencies=SIGNED_IN, responses=SIGNED_IN_ERRORS)
confirm_router = APIRouter(prefix="/api/profile", tags=["session"])


@router.post("/email", summary="Set the email used for notifications", response_model=s.NoticeOut,
             openapi_extra=json_body(s.NotifyEmailIn),
             description=describe(ANY, "Browser session only. Empty clears it and falls back to the public GitHub email. "
                                       "A new address is used only after the person opens the link sent to it."))
async def profile_email_set(request: Request, db: Connection = Db, user: dict = WebUser):
    from ...services.email import resend_enabled
    from ...services.users import profile_email_state, request_notify_email

    body, _ = await read_body(request)
    try:
        updated = request_notify_email(db, user, text(body, "email"))
    except ValueError as e:
        raise ApiError(400, str(e)) from None
    state = profile_email_state(updated)
    if text(body, "email").strip() == "":
        notice = "Notification email cleared. Mail uses the public GitHub email when there is one."
    elif not resend_enabled():
        notice = "Saved. This server is not sending email, so the confirmation link was not sent."
    else:
        notice = "Check that inbox for a confirmation link. It is valid for 24 hours."
    return ok({**state, "notice": notice})


@confirm_router.get("/email/confirm", summary="Confirm a notification email", openapi_extra=PUBLIC_OP,
                    description=describe(PUBLIC, "Opens from the link in the confirmation message. Redirects to the profile."))
def profile_email_confirm(token: str = "", db: Connection = Db):
    from ...services.users import confirm_notify_email

    try:
        confirm_notify_email(db, token)
    except ValueError as e:
        return RedirectResponse("/profile?" + urlencode({"email": "error", "error": str(e)}), status_code=303)
    return RedirectResponse("/profile?" + urlencode({"email": "confirmed"}), status_code=303)
