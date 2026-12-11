"""Read /boot/firmware/arcade.conf and fetch the profile it names (http, https or file)."""

from __future__ import annotations

import urllib.parse
import urllib.request
from pathlib import Path

from arcade_agent.paths import Paths

DEFAULT_PROFILE_URL = "file:///boot/firmware/profile.json"
MAX_PROFILE_BYTES = 1 << 20  # a profile is a few KiB; refuse anything absurd
TIMEOUT_SECONDS = 30


class FetchError(Exception):
    pass


def profile_url(paths: Paths) -> str:
    """The `profile=` line of arcade.conf; the default when the file or the line is missing.

    Lines are `key=value`; blank lines and `#` comments are ignored; the last `profile=` wins.
    """
    url = DEFAULT_PROFILE_URL
    try:
        text = paths.arcade_conf.read_text(encoding="utf-8-sig")  # a byte order mark is not part of a key
    except FileNotFoundError:
        return url
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key.strip() == "profile" and value.strip():
            url = value.strip()
    return url


def fetch(url: str, paths: Paths | None = None, opener=urllib.request.urlopen) -> bytes:
    """The bytes at `url`. A `file://` URL is read under `paths.root` (the cabinet's / in production)."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme == "file":
        if parsed.netloc not in ("", "localhost"):
            raise FetchError(f"{url}: file URLs must be local")
        local = Path(urllib.parse.unquote(parsed.path))
        if paths is not None:
            local = paths.root / str(local).lstrip("/")
        try:
            data = local.read_bytes()
        except OSError as error:
            raise FetchError(f"{url}: {error.strerror or error}") from None
    elif parsed.scheme in ("http", "https"):
        request = urllib.request.Request(url, headers={"User-Agent": "arcade-agent"})
        try:
            with opener(request, timeout=TIMEOUT_SECONDS) as response:
                data = response.read(MAX_PROFILE_BYTES + 1)
        except Exception as error:  # noqa: BLE001 - any network failure means keep the last good profile
            raise FetchError(f"{url}: {error}") from None
    else:
        raise FetchError(f"{url}: only http, https and file URLs are supported")
    if len(data) > MAX_PROFILE_BYTES:
        raise FetchError(f"{url}: larger than {MAX_PROFILE_BYTES} bytes")
    return data
