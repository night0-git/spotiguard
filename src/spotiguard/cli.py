"""Command-line interface for spotiguard."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from . import __version__
from .api import SpotifyAPIError, SpotifyClient
from .auth import DEFAULT_REDIRECT_URI, run_interactive_auth
from .backup import BackupConfig, run_backup
from .env import load_dotenv
from .exporters import DEFAULT_FORMATS, SUPPORTED_FORMATS, parse_formats


def _env_bool(name: str, default: bool) -> bool:
    """Parse a boolean environment variable with sensible truthy/falsy strings."""
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _build_client_from_env(args: argparse.Namespace) -> SpotifyClient:
    """Create a SpotifyClient from CLI arguments and environment variables."""
    client_id = (
        getattr(args, "client_id", None) or os.environ.get("SPOTIFY_CLIENT_ID") or ""
    ).strip()
    client_secret = (
        getattr(args, "client_secret", None) or os.environ.get("SPOTIFY_CLIENT_SECRET") or ""
    ).strip() or None
    refresh_token = (
        getattr(args, "refresh_token", None) or os.environ.get("SPOTIFY_REFRESH_TOKEN") or ""
    ).strip()

    missing = []
    if not client_id:
        missing.append("SPOTIFY_CLIENT_ID")
    if not refresh_token:
        missing.append("SPOTIFY_REFRESH_TOKEN")

    if missing:
        names = ", ".join(missing)
        raise SystemExit(
            f"Missing required credentials: {names}.\n"
            "Run 'uv run spotiguard auth' to authorize your Spotify account first."
        )

    return SpotifyClient(
        client_id=client_id,
        client_secret=client_secret,
        refresh_token=refresh_token,
    )


def _cmd_auth(args: argparse.Namespace) -> int:
    redirect_uri = (
        args.redirect_uri or os.environ.get("SPOTIFY_REDIRECT_URI") or DEFAULT_REDIRECT_URI
    )
    run_interactive_auth(
        client_id=args.client_id,
        client_secret=args.client_secret,
        redirect_uri=redirect_uri,
        use_pkce=args.pkce,
        manual=args.manual,
        no_browser=args.no_browser,
        env_file=Path(args.env_file),
    )
    return 0


def _cmd_backup(args: argparse.Namespace) -> int:
    client = _build_client_from_env(args)
    raw_formats = args.formats or os.environ.get("SPOTIGUARD_FORMATS") or ",".join(DEFAULT_FORMATS)
    formats = parse_formats(raw_formats)

    output_dir = Path(args.output or os.environ.get("SPOTIGUARD_OUTPUT_DIR") or "backups")
    include_liked = (
        not args.no_liked if args.no_liked else _env_bool("SPOTIGUARD_INCLUDE_LIKED", True)
    )
    owned_only = args.owned_only or _env_bool("SPOTIGUARD_OWNED_ONLY", False)
    prune = args.prune or _env_bool("SPOTIGUARD_PRUNE", False)
    summary_file = Path(args.summary_file) if args.summary_file else None

    config = BackupConfig(
        output_dir=output_dir,
        formats=formats,
        include_liked=include_liked,
        owned_only=owned_only,
        prune=prune,
        summary_file=summary_file,
    )
    report = run_backup(client, config)

    print(
        f"Done: backed up {report.backed_up_count} playlists/collections "
        f"({report.total_items} items), {report.files_written} file(s) updated."
    )
    if report.restricted_count:
        print(
            f"Note: {report.restricted_count} playlist(s) returned HTTP 403 Forbidden "
            "and were recorded as restricted in index.json."
        )
    return 0


def _cmd_check(args: argparse.Namespace) -> int:
    client = _build_client_from_env(args)
    profile = client.get_current_user()
    user_id = str(profile.get("id") or "unknown")
    display_name = str(profile.get("display_name") or user_id)
    playlists = client.get_current_user_playlists()

    owned = sum(
        1
        for pl in playlists
        if str((pl.get("owner") or {}).get("id") or "") == user_id or bool(pl.get("collaborative"))
    )
    followed = len(playlists) - owned

    print(f"Credentials valid for: {display_name} ({user_id})")
    print(
        f"Playlists visible: {len(playlists)} total "
        f"({owned} owned/collaborative, {followed} followed)"
    )
    if client.rotated_refresh_token:
        print(
            "Warning: Spotify rotated your refresh token during this check. "
            "Use a Client Secret for non-rotating refresh tokens in GitHub Actions."
        )
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Create the root CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="spotiguard",
        description=(
            "Back up your Spotify playlists and Liked Songs in standard, git-friendly formats."
        ),
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    parser.add_argument(
        "--env-file",
        default=".env",
        help="Path to a local .env file to load before running (default: .env).",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    auth_parser = subparsers.add_parser(
        "auth",
        help="Authorize your Spotify account and obtain a refresh token.",
    )
    auth_parser.add_argument("--client-id", help="Spotify application Client ID.")
    auth_parser.add_argument("--client-secret", help="Spotify application Client Secret.")
    auth_parser.add_argument(
        "--redirect-uri",
        default=None,
        help=(
            f"OAuth redirect URI registered in Spotify Dashboard (default: {DEFAULT_REDIRECT_URI})."
        ),
    )
    auth_parser.add_argument(
        "--pkce",
        action="store_true",
        help="Use PKCE without a Client Secret (local use; refresh tokens may rotate).",
    )
    auth_parser.add_argument(
        "--manual",
        action="store_true",
        help=(
            "Skip local HTTP server and paste the redirected callback URL manually (ideal for SSH)."
        ),
    )
    auth_parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Print the authorization URL instead of opening a web browser automatically.",
    )
    auth_parser.set_defaults(func=_cmd_auth)

    backup_parser = subparsers.add_parser(
        "backup",
        help="Fetch playlists and write backups in the selected formats.",
    )
    backup_parser.add_argument(
        "-o",
        "--output",
        help="Output directory for backup files (default: backups or SPOTIGUARD_OUTPUT_DIR).",
    )
    backup_parser.add_argument(
        "-f",
        "--formats",
        help=(
            f"Comma-separated export formats (default: {','.join(DEFAULT_FORMATS)}; "
            f"supported: {','.join(SUPPORTED_FORMATS)})."
        ),
    )
    backup_parser.add_argument(
        "--no-liked",
        action="store_true",
        help="Skip backing up Liked Songs (/me/tracks).",
    )
    backup_parser.add_argument(
        "--owned-only",
        action="store_true",
        help="Only back up playlists owned by or collaborative with your account.",
    )
    backup_parser.add_argument(
        "--prune",
        action="store_true",
        help="Remove backup files for playlists no longer present in your Spotify library.",
    )
    backup_parser.add_argument(
        "--summary-file",
        help="Optional path to append a Markdown backup summary (e.g. $GITHUB_STEP_SUMMARY).",
    )
    backup_parser.set_defaults(func=_cmd_backup)

    check_parser = subparsers.add_parser(
        "check",
        help="Verify stored Spotify credentials and count accessible playlists.",
    )
    check_parser.set_defaults(func=_cmd_check)

    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = build_parser()
    args = parser.parse_args(argv)
    load_dotenv(Path(args.env_file))

    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 130
    except (SpotifyAPIError, ValueError, RuntimeError, TimeoutError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
