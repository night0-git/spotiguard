"""Deterministic playlist exporters for standard and portable formats."""

from __future__ import annotations

import csv
import io
import json
import xml.etree.ElementTree as ET
from collections.abc import Callable

from .models import PlaylistBackup

XSPF_NS = "http://xspf.org/ns/0/"
SPOTIGUARD_META_PREFIX = "https://spotiguard.org/ns/"

SUPPORTED_FORMATS: dict[str, str] = {
    "json": ".json",
    "xspf": ".xspf",
    "csv": ".csv",
    "jspf": ".jspf.json",
    "m3u8": ".m3u8",
}

DEFAULT_FORMATS: tuple[str, ...] = ("json", "xspf", "csv")

CSV_HEADERS = [
    "Track URI",
    "Track Name",
    "Artist Name(s)",
    "Album Name",
    "Album Artist Name(s)",
    "Album Release Date",
    "Track Duration (ms)",
    "Explicit",
    "ISRC",
    "Added By",
    "Added At",
    "Track URL",
    "Media Type",
    "Is Local",
]


def _xml_safe(value: str) -> str:
    """Strip control characters disallowed by XML 1.0."""
    return "".join(
        ch
        for ch in value
        if ch in ("\t", "\n", "\r")
        or 0x20 <= ord(ch) <= 0xD7FF
        or 0xE000 <= ord(ch) <= 0xFFFD
        or 0x10000 <= ord(ch) <= 0x10FFFF
    )


def export_json(playlist: PlaylistBackup) -> str:
    """Export playlist to canonical, lossless, git-diff-friendly JSON."""
    return json.dumps(playlist.to_dict(), indent=2, ensure_ascii=False) + "\n"


def export_xspf(playlist: PlaylistBackup) -> str:
    """Export playlist to official Xiph.Org XSPF v1 XML."""
    root = ET.Element("playlist", {"version": "1", "xmlns": XSPF_NS})

    def add_text(parent: ET.Element, tag: str, value: str | None) -> None:
        if value:
            elem = ET.SubElement(parent, tag)
            elem.text = _xml_safe(value)

    add_text(root, "title", playlist.name)
    add_text(root, "creator", playlist.owner_name or playlist.owner_id)
    add_text(root, "annotation", playlist.description)
    add_text(root, "info", playlist.url)
    add_text(root, "identifier", playlist.uri)

    track_list = ET.SubElement(root, "trackList")
    for item in playlist.items:
        track_el = ET.SubElement(track_list, "track")
        add_text(track_el, "location", item.url)
        add_text(track_el, "identifier", item.uri)
        if item.isrc:
            add_text(track_el, "identifier", f"urn:isrc:{item.isrc}")
        add_text(track_el, "title", item.name)
        add_text(track_el, "creator", ", ".join(item.artists))
        add_text(track_el, "album", item.album)
        # XSPF requires trackNum to be a positive integer (> 0).
        if item.track_number is not None and item.track_number > 0:
            add_text(track_el, "trackNum", str(item.track_number))
        if item.duration_ms >= 0:
            add_text(track_el, "duration", str(item.duration_ms))
        add_text(track_el, "image", item.image_url)

        if item.added_at:
            meta = ET.SubElement(
                track_el,
                "meta",
                {"rel": f"{SPOTIGUARD_META_PREFIX}added_at"},
            )
            meta.text = _xml_safe(item.added_at)

    ET.indent(root, space="  ")
    xml_body = ET.tostring(root, encoding="unicode")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + xml_body + "\n"


def export_jspf(playlist: PlaylistBackup) -> str:
    """Export playlist to official Xiph.Org JSPF (JSON Shareable Playlist Format)."""
    tracks: list[dict[str, object]] = []
    for item in playlist.items:
        track: dict[str, object] = {}
        if item.url:
            track["location"] = [item.url]
        identifiers = [
            ident for ident in (item.uri, f"urn:isrc:{item.isrc}" if item.isrc else None) if ident
        ]
        if identifiers:
            track["identifier"] = identifiers
        if item.name:
            track["title"] = item.name
        if item.artists:
            track["creator"] = ", ".join(item.artists)
        if item.album:
            track["album"] = item.album
        if item.track_number is not None and item.track_number > 0:
            track["trackNum"] = item.track_number
        if item.duration_ms >= 0:
            track["duration"] = item.duration_ms
        if item.image_url:
            track["image"] = item.image_url
        if item.added_at:
            track["meta"] = [{f"{SPOTIGUARD_META_PREFIX}added_at": item.added_at}]
        tracks.append(track)

    pl_obj: dict[str, object] = {"title": playlist.name}
    if playlist.owner_name or playlist.owner_id:
        pl_obj["creator"] = playlist.owner_name or playlist.owner_id
    if playlist.description:
        pl_obj["annotation"] = playlist.description
    if playlist.url:
        pl_obj["info"] = playlist.url
    if playlist.uri:
        pl_obj["identifier"] = playlist.uri
    pl_obj["track"] = tracks

    return json.dumps({"playlist": pl_obj}, indent=2, ensure_ascii=False) + "\n"


def export_csv(playlist: PlaylistBackup) -> str:
    """Export playlist to Exportify-compatible UTF-8 CSV."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(CSV_HEADERS)

    for item in playlist.items:
        writer.writerow(
            [
                item.uri,
                item.name,
                ", ".join(item.artists),
                item.album,
                ", ".join(item.album_artists),
                item.release_date,
                item.duration_ms,
                "true" if item.explicit else "false",
                item.isrc or "",
                item.added_by or "",
                item.added_at or "",
                item.url or "",
                item.type,
                "true" if item.is_local else "false",
            ]
        )

    return buf.getvalue()


def export_m3u8(playlist: PlaylistBackup) -> str:
    """Export playlist to Extended M3U (UTF-8)."""
    safe_playlist_name = playlist.name.replace("\r", " ").replace("\n", " ")
    lines = ["#EXTM3U", f"#PLAYLIST:{safe_playlist_name}"]

    for item in playlist.items:
        duration_sec = round(item.duration_ms / 1000) if item.duration_ms > 0 else -1
        artist_str = ", ".join(item.artists)
        display = f"{artist_str} - {item.name}" if artist_str else item.name
        display = display.replace("\r", " ").replace("\n", " ")
        lines.append(f"#EXTINF:{duration_sec},{display}")
        lines.append(item.url or item.uri or display)

    return "\n".join(lines) + "\n"


EXPORTERS: dict[str, Callable[[PlaylistBackup], str]] = {
    "json": export_json,
    "xspf": export_xspf,
    "csv": export_csv,
    "jspf": export_jspf,
    "m3u8": export_m3u8,
}


def parse_formats(raw_formats: str | list[str] | tuple[str, ...]) -> list[str]:
    """Parse and validate a comma-separated list or sequence of export formats."""
    if isinstance(raw_formats, str):
        tokens = [tok.strip().lower() for tok in raw_formats.split(",") if tok.strip()]
    else:
        tokens = [str(tok).strip().lower() for tok in raw_formats if str(tok).strip()]

    if not tokens:
        raise ValueError("At least one export format must be specified.")

    deduped: list[str] = []
    for fmt in tokens:
        if fmt not in SUPPORTED_FORMATS:
            valid = ", ".join(SUPPORTED_FORMATS)
            raise ValueError(f"Unsupported format {fmt!r}. Supported formats: {valid}")
        if fmt not in deduped:
            deduped.append(fmt)

    return deduped
