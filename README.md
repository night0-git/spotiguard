# spotiguard

A zero-dependency, Python-only tool that backs up your Spotify playlists and Liked Songs into standard, git-friendly formats and keeps them versioned automatically with GitHub Actions.

## Why spotiguard

- **Zero runtime dependencies, managed with `uv`:** Uses only the Python 3.10+ standard library at runtime, packaged with `uv_build` and runnable directly via `uvx` without cloning.
- **Up to date with the 2026 Spotify Web API:** Uses the current `GET /v1/playlists/{id}/items` endpoint, handles both `item` and `track` payload schemas, uses loopback IP redirect URIs (`127.0.0.1` instead of deprecated `localhost`), and degrades gracefully on Development Mode `403` responses for followed playlists.
- **Official and portable backup formats:** Exports deterministic files in XSPF (Xiph.Org open standard), lossless JSON, and Exportify-compatible CSV by default, plus optional JSPF and M3U8.
- **Clean Git diffs:** Files contain no volatile fetch timestamps, so unchanged playlists produce zero diff and GitHub Actions only commits when something actually changes.
- **Private by design:** Keep `spotiguard` as a public tool while storing your own backups and secrets in a separate **private** repository. Requests only read-only Spotify scopes (`playlist-read-private`, `playlist-read-collaborative`, `user-library-read`) and preserves deleted playlists unless `--prune` is explicitly enabled.

## Output Formats

By default, spotiguard writes to `backups/` in three complementary formats:

| Format | Flag | Standard / Compatibility | Best For |
| --- | --- | --- | --- |
| **XSPF** (`.xspf`) | `xspf` | Official [Xiph.Org XSPF v1](https://xspf.org/) XML standard | Open archival format supported by VLC, Soundiiz, Strawberry, Clementine |
| **JSON** (`.json`) | `json` | Canonical lossless schema (`schema_version: 1`) | Full-fidelity archive, programmatic restore, easy `jq`/Python inspection |
| **CSV** (`.csv`) | `csv` | Exportify-compatible UTF-8 CSV (includes ISRC, URIs, dates) | Excel, Google Sheets, Soundiiz, TuneMyMusic, cross-platform migration |
| **JSPF** (`.jspf.json`) | `jspf` | Official [Xiph.Org JSPF](https://xspf.org/jspf/) JSON standard | ListenBrainz / MusicBrainz ecosystem (opt-in) |
| **M3U8** (`.m3u8`) | `m3u8` | Extended M3U UTF-8 | Generic media players (opt-in) |

Every backup run also writes `backups/index.json`, a deterministic catalog summarizing all backed-up playlists, track counts, file paths, and any restricted playlists.

```text
backups/
├── index.json
├── csv/
│   ├── liked-songs.csv
│   └── road-trip__37i9dQZF1DXcBWIGoYBM5M.csv
├── json/
│   ├── liked-songs.json
│   └── road-trip__37i9dQZF1DXcBWIGoYBM5M.json
└── xspf/
    ├── liked-songs.xspf
    └── road-trip__37i9dQZF1DXcBWIGoYBM5M.xspf
```

## Quick Start (Recommended: Private Backup Repo)

You do not need to fork this repository. Create a separate **private** repository to store your playlists and secrets so your private playlists and Liked Songs stay private.

### 1. Create (or Reuse) a Private Backup Repository

You can use either a dedicated private repository or a subfolder (such as `spotify/`) inside an existing general-backups repository (`spotify/`, `foo1/`, `foo2/`).

Inside your **private** backup repository, copy [examples/spotify-backup.yml](examples/spotify-backup.yml) into `.github/workflows/spotify-backup.yml`:

```bash
mkdir -p .github/workflows
curl -fsSL https://raw.githubusercontent.com/night0-git/spotiguard/main/examples/spotify-backup.yml \
  -o .github/workflows/spotify-backup.yml
echo ".env" >> .gitignore
```

By default, the workflow writes backups to `spotify/`. To use a different folder (for example, `music/spotify` or `backups`), choose either option:
- Edit `DEFAULT_OUTPUT_DIR` near the top of `.github/workflows/spotify-backup.yml`, **or**
- Set the repository variable `SPOTIGUARD_OUTPUT_DIR` in GitHub (`Settings -> Secrets and variables -> Actions -> Variables`).

Then commit and push the workflow:

```bash
git add .github/workflows/spotify-backup.yml .gitignore
git commit -m "ci: add spotify backup workflow"
git push
```

The workflow only stages the configured Spotify folder and runs `git pull --rebase` before pushing, so it safely coexists with other backup folders and workflows in the same repository.

### 2. Create a Spotify Developer App

1. Open the [Spotify Developer Dashboard](https://developer.spotify.com/dashboard) and click **Create app**.
   - Note: Spotify's developer policy requires an active Spotify Premium account to manage a Development Mode app.
2. Fill in an app name (for example, `spotiguard`) and description.
3. Under **Redirect URIs**, add this exact loopback IP address:
   ```text
   http://127.0.0.1:8888/callback
   ```
   (Do not use `localhost`: Spotify rejects `http://localhost` redirect URIs.)
4. Under **Which API/SDKs are you planning to use?**, select **Web API**.
5. Save the app, then open **Settings** to copy your **Client ID** and **Client Secret**.

### 3. Authorize Your Spotify Account

Inside your local backup repository, run the interactive authorization wizard (requires [uv](https://docs.astral.sh/uv/)):

```bash
uvx --from git+https://github.com/night0-git/spotiguard spotiguard auth
```

What happens:
1. spotiguard prompts for your **Client ID** and **Client Secret**.
   - Keeping the Client Secret (Standard Authorization Code Flow) is strongly recommended for GitHub Actions because Spotify keeps the resulting refresh token reusable without rotating it on every refresh.
2. It starts a temporary local callback server on `127.0.0.1:8888` and opens Spotify's permission screen in your browser.
3. Once you approve the read-only scopes, spotiguard exchanges the code for a refresh token, verifies your account via `/v1/me`, and offers to save credentials to a local gitignored `.env` file (`chmod 600`).

Running over SSH or on a headless machine? Use manual paste mode instead:

```bash
uvx --from git+https://github.com/night0-git/spotiguard spotiguard auth --manual
```

### 4. Upload Secrets to Your Private Backup Repo

Add your three credentials as **Repository Secrets** in your **private backup repo** (`Settings -> Secrets and variables -> Actions -> Secrets`):

- `SPOTIFY_CLIENT_ID`
- `SPOTIFY_CLIENT_SECRET`
- `SPOTIFY_REFRESH_TOKEN`

If you saved them to `.env` in step 3 and have the [GitHub CLI (`gh`)](https://cli.github.com/) installed, run this inside your private backup repo:

```bash
gh secret set -f .env
```

### 5. Run and Verify

1. Open the **Actions** tab in your **private backup repo**.
2. Select **Spotify Backup** and click **Run workflow** (or run `gh workflow run spotify-backup.yml`) to trigger a manual backup immediately.
3. From then on, the workflow runs automatically on the cron schedule in `.github/workflows/spotify-backup.yml` (default: every 2 hours at `:17` past the hour) and only creates a commit when playlist contents change.

You can also run backups or verify credentials locally at any time:

```bash
uvx --from git+https://github.com/night0-git/spotiguard spotiguard check
uvx --from git+https://github.com/night0-git/spotiguard spotiguard backup
```

## Customization

### CLI Options

```bash
# Choose specific export formats
spotiguard backup --formats json,xspf,csv,jspf,m3u8

# Back up only playlists you own or collaborate on
spotiguard backup --owned-only

# Skip Liked Songs
spotiguard backup --no-liked

# Remove backup files when a playlist is deleted from Spotify
spotiguard backup --prune

# Write to a custom directory
spotiguard backup --output my-backups
```

### GitHub Actions Variables (Optional, No YAML Editing Needed)

Configure the scheduled workflow in your private backup repo under `Settings -> Secrets and variables -> Actions -> Variables`:

| Variable | Default | Description |
| --- | --- | --- |
| `SPOTIGUARD_OUTPUT_DIR` | `DEFAULT_OUTPUT_DIR` (`spotify`) | Folder inside the repo where Spotify backups are written (e.g. `spotify` or `music/spotify`). |
| `SPOTIGUARD_FORMATS` | `json,xspf,csv` | Comma-separated list of formats (`json`, `xspf`, `csv`, `jspf`, `m3u8`). |
| `SPOTIGUARD_INCLUDE_LIKED` | `true` | Set to `false` to skip Liked Songs. |
| `SPOTIGUARD_OWNED_ONLY` | `false` | Set to `true` to skip followed playlists owned by other users. |
| `SPOTIGUARD_PRUNE` | `false` | Set to `true` to remove files for playlists deleted from Spotify. |

## Adding to an Existing Backup Workflow

Already have a cron workflow backing up other services in one repository? Running multiple services in a single job saves GitHub Actions minutes (since jobs round up per minute) and avoids push collisions. Add one step (assuming `astral-sh/setup-uv` is already in the job):

```yaml
- name: Back up Spotify playlists
  env:
    SPOTIFY_CLIENT_ID: ${{ secrets.SPOTIFY_CLIENT_ID }}
    SPOTIFY_CLIENT_SECRET: ${{ secrets.SPOTIFY_CLIENT_SECRET }}
    SPOTIFY_REFRESH_TOKEN: ${{ secrets.SPOTIFY_REFRESH_TOKEN }}
  run: |
    uvx --from git+https://github.com/night0-git/spotiguard \
      spotiguard backup --output spotify --summary-file "$GITHUB_STEP_SUMMARY"
```

`--summary-file` appends to `$GITHUB_STEP_SUMMARY` without overwriting summaries from earlier steps, and spotiguard only touches the `--output` directory.

## Moving Your Backup Directory Later

`index.json` stores relative paths (`json/...`, `xspf/...`, `csv/...`), so if you ever want to relocate your backup folder later, move it with `git mv` and update `DEFAULT_OUTPUT_DIR` (or `SPOTIGUARD_OUTPUT_DIR`):

```bash
git mv spotify music/spotify
git commit -m "spotify: move backups to music/spotify/"
git push
```

## Notes on Spotify API Limits (2026)

- **Followed / editorial playlists (`403 Forbidden`):** Under Spotify's Development Mode restrictions, reading items from playlists you follow that are owned by Spotify or other accounts may return `HTTP 403 Forbidden`. spotiguard does not fail on these: it logs a warning, records the playlist metadata in `backups/index.json` with `"status": "restricted"`, and continues backing up all your owned playlists, collaborative playlists, and Liked Songs. Set `SPOTIGUARD_OWNED_ONLY=true` (or pass `--owned-only`) if you prefer to ignore followed playlists completely.
- **Playlist renames:** Filenames use `<slug>__<playlist-id>.<ext>`. When you rename a playlist on Spotify, spotiguard removes the old slug file for that ID and writes the new one so Git tracks it as a clean rename without duplicates.
- **Deleted playlists:** By default, existing files in `backups/` are kept even if a playlist disappears from Spotify, protecting against accidental deletions. Pass `--prune` (or set `SPOTIGUARD_PRUNE=true`) if you want your working tree to mirror only active playlists (deleted versions always remain in Git history).

## Packaging & Development

spotiguard is managed and packaged with `uv` (`uv_build` backend):

```bash
# Install globally as a uv tool
uv tool install git+https://github.com/night0-git/spotiguard
spotiguard --help

# Local development
uv sync
uv run ruff format .
uv run ruff check .
uv run python -W default -m unittest discover -s tests -v
uv build
```
