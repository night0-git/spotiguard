"""Normalized playlist and media item models for spotiguard."""

from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

SCHEMA_VERSION = 1


@dataclass
class MediaItem:
    """Normalized representation of a track, episode, or local file."""

    uri: str
    id: str | None
    type: str
    name: str
    artists: list[str]
    album: str
    album_artists: list[str]
    release_date: str
    duration_ms: int
    explicit: bool
    track_number: int | None
    disc_number: int | None
    isrc: str | None
    url: str | None
    image_url: str | None
    added_at: str | None
    added_by: str | None
    is_local: bool

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a deterministic JSON-compatible dictionary."""
        return {
            "uri": self.uri,
            "id": self.id,
            "type": self.type,
            "name": self.name,
            "artists": list(self.artists),
            "album": self.album,
            "album_artists": list(self.album_artists),
            "release_date": self.release_date,
            "duration_ms": self.duration_ms,
            "explicit": self.explicit,
            "track_number": self.track_number,
            "disc_number": self.disc_number,
            "isrc": self.isrc,
            "url": self.url,
            "image_url": self.image_url,
            "added_at": self.added_at,
            "added_by": self.added_by,
            "is_local": self.is_local,
        }


@dataclass
class PlaylistBackup:
    """Normalized representation of a Spotify playlist or Liked Songs library."""

    id: str
    name: str
    uri: str | None
    url: str | None
    description: str
    owner_id: str
    owner_name: str
    public: bool | None
    collaborative: bool
    snapshot_id: str | None
    is_liked_songs: bool = False
    items: list[MediaItem] = field(default_factory=list)

    @property
    def file_stem(self) -> str:
        """Return a collision-free, filesystem-safe filename stem."""
        if self.is_liked_songs:
            return "liked-songs"
        slug = slugify(self.name)
        safe_id = re.sub(r"[^A-Za-z0-9_-]", "", self.id) or "unknown"
        return f"{slug}__{safe_id}"

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a deterministic JSON-compatible dictionary."""
        return {
            "schema_version": SCHEMA_VERSION,
            "id": self.id,
            "name": self.name,
            "uri": self.uri,
            "url": self.url,
            "description": self.description,
            "owner": {
                "id": self.owner_id,
                "name": self.owner_name,
            },
            "public": self.public,
            "collaborative": self.collaborative,
            "snapshot_id": self.snapshot_id,
            "is_liked_songs": self.is_liked_songs,
            "item_count": len(self.items),
            "items": [item.to_dict() for item in self.items],
        }


def slugify(text: str, max_length: int = 64) -> str:
    """Convert an arbitrary playlist name into a portable, safe ASCII filename slug."""
    normalized = unicodedata.normalize("NFKD", text or "")
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii")
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", ascii_text).strip("-").lower()
    if not cleaned:
        cleaned = "playlist"
    return cleaned[:max_length].rstrip("-") or "playlist"


def _pick_image_url(images: Any) -> str | None:
    """Return the first (typically highest-resolution) image URL from a Spotify list."""
    if not isinstance(images, list) or not images:
        return None
    first = images[0]
    if isinstance(first, dict) and first.get("url"):
        return str(first["url"])
    return None


def parse_media_entry(raw_entry: dict[str, Any]) -> MediaItem | None:
    """Normalize a Spotify playlist item or saved track entry into a MediaItem."""
    if not isinstance(raw_entry, dict):
        return None

    # Spotify's Feb 2026 /items endpoint returns "item"; legacy payloads and
    # /me/tracks return "track". Support both seamlessly.
    payload = raw_entry.get("item")
    if payload is None:
        payload = raw_entry.get("track")
    if not isinstance(payload, dict):
        return None

    media_type = str(payload.get("type") or "track")
    is_local = bool(raw_entry.get("is_local") or payload.get("is_local"))
    added_at = raw_entry.get("added_at")
    added_by_obj = raw_entry.get("added_by")
    added_by = (
        str(added_by_obj["id"])
        if isinstance(added_by_obj, dict) and added_by_obj.get("id")
        else None
    )

    if media_type == "episode":
        show = payload.get("show") or {}
        publisher = str(show.get("publisher") or show.get("name") or "")
        artists = [publisher] if publisher else []
        album = str(show.get("name") or "")
        album_artists = list(artists)
        release_date = str(payload.get("release_date") or "")
        image_url = _pick_image_url(payload.get("images")) or _pick_image_url(show.get("images"))
        isrc = None
        track_number = None
        disc_number = None
    else:
        raw_artists = payload.get("artists") or []
        artists = [str(a["name"]) for a in raw_artists if isinstance(a, dict) and a.get("name")]
        album_obj = payload.get("album") or {}
        album = str(album_obj.get("name") or "")
        raw_album_artists = album_obj.get("artists") or []
        album_artists = [
            str(a["name"]) for a in raw_album_artists if isinstance(a, dict) and a.get("name")
        ]
        release_date = str(album_obj.get("release_date") or "")
        image_url = _pick_image_url(album_obj.get("images"))
        external_ids = payload.get("external_ids") or {}
        isrc = str(external_ids["isrc"]) if external_ids.get("isrc") else None
        raw_track_num = payload.get("track_number")
        raw_disc_num = payload.get("disc_number")
        track_number = int(raw_track_num) if raw_track_num is not None else None
        disc_number = int(raw_disc_num) if raw_disc_num is not None else None

    external_urls = payload.get("external_urls") or {}
    url = str(external_urls["spotify"]) if external_urls.get("spotify") else None
    raw_id = payload.get("id")

    return MediaItem(
        uri=str(payload.get("uri") or ""),
        id=str(raw_id) if raw_id else None,
        type=media_type,
        name=str(payload.get("name") or ""),
        artists=artists,
        album=album,
        album_artists=album_artists,
        release_date=release_date,
        duration_ms=int(payload.get("duration_ms") or 0),
        explicit=bool(payload.get("explicit", False)),
        track_number=track_number,
        disc_number=disc_number,
        isrc=isrc,
        url=url,
        image_url=image_url,
        added_at=str(added_at) if added_at else None,
        added_by=added_by,
        is_local=is_local,
    )


def build_playlist_backup(
    raw_playlist: dict[str, Any],
    raw_items: list[dict[str, Any]],
) -> PlaylistBackup:
    """Construct a PlaylistBackup from Spotify's playlist and item API payloads."""
    owner = raw_playlist.get("owner") or {}
    external_urls = raw_playlist.get("external_urls") or {}
    raw_desc = str(raw_playlist.get("description") or "")

    items: list[MediaItem] = []
    for entry in raw_items:
        parsed = parse_media_entry(entry)
        if parsed is not None:
            items.append(parsed)

    owner_id = str(owner.get("id") or "")
    owner_name = str(owner.get("display_name") or owner_id)

    return PlaylistBackup(
        id=str(raw_playlist.get("id") or ""),
        name=str(raw_playlist.get("name") or "Untitled Playlist"),
        uri=str(raw_playlist["uri"]) if raw_playlist.get("uri") else None,
        url=str(external_urls["spotify"]) if external_urls.get("spotify") else None,
        description=html.unescape(raw_desc),
        owner_id=owner_id,
        owner_name=owner_name,
        public=raw_playlist.get("public"),
        collaborative=bool(raw_playlist.get("collaborative", False)),
        snapshot_id=str(raw_playlist["snapshot_id"]) if raw_playlist.get("snapshot_id") else None,
        is_liked_songs=False,
        items=items,
    )


def build_liked_songs_backup(
    user_profile: dict[str, Any],
    raw_saved_tracks: list[dict[str, Any]],
) -> PlaylistBackup:
    """Construct a PlaylistBackup representing the user's Liked Songs library."""
    user_id = str(user_profile.get("id") or "unknown")
    display_name = str(user_profile.get("display_name") or user_id)

    items: list[MediaItem] = []
    for entry in raw_saved_tracks:
        parsed = parse_media_entry(entry)
        if parsed is not None:
            items.append(parsed)

    return PlaylistBackup(
        id="liked-songs",
        name="Liked Songs",
        uri=f"spotify:user:{user_id}:collection",
        url="https://open.spotify.com/collection/tracks",
        description="Saved tracks from your Spotify library.",
        owner_id=user_id,
        owner_name=display_name,
        public=False,
        collaborative=False,
        snapshot_id=None,
        is_liked_songs=True,
        items=items,
    )
