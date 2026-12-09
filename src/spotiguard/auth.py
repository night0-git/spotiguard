"""Interactive Spotify OAuth authorization flow."""

from __future__ import annotations

import base64
import getpass
import hashlib
import html
import http.server
import os
import secrets
import sys
import urllib.parse
import webbrowser
from dataclasses import dataclass
from pathlib import Path

from .api import (
    SPOTIFY_ACCOUNTS_URL,
    SpotifyClient,
    TokenResponse,
    exchange_token,
)
from .env import save_dotenv

DEFAULT_REDIRECT_URI = "http://127.0.0.1:8888/callback"

# Least-privilege read-only scopes for playlists and Liked Songs.
DEFAULT_SCOPES = (
    "playlist-read-private",
    "playlist-read-collaborative",
    "user-library-read",
)


@dataclass
class AuthResult:
    """Credentials and verified account metadata produced by OAuth setup."""

    client_id: str
    client_secret: str | None
    refresh_token: str
    access_token: str
    scope: str
    user_id: str
    display_name: str


def generate_pkce_pair() -> tuple[str, str]:
    """Generate a (code_verifier, code_challenge) pair for OAuth 2.0 PKCE."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def validate_redirect_uri(redirect_uri: str) -> urllib.parse.ParseResult:
    """Validate redirect URI against Spotify's loopback and HTTPS requirements."""
    parsed = urllib.parse.urlparse(redirect_uri)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError(f"Invalid redirect URI: {redirect_uri!r}")

    if parsed.hostname.lower() == "localhost":
        raise ValueError(
            "Spotify no longer permits 'localhost' in redirect URIs. "
            "Use an explicit loopback IP literal such as "
            f"'{DEFAULT_REDIRECT_URI}' instead."
        )

    if parsed.scheme == "http" and parsed.hostname not in {"127.0.0.1", "::1"}:
        raise ValueError(
            "Non-loopback redirect URIs must use HTTPS. "
            f"For local authorization, use '{DEFAULT_REDIRECT_URI}'."
        )

    return parsed


def build_authorize_url(
    client_id: str,
    redirect_uri: str,
    state: str,
    scopes: tuple[str, ...] = DEFAULT_SCOPES,
    code_challenge: str | None = None,
    show_dialog: bool = True,
) -> str:
    """Construct the Spotify OAuth authorization URL."""
    params: dict[str, str] = {
        "client_id": client_id,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "scope": " ".join(scopes),
        "state": state,
    }
    if show_dialog:
        params["show_dialog"] = "true"
    if code_challenge:
        params["code_challenge_method"] = "S256"
        params["code_challenge"] = code_challenge

    return f"{SPOTIFY_ACCOUNTS_URL}/authorize?{urllib.parse.urlencode(params)}"


def parse_callback_url(callback_url: str, expected_state: str) -> str:
    """Validate a redirected callback URL and extract the authorization code."""
    parsed = urllib.parse.urlparse(callback_url.strip())
    query = urllib.parse.parse_qs(parsed.query)

    if "error" in query:
        err = query["error"][0]
        raise RuntimeError(f"Spotify authorization denied: {err}")

    received_state = query.get("state", [None])[0]
    if received_state != expected_state:
        raise RuntimeError("OAuth state mismatch. Please restart the authorization flow.")

    code = query.get("code", [None])[0]
    if not code:
        raise RuntimeError("Callback URL did not contain an authorization 'code' parameter.")

    return code


def _render_callback_html(title: str, message: str, ok: bool) -> bytes:
    """Render a minimal self-contained status page for the browser callback."""
    accent = "#1db954" if ok else "#e53935"
    safe_title = html.escape(title)
    safe_message = html.escape(message)
    doc = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>spotiguard - {safe_title}</title>
  <style>
    body {{
      font-family: system-ui, -apple-system, sans-serif;
      background: #121212;
      color: #f5f5f5;
      display: grid;
      place-items: center;
      min-height: 100vh;
      margin: 0;
      padding: 24px;
    }}
    .card {{
      max-width: 480px;
      background: #1e1e1e;
      border-top: 4px solid {accent};
      border-radius: 10px;
      padding: 28px;
      box-shadow: 0 12px 32px rgba(0, 0, 0, 0.4);
    }}
    h1 {{ margin: 0 0 12px; font-size: 1.35rem; }}
    p {{ margin: 0; line-height: 1.5; color: #cccccc; }}
  </style>
</head>
<body>
  <div class="card">
    <h1>{safe_title}</h1>
    <p>{safe_message}</p>
  </div>
</body>
</html>
"""
    return doc.encode("utf-8")


class _ReusableHTTPServer(http.server.HTTPServer):
    """HTTPServer with SO_REUSEADDR enabled for quick auth retries."""

    allow_reuse_address = True


class LocalCallbackServer:
    """Temporary loopback HTTP server that captures Spotify's OAuth callback."""

    def __init__(self, redirect_uri: str, expected_state: str) -> None:
        parsed = validate_redirect_uri(redirect_uri)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
        expected_path = parsed.path or "/"

        self._captured: dict[str, str | None] = {"code": None, "error": None}
        captured = self._captured

        class CallbackHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                req_parsed = urllib.parse.urlparse(self.path)
                if req_parsed.path != expected_path:
                    self.send_response(404)
                    self.end_headers()
                    return

                try:
                    captured["code"] = parse_callback_url(self.path, expected_state)
                    body = _render_callback_html(
                        "Authorization Complete",
                        "spotiguard received your Spotify authorization. "
                        "You can close this tab and return to your terminal.",
                        ok=True,
                    )
                    status = 200
                except RuntimeError as exc:
                    captured["error"] = str(exc)
                    body = _render_callback_html(
                        "Authorization Failed",
                        str(exc),
                        ok=False,
                    )
                    status = 400

                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                # Silence default stderr request logging during the OAuth flow.
                return

        self._server = _ReusableHTTPServer((host, port), CallbackHandler)
        self._server.timeout = 1.0

    @property
    def port(self) -> int:
        """Return the bound TCP port."""
        return int(self._server.server_address[1])

    def wait_for_code(self, timeout_seconds: int = 300) -> str:
        """Block until the OAuth callback arrives or timeout expires."""
        elapsed = 0.0
        while self._captured["code"] is None and self._captured["error"] is None:
            self._server.handle_request()
            elapsed += self._server.timeout
            if elapsed >= timeout_seconds:
                raise TimeoutError(
                    f"Timed out after {timeout_seconds}s waiting for Spotify callback."
                )

        if self._captured["error"]:
            raise RuntimeError(self._captured["error"])
        assert self._captured["code"] is not None
        return self._captured["code"]

    def close(self) -> None:
        """Close the listening socket."""
        self._server.server_close()

    def __enter__(self) -> LocalCallbackServer:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


def wait_for_local_callback(
    redirect_uri: str,
    expected_state: str,
    timeout_seconds: int = 300,
) -> str:
    """Run a temporary local HTTP server on the loopback address until callback arrives."""
    with LocalCallbackServer(redirect_uri, expected_state) as server:
        return server.wait_for_code(timeout_seconds=timeout_seconds)


def exchange_authorization_code(
    code: str,
    redirect_uri: str,
    client_id: str,
    client_secret: str | None = None,
    code_verifier: str | None = None,
) -> TokenResponse:
    """Exchange a Spotify OAuth authorization code for access and refresh tokens."""
    form_data: dict[str, str] = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
    }
    if code_verifier:
        form_data["code_verifier"] = code_verifier

    return exchange_token(
        form_data=form_data,
        client_id=client_id,
        client_secret=client_secret,
    )


def run_interactive_auth(
    client_id: str | None = None,
    client_secret: str | None = None,
    redirect_uri: str = DEFAULT_REDIRECT_URI,
    use_pkce: bool = False,
    manual: bool = False,
    no_browser: bool = False,
    env_file: Path = Path(".env"),
) -> AuthResult:
    """Guide the user through Spotify OAuth and verify the resulting refresh token."""
    validate_redirect_uri(redirect_uri)

    print("spotiguard Spotify Authorization")
    print("=" * 34)
    print()
    print("Before continuing, make sure you have a Spotify Developer app:")
    print("  1. Open https://developer.spotify.com/dashboard and create an app.")
    print(f"  2. Add this exact Redirect URI: {redirect_uri}")
    print("  3. Select 'Web API' and save your app settings.")
    print()

    resolved_client_id = (client_id or os.environ.get("SPOTIFY_CLIENT_ID") or "").strip()
    if not resolved_client_id:
        resolved_client_id = input("Spotify Client ID: ").strip()
    if not resolved_client_id:
        raise ValueError("Spotify Client ID is required.")

    resolved_secret: str | None
    if use_pkce:
        resolved_secret = None
    else:
        env_secret = (client_secret or os.environ.get("SPOTIFY_CLIENT_SECRET") or "").strip()
        if env_secret:
            resolved_secret = env_secret
        else:
            print(
                "Tip: Client Secret is recommended for GitHub Actions because "
                "confidential-client refresh tokens stay reusable without rotating."
            )
            entered = getpass.getpass(
                "Spotify Client Secret (press Enter to use PKCE instead): "
            ).strip()
            resolved_secret = entered or None

    code_verifier: str | None = None
    code_challenge: str | None = None
    if not resolved_secret:
        code_verifier, code_challenge = generate_pkce_pair()
        print("Using Authorization Code Flow with PKCE (no client secret).")

    state = secrets.token_urlsafe(24)
    auth_url = build_authorize_url(
        client_id=resolved_client_id,
        redirect_uri=redirect_uri,
        state=state,
        scopes=DEFAULT_SCOPES,
        code_challenge=code_challenge,
    )

    callback_server: LocalCallbackServer | None = None
    if not manual:
        try:
            # Bind the loopback listener before opening the browser to avoid any race.
            callback_server = LocalCallbackServer(redirect_uri, expected_state=state)
        except OSError as exc:
            print(f"Could not bind local callback server ({exc}). Switching to manual mode.")
            manual = True

    print()
    print("Authorize spotiguard using this URL:")
    print(f"  {auth_url}")
    print()

    try:
        if not no_browser and not manual:
            opened = webbrowser.open(auth_url)
            if opened:
                print("Opened your browser. Complete login and approve the read-only permissions.")
            else:
                print("Could not launch a browser automatically. Open the URL above manually.")

        if callback_server is not None:
            print(f"Waiting for Spotify callback on {redirect_uri} (Ctrl+C to cancel)...")
            code = callback_server.wait_for_code()
        else:
            print("After approving access, your browser will redirect to a URL starting with:")
            print(f"  {redirect_uri}?code=...")
            print("Copy the full redirected URL from your browser address bar and paste it below.")
            pasted = input("Redirected URL: ").strip()
            code = parse_callback_url(pasted, expected_state=state)
    finally:
        if callback_server is not None:
            callback_server.close()

    token_resp = exchange_authorization_code(
        code=code,
        redirect_uri=redirect_uri,
        client_id=resolved_client_id,
        client_secret=resolved_secret,
        code_verifier=code_verifier,
    )
    if not token_resp.refresh_token:
        raise RuntimeError(
            "Spotify did not return a refresh token. "
            "Try revoking app access in your Spotify account settings and running auth again."
        )

    client = SpotifyClient(
        client_id=resolved_client_id,
        client_secret=resolved_secret,
        refresh_token=token_resp.refresh_token,
        access_token=token_resp.access_token,
        access_token_expires_in=token_resp.expires_in,
    )
    profile = client.get_current_user()
    user_id = str(profile.get("id") or "unknown")
    display_name = str(profile.get("display_name") or user_id)

    result = AuthResult(
        client_id=resolved_client_id,
        client_secret=resolved_secret,
        refresh_token=client.refresh_token,
        access_token=token_resp.access_token,
        scope=token_resp.scope,
        user_id=user_id,
        display_name=display_name,
    )

    print()
    print(f"Authorized as: {display_name} ({user_id})")
    print(f"Granted scopes: {token_resp.scope or ' '.join(DEFAULT_SCOPES)}")
    print()

    if sys.stdin.isatty():
        answer = input(f"Save credentials to local '{env_file}' (gitignored)? [Y/n]: ").strip()
        if answer.lower() in {"", "y", "yes"}:
            updates = {
                "SPOTIFY_CLIENT_ID": result.client_id,
                "SPOTIFY_REFRESH_TOKEN": result.refresh_token,
            }
            if result.client_secret:
                updates["SPOTIFY_CLIENT_SECRET"] = result.client_secret
            save_dotenv(updates, path=env_file)
            print(f"Saved credentials to {env_file} (mode 0600).")
            print()

    print("Next step: add these secrets to your GitHub repository")
    print("  Settings -> Secrets and variables -> Actions -> New repository secret")
    print("  - SPOTIFY_CLIENT_ID")
    if result.client_secret:
        print("  - SPOTIFY_CLIENT_SECRET")
    print("  - SPOTIFY_REFRESH_TOKEN")
    print()
    print("Or push them directly from your local .env with GitHub CLI:")
    print(f"  gh secret set -f {env_file}")
    print()
    print("Your SPOTIFY_REFRESH_TOKEN (keep private):")
    print(f"  {result.refresh_token}")

    return result
