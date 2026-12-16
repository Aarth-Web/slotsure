import base64
import hmac
import os

import httpx

from .base import ChannelAdapter


def verify_twilio_signature(
    url: str,
    params: dict[str, str],
    signature: str,
    auth_token: str | None = None,
) -> bool:
    """Verify the Twilio request signature."""
    if not signature or not auth_token:
        return False

    # Build the exact parameter string Twilio uses as its HMAC input.
    signed_text = url + "".join(
        f"{key}{params[key]}" for key in sorted(params)
    )
    digest = hmac.new(
        auth_token.encode("utf-8"),
        signed_text.encode("utf-8"),
        digestmod="sha1",
    ).digest()

    # Encode the expected signature and compare without timing-dependent exits.
    expected = base64.b64encode(digest)
    return hmac.compare_digest(expected, signature.encode("utf-8"))


class TwilioSandboxAdapter(ChannelAdapter):
    """Twilio Sandbox adapter for sending messages."""

    def __init__(
        self,
        account_sid: str | None = None,
        auth_token: str | None = None,
        from_number: str | None = None,
    ) -> None:
        # Use injected credentials when supplied, otherwise read deployment settings.
        self.account_sid = (account_sid if account_sid is not None else os.environ["TWILIO_ACCOUNT_SID"])
        self.auth_token = (auth_token if auth_token is not None else os.environ["TWILIO_AUTH_TOKEN"])
        self.from_number = (from_number if from_number is not None else os.environ["TWILIO_WHATSAPP_FROM"])

    def send_text(self, to_e164: str, body: str) -> str:
        """Send a text message via WhatsApp."""
        url = (f"https://api.twilio.com/2010-04-01/Accounts/{self.account_sid}/Messages.json")
        payload = {
            "To": f"whatsapp:{to_e164}",
            "From": self.from_number,
            "Body": body,
        }
        # Send the form payload and authenticate with the account credentials.
        response = httpx.post(
            url,
            data=payload,
            auth=(self.account_sid, self.auth_token),
            timeout=10.0,
        )
        response.raise_for_status()
        return response.json()["sid"]