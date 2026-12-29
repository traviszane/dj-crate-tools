# OCDJ: Library & Tag Hygiene for DJs

Website and step-by-step install guide: **https://ocdj.traviszane.com** (source in `docs/`).
The repo is `dj-crate-tools` and the command is `crate`.

Local tools to organize, quality-check and grow a DJ library on a Mac, around Rekordbox.
Free to run (MusicBrainz, Discogs, Last.fm, LRCLIB for lyrics, with Deezer and iTunes Search as backups for messy tags, and the Gemini free tier). Your library data stays in `private/`.

| Command | What it does |
|---|---|
| `crate service install` | Keep the review app running in the background from login, for a dock icon. `uninstall` / `status` too. |
| `crate app` | **Start here.** Opens the review app in your browser (local only): see every track's current tags next to what OCDJ proposes, filter and sort by bin, hashtag, origin, language or quality, accept or reject matches, choose bins, skip tracks, then write with a confirmation. Buttons run lookups, the audit, vibes, set roles (opener, booster, maintainer, reset, peak, pivot) and playlists. **Build a set** turns a description or a few clicks (place, shape, genres, country, language, length) into an ordered set from songs you own, with lock, swap and reorder, then sends it to Rekordbox as a playlist. **Find new music** suggests songs you don't have. |
| `crate discover [--bin "House / Dance"] [--list]` | The same suggestions from the command line: songs you don't have, picked from your artists, labels and styles, with the reason for each. |
| `crate audit [--sample N]` | Spectral check of both folders: Lossless / True 320 / Suspect / Likely transcode / Low bitrate. HTML + CSV. |
| `crate tag [--limit N] [--vibes] [--write] [--overwrite genre,...]` | Metadata lookups, one genre bucket, #hashtags, country + language, optional Gemini vibes + energy. Dry run unless `--write`. |
| `crate languages` | What language every song is sung in, or that it has no words: from lyrics on LRCLIB, then by listening to the songs with none online (on your Mac, macOS 26 or later), then Gemini for what is still open. Guesses are marked in the app and never written. Runs by itself after **Look up tracks** in the app. |
| `crate playlists` | Playlists-only Rekordbox XML (To Sort, genre buckets, HQ Upgrade List, Needs Review, By Language, By Country, Check Origin). |
| `crate upgrades` | Pairs new HQ files with old copies; swap checklist (Relocate vs re-create cues). |
| `crate buy-list --from <source>` | `rekordbox:"Name"`, `rules`, `wants` (your Find new music want list), `spotify:<url>`, `csv:<file>` -> HTML buy list (Compare button) + CSV. |
| `crate spotify-login` / `crate status` / `crate restore-tags` | Setup and safety. |

## Setup

```bash
make setup && make test
cp .env.example .env      # then paste your keys into .env yourself
brew install ffmpeg       # needed by crate audit
```

Put your folder paths in `private/local.toml` (gitignored). The main folder holds everything you
have; the HD folder holds clean WAV/AIFF/FLAC/320 copies you buy later. Subfolders (such as dated
imports like `2026_04_21 Import`) are scanned too. Files and folders are never moved, renamed or reorganized.

```toml
[library]
main_folder = "/Users/you/Music/DJ Library"
hd_folder = "/Users/you/Music/DJ Library - HD"
```

Export your Rekordbox library (File > Export Collection in xml format) to `private/rekordbox.xml`.

### Keys (all in `.env`; free unless noted)

- `DISCOGS_TOKEN`: discogs.com > Settings > Developers > Generate new token.
- `LASTFM_API_KEY`: last.fm/api/account/create (only the API key is needed).
- `GEMINI_API_KEY`: aistudio.google.com/apikey (only for `--vibes`).
- `SPOTIFY_CLIENT_ID` / `SPOTIFY_CLIENT_SECRET`: developer.spotify.com/dashboard > Create app; Redirect URI
  `http://127.0.0.1:8888/callback` (Spotify rejects `localhost`); choose Web API; copy the Client ID and
  View client secret. Development mode needs Premium, allows 5 users, and only reads playlists you own or
  collaborate on: copy someone else's playlist into your own first (select all > Add to playlist > New playlist).
- `YOUTUBE_API_KEY` (optional, for DJ sets in Find new music): console.cloud.google.com > create a project > APIs &
  Services > Library > YouTube Data API v3 > Enable, then Credentials > Create credentials > API key. Under API
  restrictions choose YouTube Data API v3 only. A search run uses about 900 of the 10,000 free units a day.
- `SOUNDCLOUD_CLIENT_ID` / `SOUNDCLOUD_CLIENT_SECRET` (optional): soundcloud.com/you/apps > Register a new application.
  SoundCloud requires a paid Artist Pro account for this.

## Finding new music

The **Find new music** tab looks at the artists, labels and styles in your bins and asks each source for songs you don't
have: Deezer (similar artists, mixes, playlists; no key), Spotify (this year's releases on your labels and by your
artists), Discogs (records collectors want or own most), and with their keys YouTube (tracklists under DJ sets) and
SoundCloud (related tracks, tracklists under mixes). Every song shows why it was picked and plays a 30-second preview when
Deezer has one. **Want** keeps it on a want list with store links; **Not for me** hides it; both teach the next search.
**Check a tracklist** takes pasted text from any set and shows what you're missing. Only official APIs, no scraping, so
1001Tracklists isn't searched: paste its text instead. Only names of artists, songs, labels and styles are sent out.

## Reviewing before anything is written

`crate app` (or `make app`) opens http://127.0.0.1:8770 in your browser. Nothing leaves your Mac
and nothing is written until you confirm.

**Languages by listening (optional):** on macOS 26 or later, OCDJ listens to songs with no lyrics online, using
what macOS already has, to hear whether anyone sings and whether it's English. To also tell Spanish from
Japanese and so on, add Whisper (574 MB, runs only on your Mac):

```bash
.venv/bin/pip install -e ".[whisper]"
mkdir -p private/models && curl -L -o private/models/ggml-large-v3-turbo-q5_0.bin https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo-q5_0.bin
```

**No Terminal needed after setup:** `crate service install` keeps the app running in the background
from login (one launchd file, `~/Library/LaunchAgents/com.ocdj.crate.plist`; logs in
`private/logs/app.log`). Then add http://127.0.0.1:8770 to your dock: Chrome ⋮ > Cast, save and
share > Install page as app, or Safari File > Add to Dock. `crate service uninstall` removes it.

1. **Look up tracks** (button). Results are saved as it goes; you can stop any time.
2. **Review.** Each row shows the Genre it has now and the bin it will get, the hashtags that will
   go into Comments, origin, language and quality grade. Click a row for the full before/after,
   the matches it found (with links) and your options. The play button on each track plays 30 seconds
   from its main part; the player at the bottom can jump, set the bin and go to the next song. Start with the *Needs review* and *No bin* chips.
3. **Decide.** Accept or reject a match, choose a bin, fix country or language, or skip a track.
   The *Tags mixed up* chip lists files whose Artist/Title are scrambled (e.g. no artist and
   Title `Gunk - Overmono`), with the fix OCDJ found; **Fix artist & title** (one track or in bulk)
   writes it on your next write. Artist and Title never change unless you accept a fix.
   Select several rows to do it in bulk. The *Unmapped genres* tab sends a genre to a bin (it
   edits `buckets.toml` for you). Your decisions always win over lookups, in the app and in the
   `crate` commands. A bin you set yourself (Genre already a bin name) is never replaced.
4. **Write.** *Review & write* shows how many files and fields will change. Tags are backed up
   first; WAV files are never written. Then in Rekordbox: select the tracks > Reload Tag.

After that, in Rekordbox you can sort by the Genre column, search Comments for a hashtag
(`#lang-spanish`), or build Intelligent Playlists on both.

## Why #hashtags in Comments

Rekordbox XML cannot carry My Tag values, so detailed genres, vibes, origin (`#from-japan`) and language
(`#lang-spanish`) go into Comments as hashtags. Genre holds one bucket from `buckets.toml`. Intelligent
Playlists can then filter on both, e.g. Genre is "House / Dance" AND Comments contains "#lang-spanish",
or Rating >= 4 AND Genre is "Latin / Afro".

## Writing tags safely

`crate tag --write` backs up each file's tags to `private/backups/tags/` first, never touches WAV files, and
keeps fields you filled in unless `--overwrite` names them (or `[tagging] overwrite` in
`private/local.toml`). When Genre is replaced by a bucket, the old genre is kept in Comments as a
hashtag (`J-Pop` becomes `#j-pop`), so nothing is lost. Then in Rekordbox select the tracks > right-click >
Reload Tag. Cue points and beatgrids are stored by Rekordbox and are not affected. `crate restore-tags --all` undoes it.

## Import the playlists (playlists only)

1. Back up first: File > Library > Backup Library.
2. Preferences > Advanced > Database > rekordbox xml: choose the `crate-playlists-*.xml` from `private/output/`.
3. Preferences > View: show "rekordbox xml" in the tree.
4. In the sidebar open rekordbox xml > Playlists > crate, right-click a playlist > Import Playlist.

Never use "Import to Collection" on the whole file. The XML carries no cues, grids, ratings or play counts.

## Open this in any coding agent

This repo works the same in Google Antigravity, Gemini CLI, Claude Code or any agent that reads
`AGENTS.md`. Nothing here needs a Claude account.

- **Instructions:** [AGENTS.md](AGENTS.md) holds everything an agent needs. `CLAUDE.md` is a
  one-line pointer to it. Skills live in `.agents/skills/<name>/SKILL.md`, which Antigravity
  reads directly (`.claude/skills` is a link to the same folder).
- **Test command:** `make setup && make test`. It runs offline and needs no keys.
- **AI calls:** every model call goes through `ask()` in `src/crate/ai.py`, on the Gemini free
  tier. Put `GEMINI_API_KEY` in `.env` locally (copy `.env.example`); GitHub Actions read the
  repo secret of the same name.
- **MCP server:** `make mcp` starts it on stdio. To add it in Antigravity, see "MCP server" in
  AGENTS.md.
- **Schedules:** none. Everything runs locally on your Mac; GitHub Actions only run the tests.

## MCP

`make mcp` starts read-only tools: `search_my_library`, `build_buy_list`, `quality_report`. See AGENTS.md.

MIT licensed.
