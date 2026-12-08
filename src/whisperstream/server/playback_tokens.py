"""Per-recording playback tokens for the app's own ``<audio>`` elements.

The packaged desktop page (``http://tauri.localhost``) and the backend
(``localhost``) are different sites. A media element sends no ``Origin`` and
marks its request cross-site, which loopback admission otherwise rejects. The
desktop page fetches a token through an ordinary Origin-checked request, then
puts it in the audio URL; admission accepts that one media path with a valid
token.

A token is an HMAC of the recording kind and id under a secret created once per
backend process. It needs no stored state, works for one recording only, and
stays valid until the backend restarts, however long a window stays open. A web
page cannot obtain one: the token routes sit behind the normal Origin check.
Never log a token.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from urllib.parse import parse_qs

PLAYBACK_QUERY_PARAM = "playback"

_SECRET = secrets.token_bytes(32)

_MEDIA_PATH_RE = re.compile(r"/api/(?P<kind>meetings|transcripts)/(?P<id>[^/]+)/audio")


def mint(kind: str, resource_id: str) -> str:
    """Return the playback token for one recording (``meetings`` or ``transcripts``)."""
    message = f"{kind}\x00{resource_id}".encode("utf-8")
    return hmac.new(_SECRET, message, hashlib.sha256).hexdigest()


def admits_media_request(method: str, path: str, query_string: bytes) -> bool:
    """Return whether an originless cross-site GET is the app's own audio request."""
    if method.upper() not in {"GET", "HEAD"}:
        return False
    match = _MEDIA_PATH_RE.fullmatch(path)
    if match is None:
        return False
    try:
        values = parse_qs(query_string.decode("latin-1"), strict_parsing=False).get(
            PLAYBACK_QUERY_PARAM, []
        )
    except ValueError:
        return False
    if len(values) != 1:
        return False
    expected = mint(match.group("kind"), match.group("id"))
    return hmac.compare_digest(values[0].encode("utf-8"), expected.encode("utf-8"))
