import os
from urllib.parse import parse_qsl

from fastapi import APIRouter, HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool

from slotsure.channels.twilio_sandbox import verify_twilio_signature
from slotsure.db.pool import get_connection
from slotsure.desk.service import store_inbound_message

router = APIRouter()


@router.post("/webhooks/twilio")
async def receive_twilio_webhook(request: Request) -> Response:
    # Parse Twilio's URL-encoded form body for signature checks and message fields.
    raw_body = (await request.body()).decode("utf-8")
    params = dict(parse_qsl(raw_body, keep_blank_values=True))

    public_base_url = os.environ.get("PUBLIC_BASE_URL")
    # Use the configured public URL when proxies affect the incoming request URL.
    signed_url = (
        f"{public_base_url.rstrip('/')}/webhooks/twilio"
        if public_base_url
        else str(request.url)
    )
    signature = request.headers.get("X-Twilio-Signature", "")
    auth_token = os.environ.get("TWILIO_AUTH_TOKEN", "")

    # Verify the request signature to confirm it's from Twilio.
    if not verify_twilio_signature(
        signed_url,
        params,
        signature,
        auth_token,
    ):
        raise HTTPException(
            status_code=403,
            detail="Invalid Twilio signature",
        )

    message_sid = params.get("MessageSid")
    raw_from = params.get("From")
    if not message_sid or not raw_from:
        raise HTTPException(
            status_code=400,
            detail="Missing MessageSid or From",
        )

    # Normalize the 'From' number by removing the 'whatsapp:' prefix.
    phone_e164 = raw_from.removeprefix("whatsapp:")
    body = (params.get("Body") or "").strip()
    profile_name = params.get("ProfileName") or None

    # Dispatch the message to be stored in the database.
    await run_in_threadpool(
        _store_whatsapp, message_sid, phone_e164, body, profile_name
    )
    return Response(content="<Response></Response>", media_type="application/xml")


def _store_whatsapp(message_sid: str, phone: str, body: str, name: str | None) -> None:
    with get_connection() as conn:
        store_inbound_message(
            conn,
            channel="twilio_whatsapp",
            phone=phone,
            name=name,
            body=body,
            message_sid=message_sid,
        )
