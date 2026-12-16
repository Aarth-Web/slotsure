import base64
import hmac
import json
import os

import httpx

from .base import ChannelAdapter


def verify_twilio_signature(
    url: str,
    params: dict[str, str],
    signature: str,
    auth_token: str | None = None,
) -> bool:
    if not signature or not auth_token:
        return False

    signed_text = url + "".join(
        f"{key}{params[key]}" for key in sorted(params)
    )
    digest = hmac.new(
        auth_token.encode("utf-8"),
        signed_text.encode("utf-8"),
        digestmod="sha1",
    ).digest()

    expected = base64.b64encode(digest)
    return hmac.compare_digest(expected, signature.encode("utf-8"))


class TwilioSandboxAdapter(ChannelAdapter):
    def __init__(
        self,
        account_sid: str | None = None,
        auth_token: str | None = None,
        from_number: str | None = None,
        content_sid: str | None = None,
        use_content_variables: bool | None = None,
    ) -> None:
        self.account_sid = (
            account_sid
            if account_sid is not None
            else os.environ["TWILIO_ACCOUNT_SID"]
        )
        self.auth_token = (
            auth_token
            if auth_token is not None
            else os.environ["TWILIO_AUTH_TOKEN"]
        )
        self.from_number = (
            from_number
            if from_number is not None
            else os.environ["TWILIO_WHATSAPP_FROM"]
        )
        self.content_sid = (
            content_sid
            if content_sid is not None
            else (os.environ.get("TWILIO_CONTENT_SID") or None)
        )
        if use_content_variables is not None:
            self.use_content_variables = use_content_variables
        else:
            flag = os.environ.get("TWILIO_CONTENT_VARIABLES", "").lower()
            self.use_content_variables = flag in {"1", "true", "yes"}

    def send_text(self, to_e164: str, body: str) -> str:
        url = (
            f"https://api.twilio.com/2010-04-01/Accounts/"
            f"{self.account_sid}/Messages.json"
        )
        payload: dict[str, str] = {
            "To": f"whatsapp:{to_e164}",
            "From": self.from_number,
        }
        if self.content_sid:
            payload["ContentSid"] = self.content_sid
            if self.use_content_variables:
                payload["ContentVariables"] = json.dumps({"1": body})
        else:
            payload["Body"] = body

        response = httpx.post(
            url,
            data=payload,
            auth=(self.account_sid, self.auth_token),
            timeout=10.0,
        )
        if response.is_error:
            raise RuntimeError(
                f"Twilio API error {response.status_code}: {response.text}"
            )
        return response.json()["sid"]