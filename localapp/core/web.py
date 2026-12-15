"""Checks on a web request that several pages share."""

from flask import abort, request


def same_origin_only() -> None:
    """Refuse (403) a request another site's page made. The browser says where a request comes from in
    Sec-Fetch-Site; one typed into the address bar or made by a script carries none and is let through."""
    if request.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
        abort(403)
