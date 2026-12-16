"""Build a prefilled draft for the visitor's default desktop mail app."""

from urllib.parse import quote, urlencode
from .message_links import plain_body


def mailto_url(recipient: str, subject: str, body: str) -> str:
    """Encode a plain-text message as an RFC 6068 mailto URL."""
    normalized_body = plain_body(body).replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")
    query = urlencode({"subject": subject, "body": normalized_body}, quote_via=quote)
    return f"mailto:{quote(recipient, safe='@')}?{query}"
