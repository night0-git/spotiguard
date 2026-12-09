"""Unit tests for spotiguard."""

from __future__ import annotations

import csv
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

from spotiguard.api import SpotifyClient, SpotifyForbiddenError, TokenResponse
from spotiguard.auth import (
    DEFAULT_REDIRECT_URI,
    LocalCallbackServer,
    build_authorize_url,
    generate_pkce_pair,
    parse_callback_url,
    validate_redirect_uri,
)
from spotiguard.backup import BackupConfig, render_markdown_summary, run_backup
from spotiguard.env import load_dotenv, save_dotenv
from spotiguard.exporters import (
    XSPF_NS,
    export_csv,
    export_json,
    export_jspf,
    export_m3u8,
    export_xspf,
    parse_formats,
)
from spotiguard.models import (
    build_liked_songs_backup,
    build_playlist_backup,
    parse_media_entry,
    slugify,
)


def _sample_track_entry(use_new_item_key: bool = True) -> dict:
    payload = {
        "id": "4cOdK2wGLETKBW3PvgPWqT",
        "uri": "spotify:track:4cOdK2wGLETKBW3PvgPWqT",
        "type": "track",
        "name": "Never Gonna Give You Up",
        "artists": [{"name": "Rick Astley"}],
        "album": {
            "name": "Whenever You Need Somebody",
            "artists": [{"name": "Rick Astley"}],
            "release_date": "1987-11-12",
            "images": [{"url": "https://i.scdn.co/image/example"}],
        },
        "duration_ms": 213573,
        "explicit": False,
        "track_number": 1,
        "disc_number": 1,
        "external_ids": {"isrc": "GBARL9300135"},
        "external_urls": {"spotify": "https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT"},
        "is_local": False,
    }
    key = "item" if use_new_item_key else "track"
    return {
        "added_at": "2026-03-01T12:00:00Z",
        "added_by": {"id": "alice"},
        "is_local": False,
        key: payload,
    }


def _sample_episode_entry() -> dict:
    return {
        "added_at": "2026-03-02T09:30:00Z",
        "added_by": {"id": "alice"},
        "item": {
            "id": "ep123",
            "uri": "spotify:episode:ep123",
            "type": "episode",
            "name": "Episode 1 & Friends",
            "show": {
                "name": "Tech Talk",
                "publisher": "Tech Network",
                "images": [{"url": "https://i.scdn.co/image/show"}],
            },
            "release_date": "2026-02-15",
            "duration_ms": 1800000,
            "explicit": True,
            "external_urls": {"spotify": "https://open.spotify.com/episode/ep123"},
        },
    }


def _sample_local_entry() -> dict:
    return {
        "added_at": "2026-03-03T10:00:00Z",
        "is_local": True,
        "item": {
            "id": None,
            "uri": "spotify:local:My+Band:Demo:Garage+Track:185",
            "type": "track",
            "name": "Garage Track",
            "artists": [{"name": "My Band"}],
            "album": {"name": "Demo"},
            "duration_ms": 185000,
            "explicit": False,
            "track_number": 0,
            "is_local": True,
        },
    }


class TestModelsAndExporters(unittest.TestCase):
    def test_parse_media_entry_supports_item_and_track_keys(self) -> None:
        new_item = parse_media_entry(_sample_track_entry(use_new_item_key=True))
        old_item = parse_media_entry(_sample_track_entry(use_new_item_key=False))
        assert new_item is not None and old_item is not None
        self.assertEqual(new_item.to_dict(), old_item.to_dict())
        self.assertEqual(new_item.isrc, "GBARL9300135")
        self.assertEqual(new_item.added_by, "alice")

    def test_parse_media_entry_handles_episode_local_and_null(self) -> None:
        self.assertIsNone(parse_media_entry({"item": None}))

        episode = parse_media_entry(_sample_episode_entry())
        assert episode is not None
        self.assertEqual(episode.type, "episode")
        self.assertEqual(episode.album, "Tech Talk")
        self.assertEqual(episode.artists, ["Tech Network"])

        local = parse_media_entry(_sample_local_entry())
        assert local is not None
        self.assertTrue(local.is_local)
        self.assertIsNone(local.id)

    def test_slugify_and_file_stem(self) -> None:
        self.assertEqual(slugify("Chill Vibes 2026! / Café"), "chill-vibes-2026-cafe")
        self.assertEqual(slugify("🎵🎶"), "playlist")

        pl = build_playlist_backup(
            {
                "id": "pl_123",
                "name": "Road Trip & Chill",
                "description": "Sun &amp; sea",
                "owner": {"id": "alice", "display_name": "Alice"},
                "uri": "spotify:playlist:pl_123",
                "external_urls": {"spotify": "https://open.spotify.com/playlist/pl_123"},
                "public": True,
                "collaborative": False,
                "snapshot_id": "snap1",
            },
            [_sample_track_entry(), _sample_episode_entry(), _sample_local_entry()],
        )
        self.assertEqual(pl.description, "Sun & sea")
        self.assertEqual(pl.file_stem, "road-trip-chill__pl_123")

    def test_all_exporters_are_valid_and_deterministic(self) -> None:
        pl = build_playlist_backup(
            {
                "id": "pl_123",
                "name": "Road Trip",
                "description": "Best songs\x00 ever",
                "owner": {"id": "alice", "display_name": "Alice"},
                "uri": "spotify:playlist:pl_123",
                "external_urls": {"spotify": "https://open.spotify.com/playlist/pl_123"},
                "public": False,
                "collaborative": False,
                "snapshot_id": "snap1",
            },
            [_sample_track_entry(), _sample_episode_entry(), _sample_local_entry()],
        )

        # JSON
        json_text = export_json(pl)
        self.assertEqual(json_text, export_json(pl))
        parsed_json = json.loads(json_text)
        self.assertEqual(parsed_json["item_count"], 3)
        self.assertEqual(parsed_json["items"][0]["isrc"], "GBARL9300135")

        # XSPF XML validity and XSPF constraints (e.g. trackNum > 0)
        xspf_text = export_xspf(pl)
        self.assertEqual(xspf_text, export_xspf(pl))
        root = ET.fromstring(xspf_text)
        self.assertEqual(root.tag, f"{{{XSPF_NS}}}playlist")
        tracks = root.findall(f"{{{XSPF_NS}}}trackList/{{{XSPF_NS}}}track")
        self.assertEqual(len(tracks), 3)
        identifiers = [el.text for el in tracks[0].findall(f"{{{XSPF_NS}}}identifier")]
        self.assertIn("urn:isrc:GBARL9300135", identifiers)
        # Local track had track_number=0, which must be omitted per XSPF spec.
        self.assertIsNone(tracks[2].find(f"{{{XSPF_NS}}}trackNum"))

        # JSPF
        jspf_obj = json.loads(export_jspf(pl))
        self.assertEqual(jspf_obj["playlist"]["title"], "Road Trip")
        self.assertEqual(len(jspf_obj["playlist"]["track"]), 3)

        # CSV
        csv_text = export_csv(pl)
        rows = list(csv.reader(io.StringIO(csv_text)))
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[1][1], "Never Gonna Give You Up")
        self.assertEqual(rows[1][8], "GBARL9300135")

        # M3U8
        m3u_lines = export_m3u8(pl).splitlines()
        self.assertEqual(m3u_lines[0], "#EXTM3U")
        self.assertEqual(m3u_lines[1], "#PLAYLIST:Road Trip")
        self.assertEqual(m3u_lines[2], "#EXTINF:214,Rick Astley - Never Gonna Give You Up")

    def test_parse_formats_validation(self) -> None:
        self.assertEqual(parse_formats("xspf, json, xspf"), ["xspf", "json"])
        with self.assertRaises(ValueError):
            parse_formats("unknown")
        with self.assertRaises(ValueError):
            parse_formats("")


class TestAuthAndEnv(unittest.TestCase):
    def test_redirect_uri_rejects_localhost_and_accepts_loopback(self) -> None:
        validate_redirect_uri(DEFAULT_REDIRECT_URI)
        validate_redirect_uri("http://[::1]:8888/callback")
        validate_redirect_uri("https://example.com/callback")

        with self.assertRaises(ValueError):
            validate_redirect_uri("http://localhost:8888/callback")
        with self.assertRaises(ValueError):
            validate_redirect_uri("http://example.com/callback")

    def test_pkce_and_authorize_url_and_callback_parsing(self) -> None:
        verifier, challenge = generate_pkce_pair()
        self.assertGreaterEqual(len(verifier), 43)
        self.assertNotIn("=", challenge)

        url = build_authorize_url(
            client_id="cid123",
            redirect_uri=DEFAULT_REDIRECT_URI,
            state="state-xyz",
            code_challenge=challenge,
        )
        self.assertIn("code_challenge_method=S256", url)
        self.assertIn("playlist-read-private", url)

        code = parse_callback_url(
            f"{DEFAULT_REDIRECT_URI}?code=abc123&state=state-xyz",
            expected_state="state-xyz",
        )
        self.assertEqual(code, "abc123")

        with self.assertRaises(RuntimeError):
            parse_callback_url(
                f"{DEFAULT_REDIRECT_URI}?code=abc123&state=wrong",
                expected_state="state-xyz",
            )
        with self.assertRaises(RuntimeError):
            parse_callback_url(
                f"{DEFAULT_REDIRECT_URI}?error=access_denied&state=state-xyz",
                expected_state="state-xyz",
            )

    def test_local_callback_server_end_to_end(self) -> None:
        # Bind an ephemeral free port on 127.0.0.1 first so there is no startup race.
        with LocalCallbackServer("http://127.0.0.1:0/callback", expected_state="s123") as server:
            port = server.port
            redirect_uri = f"http://127.0.0.1:{port}/callback"
            result: dict[str, str] = {}

            def _wait() -> None:
                result["code"] = server.wait_for_code(timeout_seconds=10)

            thread = threading.Thread(target=_wait, daemon=True)
            thread.start()

            # Send a stray /favicon.ico first, then the actual OAuth callback.
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/favicon.ico", timeout=2)
            except urllib.error.HTTPError as exc:
                self.assertEqual(exc.code, 404)
                exc.close()

            with urllib.request.urlopen(
                f"{redirect_uri}?code=secret_code&state=s123", timeout=2
            ) as resp:
                self.assertEqual(resp.status, 200)
                self.assertIn(b"Authorization Complete", resp.read())

            thread.join(timeout=5)
            self.assertEqual(result.get("code"), "secret_code")

    def test_dotenv_save_and_load_preserves_other_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text(
                "# comment\nKEEP_ME=hello\nSPOTIFY_CLIENT_ID=old\n", encoding="utf-8"
            )

            save_dotenv(
                {
                    "SPOTIFY_CLIENT_ID": "new_id",
                    "SPOTIFY_REFRESH_TOKEN": "tok 123",
                },
                path=env_path,
            )
            content = env_path.read_text(encoding="utf-8")
            self.assertIn("KEEP_ME=hello", content)
            self.assertIn("SPOTIFY_CLIENT_ID=new_id", content)
            self.assertIn('SPOTIFY_REFRESH_TOKEN="tok 123"', content)

            with mock.patch.dict(os.environ, {}, clear=True):
                loaded = load_dotenv(env_path)
                self.assertEqual(loaded["SPOTIFY_CLIENT_ID"], "new_id")
                self.assertEqual(os.environ["SPOTIFY_REFRESH_TOKEN"], "tok 123")


class _FakeSpotifyClient(SpotifyClient):
    """In-memory fake SpotifyClient for testing backup orchestration."""

    def __init__(
        self, playlists: list[dict], items_by_id: dict[str, list[dict]], saved_tracks: list[dict]
    ):
        super().__init__(client_id="cid", refresh_token="rt", access_token="at")
        self._playlists = playlists
        self._items_by_id = items_by_id
        self._saved_tracks = saved_tracks

    def get_current_user(self) -> dict:
        return {"id": "alice", "display_name": "Alice"}

    def get_current_user_playlists(self) -> list[dict]:
        return list(self._playlists)

    def get_playlist_items(self, playlist_id: str) -> list[dict]:
        if playlist_id not in self._items_by_id:
            raise SpotifyForbiddenError("Forbidden", status_code=403)
        return list(self._items_by_id[playlist_id])

    def get_saved_tracks(self) -> list[dict]:
        return list(self._saved_tracks)


class TestBackupOrchestration(unittest.TestCase):
    def test_backup_handles_403_determinism_renames_and_pruning(self) -> None:
        playlists = [
            {
                "id": "p_owned",
                "name": "My Mix",
                "description": "Daily mix",
                "owner": {"id": "alice", "display_name": "Alice"},
                "uri": "spotify:playlist:p_owned",
                "external_urls": {"spotify": "https://open.spotify.com/playlist/p_owned"},
                "public": False,
                "collaborative": False,
                "snapshot_id": "s1",
                "items": {"total": 1},
            },
            {
                "id": "p_editorial",
                "name": "Spotify Editorial",
                "description": "",
                "owner": {"id": "spotify", "display_name": "Spotify"},
                "uri": "spotify:playlist:p_editorial",
                "external_urls": {"spotify": "https://open.spotify.com/playlist/p_editorial"},
                "public": True,
                "collaborative": False,
                "snapshot_id": "s2",
                "items": {"total": 50},
            },
        ]
        items_by_id = {"p_owned": [_sample_track_entry()]}
        saved_tracks = [_sample_track_entry(use_new_item_key=False)]

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "backups"
            summary_path = Path(tmp) / "summary.md"

            # First run: backs up Liked Songs + owned playlist, records 403 as restricted.
            summary_path.write_text("## Earlier Service\n\nAll good.\n", encoding="utf-8")
            client = _FakeSpotifyClient(playlists, items_by_id, saved_tracks)
            config = BackupConfig(
                output_dir=out_dir,
                formats=["json", "xspf", "csv"],
                include_liked=True,
                summary_file=summary_path,
            )
            report1 = run_backup(client, config)
            self.assertEqual(report1.backed_up_count, 2)
            self.assertEqual(report1.restricted_count, 1)
            self.assertEqual(report1.files_written, 7)  # 2 playlists * 3 formats + index.json
            self.assertTrue((out_dir / "xspf" / "my-mix__p_owned.xspf").is_file())
            self.assertTrue((out_dir / "json" / "liked-songs.json").is_file())
            summary_text = summary_path.read_text(encoding="utf-8")
            self.assertIn("## Earlier Service", summary_text)
            self.assertIn("spotiguard Backup Summary", summary_text)

            # Second identical run: zero files written (git diff stays completely clean).
            report2 = run_backup(client, config)
            self.assertEqual(report2.files_written, 0)

            # Rename playlist: old slug file is removed cleanly and new slug is written.
            playlists[0]["name"] = "My Renamed Mix"
            report3 = run_backup(client, config)
            self.assertEqual(report3.files_renamed, 3)
            self.assertFalse((out_dir / "xspf" / "my-mix__p_owned.xspf").exists())
            self.assertTrue((out_dir / "xspf" / "my-renamed-mix__p_owned.xspf").is_file())

            # Remove playlist from Spotify without --prune: backup file is preserved.
            client_deleted = _FakeSpotifyClient([], {}, saved_tracks)
            report4 = run_backup(client_deleted, config)
            self.assertEqual(report4.files_pruned, 0)
            self.assertTrue((out_dir / "xspf" / "my-renamed-mix__p_owned.xspf").is_file())

            # With --prune: deleted playlist files are removed.
            config_prune = BackupConfig(
                output_dir=out_dir,
                formats=["json", "xspf", "csv"],
                include_liked=True,
                prune=True,
            )
            report5 = run_backup(client_deleted, config_prune)
            self.assertEqual(report5.files_pruned, 3)
            self.assertFalse((out_dir / "xspf" / "my-renamed-mix__p_owned.xspf").exists())

    def test_client_tracks_rotated_refresh_token(self) -> None:
        client = SpotifyClient(client_id="cid", refresh_token="old_rt")
        with mock.patch(
            "spotiguard.api.exchange_token",
            return_value=TokenResponse(
                access_token="new_at",
                token_type="Bearer",
                expires_in=3600,
                refresh_token="new_rt",
            ),
        ):
            token = client.refresh_access_token()
        self.assertEqual(token, "new_at")
        self.assertEqual(client.refresh_token, "new_rt")
        self.assertEqual(client.rotated_refresh_token, "new_rt")

    def test_liked_songs_model(self) -> None:
        liked = build_liked_songs_backup(
            {"id": "alice", "display_name": "Alice"},
            [_sample_track_entry(use_new_item_key=False)],
        )
        self.assertEqual(liked.file_stem, "liked-songs")
        self.assertEqual(len(liked.items), 1)
        with tempfile.TemporaryDirectory() as tmp:
            summary = render_markdown_summary(
                run_backup(
                    _FakeSpotifyClient([], {}, [_sample_track_entry(use_new_item_key=False)]),
                    BackupConfig(output_dir=Path(tmp), formats=["json"]),
                ),
                ["json"],
            )
        self.assertIn("Liked Songs", summary)


if __name__ == "__main__":
    unittest.main()
