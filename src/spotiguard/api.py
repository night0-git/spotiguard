"""Spotify Web API client using only the Python standard library."""

from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

SPOTIFY_ACCOUNTS_URL = "https://accounts.spotify.com"
SPOTIFY_API_BASE_URL = "https://api.spotify.com/v1"

DEFAULT_TIMEOUT_SECONDS = 30
MAX_RETRIES = 4
TOKEN_REFRESH_MARGIN_SECONDS = 60


class SpotifyAPIError(Exception):
    """Raised when a Spotify API or OAuth request fails."""

    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        response_body: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.response_body = response_body


class SpotifyForbiddenError(SpotifyAPIError):
    """Raised when Spotify returns HTTP 403 Forbidden for a resource."""


class SpotifyAuthError(SpotifyAPIError):
    """Raised when OAuth token exchange or refresh fails."""


@dataclass
class TokenResponse:
    """Normalized OAuth token response from Spotify."""

    access_token: str
    token_type: str
    expires_in: int
    refresh_token: str | None = None
    scope: str = ""


def _parse_error_message(raw_body: str, fallback: str) -> str:
    """Extract a readable message from a Spotify JSON error payload."""
    if not raw_body:
        return fallback
    try:
        data = json.loads(raw_body)
    except json.JSONDecodeError:
        return raw_body.strip() or fallback

    if isinstance(data, dict):
        if "error_description" in data:
            err = data.get("error", "error")
            return f"{err}: {data['error_description']}"
        error_obj = data.get("error")
        if isinstance(error_obj, dict) and "message" in error_obj:
            return str(error_obj["message"])
        if isinstance(error_obj, str):
            return error_obj
    return fallback


def exchange_token(
    form_data: dict[str, str],
    client_id: str,
    client_secret: str | None = None,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> TokenResponse:
    """Call Spotify's /api/token endpoint for code exchange or token refresh."""
    payload = dict(form_data)
    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json",
    }

    if client_secret:
        credentials = f"{client_id}:{client_secret}".encode()
        encoded = base64.b64encode(credentials).decode("ascii")
        headers["Authorization"] = f"Basic {encoded}"
    else:
        # PKCE public clients pass client_id in the form body without Basic auth.
        payload["client_id"] = client_id

    body = urllib.parse.urlencode(payload).encode("utf-8")
    req = urllib.request.Request(
        f"{SPOTIFY_ACCOUNTS_URL}/api/token",
        data=body,
        headers=headers,
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        msg = _parse_error_message(raw, f"HTTP {exc.code} during token exchange")
        raise SpotifyAuthError(msg, status_code=exc.code, response_body=raw) from exc
    except urllib.error.URLError as exc:
        raise SpotifyAuthError(f"Network error contacting Spotify: {exc.reason}") from exc

    return TokenResponse(
        access_token=data["access_token"],
        token_type=data.get("token_type", "Bearer"),
        expires_in=int(data.get("expires_in", 3600)),
        refresh_token=data.get("refresh_token"),
        scope=data.get("scope", ""),
    )


class SpotifyClient:
    """Minimal Spotify Web API client with token refresh, retries, and pagination."""

    def __init__(
        self,
        client_id: str,
        refresh_token: str,
        client_secret: str | None = None,
        access_token: str | None = None,
        access_token_expires_in: int = 3600,
        timeout: int = DEFAULT_TIMEOUT_SECONDS,
        max_retries: int = MAX_RETRIES,
    ) -> None:
        self.client_id = client_id
        self.client_secret = client_secret or None
        self.refresh_token = refresh_token
        self.timeout = timeout
        self.max_retries = max_retries

        self._access_token = access_token
        self._expires_at = time.monotonic() + access_token_expires_in if access_token else 0.0
        self.rotated_refresh_token: str | None = None

    def refresh_access_token(self) -> str:
        """Obtain a fresh access token using the stored refresh token."""
        token_resp = exchange_token(
            form_data={
                "grant_type": "refresh_token",
                "refresh_token": self.refresh_token,
            },
            client_id=self.client_id,
            client_secret=self.client_secret,
            timeout=self.timeout,
        )
        self._access_token = token_resp.access_token
        self._expires_at = time.monotonic() + token_resp.expires_in

        if token_resp.refresh_token and token_resp.refresh_token != self.refresh_token:
            self.refresh_token = token_resp.refresh_token
            self.rotated_refresh_token = token_resp.refresh_token

        return self._access_token

    def _ensure_token(self) -> str:
        """Return a valid access token, refreshing proactively near expiry."""
        now = time.monotonic()
        if not self._access_token or now >= (self._expires_at - TOKEN_REFRESH_MARGIN_SECONDS):
            return self.refresh_access_token()
        return self._access_token

    def get(self, url_or_path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Perform an authenticated GET request with automatic retry and token refresh."""
        if url_or_path.startswith("http://") or url_or_path.startswith("https://"):
            url = url_or_path
        else:
            path = url_or_path if url_or_path.startswith("/") else f"/{url_or_path}"
            url = f"{SPOTIFY_API_BASE_URL}{path}"

        if params:
            query = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
            separator = "&" if "?" in url else "?"
            url = f"{url}{separator}{query}"

        refreshed_after_401 = False

        for attempt in range(self.max_retries + 1):
            token = self._ensure_token()
            req = urllib.request.Request(
                url,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/json",
                },
                method="GET",
            )

            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                raw = exc.read().decode("utf-8", errors="replace")
                msg = _parse_error_message(raw, f"Spotify API error {exc.code}")

                if exc.code == 401 and not refreshed_after_401:
                    refreshed_after_401 = True
                    self.refresh_access_token()
                    continue

                if exc.code == 403:
                    raise SpotifyForbiddenError(msg, status_code=403, response_body=raw) from exc

                if exc.code == 429 and attempt < self.max_retries:
                    retry_after = exc.headers.get("Retry-After") if exc.headers else None
                    delay = _parse_retry_after(retry_after, default=2 ** (attempt + 1))
                    time.sleep(delay)
                    continue

                if exc.code >= 500 and attempt < self.max_retries:
                    time.sleep(min(2**attempt, 16))
                    continue

                raise SpotifyAPIError(msg, status_code=exc.code, response_body=raw) from exc
            except urllib.error.URLError as exc:
                if attempt < self.max_retries:
                    time.sleep(min(2**attempt, 16))
                    continue
                raise SpotifyAPIError(f"Network error requesting {url}: {exc.reason}") from exc

        raise SpotifyAPIError(f"Exhausted retries requesting {url}")

    def paginate(
        self,
        path: str,
        params: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch all pages of a Spotify paging object."""
        results: list[dict[str, Any]] = []
        next_url: str | None = path
        next_params = params

        while next_url:
            page = self.get(next_url, params=next_params)
            items = page.get("items") or []
            results.extend(item for item in items if item is not None)
            next_url = page.get("next")
            # Subsequent pages already carry query parameters in the next URL.
            next_params = None

        return results

    def get_current_user(self) -> dict[str, Any]:
        """Fetch the authenticated user's profile."""
        return self.get("/me")

    def get_current_user_playlists(self) -> list[dict[str, Any]]:
        """Fetch all playlists owned or followed by the authenticated user."""
        return self.paginate("/me/playlists", params={"limit": 50})

    def get_playlist_items(self, playlist_id: str) -> list[dict[str, Any]]:
        """Fetch all items for a playlist using the post-Feb 2026 /items endpoint."""
        encoded_id = urllib.parse.quote(playlist_id, safe="")
        # The /items endpoint caps limit at 50 (down from 100 on legacy /tracks).
        return self.paginate(
            f"/playlists/{encoded_id}/items",
            params={"limit": 50, "additional_types": "track,episode"},
        )

    def get_saved_tracks(self) -> list[dict[str, Any]]:
        """Fetch all Liked Songs saved in the authenticated user's library."""
        return self.paginate("/me/tracks", params={"limit": 50})


def _parse_retry_after(header_value: str | None, default: float) -> float:
    """Parse an HTTP Retry-After header in seconds, clamped to a safe range."""
    if not header_value:
        return float(default)
    try:
        seconds = float(header_value)
        return max(1.0, min(seconds, 120.0))
    except ValueError:
        return float(default)
