"""Backup orchestration, file management, and Markdown summary generation."""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .api import SpotifyClient, SpotifyForbiddenError
from .exporters import DEFAULT_FORMATS, EXPORTERS, SUPPORTED_FORMATS, parse_formats
from .models import (
    SCHEMA_VERSION,
    PlaylistBackup,
    build_liked_songs_backup,
    build_playlist_backup,
)


@dataclass
class BackupConfig:
    """Configuration for a spotiguard backup run."""

    output_dir: Path = Path("backups")
    formats: list[str] = field(default_factory=lambda: list(DEFAULT_FORMATS))
    include_liked: bool = True
    owned_only: bool = False
    prune: bool = False
    summary_file: Path | None = None


@dataclass
class PlaylistIndexEntry:
    """Summary metadata stored in backups/index.json for each playlist."""

    id: str
    name: str
    owner_id: str
    owner_name: str
    uri: str | None
    url: str | None
    public: bool | None
    collaborative: bool
    is_liked_songs: bool
    status: str
    item_count: int | None
    files: dict[str, str] = field(default_factory=dict)
    note: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a deterministic JSON dictionary."""
        data: dict[str, Any] = {
            "id": self.id,
            "name": self.name,
            "owner": {
                "id": self.owner_id,
                "name": self.owner_name,
            },
            "uri": self.uri,
            "url": self.url,
            "public": self.public,
            "collaborative": self.collaborative,
            "is_liked_songs": self.is_liked_songs,
            "status": self.status,
            "item_count": self.item_count,
            "files": dict(sorted(self.files.items())),
        }
        if self.note:
            data["note"] = self.note
        return data


@dataclass
class BackupReport:
    """Outcome summary returned by run_backup."""

    user_id: str
    display_name: str
    backed_up_count: int = 0
    restricted_count: int = 0
    skipped_count: int = 0
    total_items: int = 0
    files_written: int = 0
    files_renamed: int = 0
    files_pruned: int = 0
    rotated_refresh_token: bool = False
    entries: list[PlaylistIndexEntry] = field(default_factory=list)


def _write_if_changed(path: Path, content: str) -> bool:
    """Write UTF-8 text only when the file does not exist or its bytes differ."""
    if path.is_file():
        existing = path.read_text(encoding="utf-8")
        if existing == content:
            return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="")
    return True


def _extract_playlist_item_count(raw_playlist: dict[str, Any]) -> int | None:
    """Read total item count from either Spotify's new 'items' or legacy 'tracks' field."""
    container = raw_playlist.get("items")
    if not isinstance(container, dict):
        container = raw_playlist.get("tracks")
    if isinstance(container, dict) and container.get("total") is not None:
        return int(container["total"])
    return None


def _cleanup_renamed_files(
    format_dir: Path,
    playlist_id: str,
    target_filename: str,
    extension: str,
) -> int:
    """Remove older slug variants for the same playlist ID so git sees a clean rename."""
    if not format_dir.is_dir():
        return 0

    safe_id = re.sub(r"[^A-Za-z0-9_-]", "", playlist_id)
    if not safe_id:
        return 0

    suffix = f"__{safe_id}{extension}"
    removed = 0
    for candidate in format_dir.iterdir():
        if (
            candidate.is_file()
            and candidate.name.endswith(suffix)
            and candidate.name != target_filename
        ):
            candidate.unlink()
            removed += 1
    return removed


def _export_playlist(
    playlist: PlaylistBackup,
    output_dir: Path,
    formats: list[str],
) -> tuple[dict[str, str], int, int]:
    """Write a single playlist in all requested formats and return relative paths."""
    files: dict[str, str] = {}
    written = 0
    renamed = 0

    for fmt in formats:
        ext = SUPPORTED_FORMATS[fmt]
        fmt_dir = output_dir / fmt
        filename = f"{playlist.file_stem}{ext}"
        target_path = fmt_dir / filename

        if not playlist.is_liked_songs:
            renamed += _cleanup_renamed_files(fmt_dir, playlist.id, filename, ext)

        rendered = EXPORTERS[fmt](playlist)
        if _write_if_changed(target_path, rendered):
            written += 1

        files[fmt] = f"{fmt}/{filename}"

    return files, written, renamed


def _prune_removed_files(
    output_dir: Path,
    formats: list[str],
    active_rel_paths: set[str],
    protected_playlist_ids: set[str],
) -> int:
    """Delete files in format directories that no longer correspond to active playlists."""
    pruned = 0
    safe_protected = {re.sub(r"[^A-Za-z0-9_-]", "", pid) for pid in protected_playlist_ids if pid}

    for fmt in formats:
        ext = SUPPORTED_FORMATS[fmt]
        fmt_dir = output_dir / fmt
        if not fmt_dir.is_dir():
            continue
        for candidate in fmt_dir.iterdir():
            if not candidate.is_file() or not candidate.name.endswith(ext):
                continue
            rel = f"{fmt}/{candidate.name}"
            if rel in active_rel_paths:
                continue
            # Never prune existing backups for playlists that returned 403.
            if any(candidate.name.endswith(f"__{pid}{ext}") for pid in safe_protected if pid):
                continue
            candidate.unlink()
            pruned += 1

    return pruned


def render_markdown_summary(report: BackupReport, formats: list[str]) -> str:
    """Format a concise Markdown summary suitable for GitHub Actions job summaries."""
    lines = [
        "## spotiguard Backup Summary",
        "",
        f"- **Account:** {report.display_name} (`{report.user_id}`)",
        f"- **Formats:** {', '.join(formats)}",
        (
            f"- **Backed up:** {report.backed_up_count} playlists/collections "
            f"({report.total_items} items)"
        ),
        f"- **Files updated:** {report.files_written}",
    ]
    if report.files_renamed:
        lines.append(f"- **Renamed files cleaned up:** {report.files_renamed}")
    if report.files_pruned:
        lines.append(f"- **Removed playlists pruned:** {report.files_pruned}")
    if report.restricted_count:
        lines.append(
            f"- **Restricted (HTTP 403):** {report.restricted_count} "
            "(Spotify Development Mode restricts reading items of non-owned playlists)"
        )
    if report.rotated_refresh_token:
        lines.append(
            "- **Action required:** Spotify rotated your refresh token during this run. "
            "Update your `SPOTIFY_REFRESH_TOKEN` secret."
        )

    lines.extend(
        [
            "",
            "| Playlist | Owner | Items | Status |",
            "| --- | --- | ---: | --- |",
        ]
    )

    for entry in report.entries:
        name = entry.name.replace("|", "\\|")
        owner = (entry.owner_name or entry.owner_id).replace("|", "\\|")
        count = str(entry.item_count) if entry.item_count is not None else "-"
        lines.append(f"| {name} | {owner} | {count} | {entry.status} |")

    return "\n".join(lines) + "\n"


def run_backup(client: SpotifyClient, config: BackupConfig) -> BackupReport:
    """Fetch playlists and Liked Songs from Spotify and write deterministic backups."""
    formats = parse_formats(config.formats)
    output_dir = config.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)

    profile = client.get_current_user()
    user_id = str(profile.get("id") or "unknown")
    display_name = str(profile.get("display_name") or user_id)

    report = BackupReport(user_id=user_id, display_name=display_name)
    active_rel_paths: set[str] = set()
    restricted_ids: set[str] = set()

    if config.include_liked:
        print("Fetching Liked Songs...", file=sys.stderr)
        try:
            saved_tracks = client.get_saved_tracks()
            liked_backup = build_liked_songs_backup(profile, saved_tracks)
            files, written, renamed = _export_playlist(liked_backup, output_dir, formats)
            active_rel_paths.update(files.values())
            report.backed_up_count += 1
            report.total_items += len(liked_backup.items)
            report.files_written += written
            report.files_renamed += renamed
            report.entries.append(
                PlaylistIndexEntry(
                    id=liked_backup.id,
                    name=liked_backup.name,
                    owner_id=liked_backup.owner_id,
                    owner_name=liked_backup.owner_name,
                    uri=liked_backup.uri,
                    url=liked_backup.url,
                    public=liked_backup.public,
                    collaborative=liked_backup.collaborative,
                    is_liked_songs=True,
                    status="ok",
                    item_count=len(liked_backup.items),
                    files=files,
                )
            )
        except SpotifyForbiddenError as exc:
            print(
                f"Warning: could not fetch Liked Songs (HTTP 403: {exc}). "
                "Verify the 'user-library-read' scope is granted.",
                file=sys.stderr,
            )
            report.restricted_count += 1
            report.entries.append(
                PlaylistIndexEntry(
                    id="liked-songs",
                    name="Liked Songs",
                    owner_id=user_id,
                    owner_name=display_name,
                    uri=f"spotify:user:{user_id}:collection",
                    url="https://open.spotify.com/collection/tracks",
                    public=False,
                    collaborative=False,
                    is_liked_songs=True,
                    status="restricted",
                    item_count=None,
                    note="Spotify returned 403 Forbidden for /me/tracks.",
                )
            )

    print("Fetching playlist catalog...", file=sys.stderr)
    raw_playlists = client.get_current_user_playlists()
    # Sort stably so index.json stays deterministic regardless of Spotify paging order.
    raw_playlists.sort(key=lambda pl: (str(pl.get("name") or "").lower(), str(pl.get("id") or "")))

    for raw_pl in raw_playlists:
        pl_id = str(raw_pl.get("id") or "")
        pl_name = str(raw_pl.get("name") or "Untitled Playlist")
        owner = raw_pl.get("owner") or {}
        owner_id = str(owner.get("id") or "")
        owner_name = str(owner.get("display_name") or owner_id)
        collaborative = bool(raw_pl.get("collaborative", False))
        external_urls = raw_pl.get("external_urls") or {}
        pl_url = str(external_urls["spotify"]) if external_urls.get("spotify") else None
        pl_uri = str(raw_pl["uri"]) if raw_pl.get("uri") else None

        if not pl_id:
            continue

        if config.owned_only and owner_id != user_id and not collaborative:
            report.skipped_count += 1
            continue

        print(f"Backing up playlist: {pl_name} ({pl_id})", file=sys.stderr)
        try:
            raw_items = client.get_playlist_items(pl_id)
        except SpotifyForbiddenError:
            print(
                f"Warning: skipping tracks for '{pl_name}' (owner: {owner_name}) "
                "because Spotify returned HTTP 403 Forbidden. "
                "Spotify Development Mode restricts reading items of non-owned playlists.",
                file=sys.stderr,
            )
            restricted_ids.add(pl_id)
            report.restricted_count += 1
            report.entries.append(
                PlaylistIndexEntry(
                    id=pl_id,
                    name=pl_name,
                    owner_id=owner_id,
                    owner_name=owner_name,
                    uri=pl_uri,
                    url=pl_url,
                    public=raw_pl.get("public"),
                    collaborative=collaborative,
                    is_liked_songs=False,
                    status="restricted",
                    item_count=_extract_playlist_item_count(raw_pl),
                    note=(
                        "Spotify returned 403 Forbidden (typically a followed playlist "
                        "not owned by this account under Development Mode)."
                    ),
                )
            )
            continue

        backup = build_playlist_backup(raw_pl, raw_items)
        files, written, renamed = _export_playlist(backup, output_dir, formats)
        active_rel_paths.update(files.values())
        report.backed_up_count += 1
        report.total_items += len(backup.items)
        report.files_written += written
        report.files_renamed += renamed
        report.entries.append(
            PlaylistIndexEntry(
                id=backup.id,
                name=backup.name,
                owner_id=backup.owner_id,
                owner_name=backup.owner_name,
                uri=backup.uri,
                url=backup.url,
                public=backup.public,
                collaborative=backup.collaborative,
                is_liked_songs=False,
                status="ok",
                item_count=len(backup.items),
                files=files,
            )
        )

    if config.prune:
        report.files_pruned = _prune_removed_files(
            output_dir=output_dir,
            formats=formats,
            active_rel_paths=active_rel_paths,
            protected_playlist_ids=restricted_ids,
        )

    index_payload = {
        "schema_version": SCHEMA_VERSION,
        "account": {
            "id": user_id,
            "display_name": display_name,
        },
        "formats": formats,
        "playlist_count": len(report.entries),
        "backed_up_count": report.backed_up_count,
        "restricted_count": report.restricted_count,
        "total_items": report.total_items,
        "playlists": [entry.to_dict() for entry in report.entries],
    }
    index_json = json.dumps(index_payload, indent=2, ensure_ascii=False) + "\n"
    if _write_if_changed(output_dir / "index.json", index_json):
        report.files_written += 1

    if client.rotated_refresh_token:
        report.rotated_refresh_token = True
        print(
            "WARNING: Spotify issued a rotated refresh token during this run. "
            "Update your SPOTIFY_REFRESH_TOKEN secret so future runs stay authorized.",
            file=sys.stderr,
        )

    if config.summary_file:
        summary_md = render_markdown_summary(report, formats)
        config.summary_file.parent.mkdir(parents=True, exist_ok=True)
        # Append so multi-service jobs keep earlier steps' $GITHUB_STEP_SUMMARY entries.
        needs_separator = config.summary_file.is_file() and config.summary_file.stat().st_size > 0
        with config.summary_file.open("a", encoding="utf-8") as handle:
            if needs_separator:
                handle.write("\n")
            handle.write(summary_md)

    return report
