import hmac
import os

from fastapi import Header, HTTPException


def require_desk_key(
    x_desk_key: str | None = Header(default=None, alias="X-Desk-Key"),
    legacy_key: str | None = Header(default=None, alias="X-Desk-API-Key"),
) -> None:
    expected = os.environ.get("DESK_API_KEY")
    if not expected:
        return

    supplied = x_desk_key if x_desk_key is not None else legacy_key
    if not supplied or not hmac.compare_digest(supplied.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Invalid or missing desk API key")
