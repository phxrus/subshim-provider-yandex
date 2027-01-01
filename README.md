# subshim-provider-yandex

Yandex Music provider for [subshim](https://github.com/phxrus/subshim).

A Subsonic-compatible gateway that lets Subsonic clients (Symfonium, DSub,
Feishin, substreamer, …) play music from Yandex Music. This package is a
separate, installable distribution that registers a `MusicProvider` subclass in
the `subshim.providers` entry-point group.

The Yandex implementation searches and resolves tracks, albums and artists,
streams audio, and serves cover art through the Yandex Music API. The package is
**not** a scaffold and does not raise `NotImplementedError`.

## Implemented features

Declared in `YandexProvider.capabilities`:

| Capability | What it does |
|---|---|
| `search` | Search Yandex Music tracks by query (real `result.<type>s.results` and legacy `result.<type>s.items` shapes; empty text is safe). |
| `get_track` | Get a single track by Yandex ID, including codec/bitrate/size metadata for Subsonic. |
| `get_album` | Get an album with its tracks by Yandex ID (`/albums/{id}/with-tracks`). |
| `get_artist` | Get an artist by numeric Yandex ID via `/artists/{id}` and `/artists/{id}/direct-albums` (with `counts`), or by legacy name lookup. |
| `stream` | Open a quality-aware audio stream for a track (XML `downloadInfoUrl` direct-link resolution, AES-CTR FLAC decryption, preview-only rejection). |
| `cover_art` | Fetch cover art bytes; strips `yandex:`/`cover:` prefixes, expands `%%` cover URIs, returns `None` (Subsonic 404) when absent. |
| `library_tracks` | List all library artists/albums (getIndexes-style). |
| `playlists` | List user playlists and fetch a single playlist with tracks. |
| `starred` | List user's liked tracks and add/remove a single track (star/unstar). |
| `lyrics` | Get track lyrics (`get_lyrics`): plain text or synced lines with start offsets. |
| `similar_songs` | Similar tracks for a track/album/artist ID (`yandex:track:ID` → `/tracks/{id}/similar`, `yandex:album:ID` → similar to first track, `yandex:artist:ID` → artist's own tracks). |

Yandex-specific: lyrics for plus-only tracks (and 404/empty responses) return `None`; synced lyrics come with timed lines.

## Real Yandex API compatibility

- **Search**: real `/search` responses use `result.<type>s.results`; legacy/mock
  responses use `result.<type>s.items`. Both are accepted. Empty text returns
  `result: "text-is-empty"` (a string), which yields an empty result instead of
  an error.
- **Streams**: `/tracks/{id}/download-info` entries may contain only
  `downloadInfoUrl` (no `directLink`). The provider fetches that XML and builds
  `https://{host}/get-mp3/{s}/{ts}{path}?trackId={id}`. Entries that already
  have `directLink` (legacy/mock shapes) and encrypted FLAC handling keep
  working. Single-object and list `result` shapes are both accepted.
- **Track metadata for Subsonic**: the track API omits codec/bitrate and often
  reports `fileSize: 0`. `Track.codec` and `Track.bitrate` are filled from API
  fields when present, otherwise with defaults (`mp3`, 320 kbps; FLAC/AAC get
  their own default bitrates), so Subsonic clients receive non-empty
  `contentType`, `suffix` and `bitRate`. `Track.file_size` is filled only from
  actual size sources (cached stream `Content-Length` / `Content-Range` totals
  or nested `downloadInfo.fileSize`) and stays unset when unknown, so clients
  are not given a wrong nominal/estimated size for Range end-seeks.
- **Audiocourses/podcast episodes**: Yandex may return `artists: []` on the
  track and its album. Track/album/playlist/search mappers therefore resolve
  `artist` and `album_artist` as track artists → album artists → album title →
  label name → `Unknown Artist`; `artist_id` is populated only from an actual
  numeric Yandex artist ID and is never synthesized.
- **Album-less tracks and podcast metadata limits**: user-uploaded tracks can
  return `albums: []` with a structured `metaData` object (`album`, `number`,
  `volume`, `year`, `genre`) and optional `ugcArtistName`; the mapper uses those
  fields and leaves `album_id` unset. Catalog track `50940521` ("I Got 5 On
  It", "Tethered Mix from US") returns `albums: []` with no `metaData` or
  `ugcArtistName`: its artists resolve to `Michael Abels, Luniz, Michael
  Marshall` with `artist_id` `2616084`, while `album`, `album_id`, and
  `track_number` stay `None` because Yandex exposes no linked album entity/ID
  (artist albums and search do not contain it). Podcast episode `66853678`
  resolves its album (`10935633`, "Увеличение продуктивности"), track number
  `5`, disc `1`, track count `5`, year `2020`, and album-title artist fallback,
  but `artist_id` stays `None`: track and album `artists` are empty and the
  album `labels` entry (`Яндекс Музыка`, id `2615544`) is a label entity, not
  an artist, so no numeric artist ID exists upstream. The provider never
  synthesizes IDs or uses a label ID as an artist ID.
- **Covers**: `coverUri` values like `avatars.yandex.net/get-music-content/.../%%`
  have `%%` expanded to the requested size and get an `https://` scheme/host.
  Artist `cover` objects from `/search` (`{"type", "uri", "prefix"}`) use their
  `uri`; `get_cover` strips `yandex:` and `cover:` prefixes from incoming ids
  (`yandex:cover:<uri>`) and returns `None` on 404/400/empty id.
- **Artists**: `albumCount` is `counts.directAlbums + counts.alsoAlbums` and
  `trackCount` is `counts.tracks`. `get_artist` loads the artist from
  `/artists/{id}` (`result.artist`) and direct albums from
  `/artists/{id}/direct-albums?page=&page-size=` (`result.albums`); a numeric
  404 returns `None` without trying `/albums`.
- **Errors and retries**: API errors log the request method/path/params with
  token-like values masked (never the OAuth token). HTTP 429 and 5xx responses
  are retried up to 3 times with exponential backoff (0.5 s base, 30 s cap,
  jittered, `Retry-After` honored as delta-seconds or HTTP-date) before the
  error is surfaced to the caller. A module-level semaphore caps concurrent
  Yandex API requests (`MAX_CONCURRENT_REQUESTS`) so bursts cannot hammer the
  API, and recent search results are cached (bounded size + TTL) so repeat
  identical searches skip the call entirely.
- **Full track on free tokens**: `get_file_info` calls the signed
  `/get-file-info` endpoint (HMAC-SHA256 with `X-Yandex-Music-Client:
  YandexMusicDesktopAppWindows/5.95.0`, `sign = base64(hmac)[:-1]`) to obtain
  the full-track URL where legacy `/download-info` only offers 30-second
  previews. Retries on 403 with a fresh `ts`/`sign`; treats `quality ==
  "preview"` as non-success and retries with backoff; falls back to legacy
  download-info when the endpoint returns no usable URL.
- **Similar tracks**: `get_similar_tracks(track_id)` calls
  `/tracks/{id}/similar` → `result.similarTracks` (404 → empty list);
  `get_artist_tracks(artist_id)` calls `/artists/{id}/tracks` → `result.tracks`
  (404 → empty list). Provider `get_similar_songs(item_id, count)` resolves
  `yandex:track:ID` → similar tracks, `yandex:album:ID` → similar to first
  album track, `yandex:artist:ID` → artist's own tracks, returning `list[Track]`.

- **Artist-radio limitation**: `/albums/{id}/similar` and `/rotor/similar_artists`
  return 404, so real artist radio is unavailable through those endpoints;
  `get_similar_songs` for `yandex:artist:ID` returns only the artist's own
  tracks (own tracks; no real artist radio).

## Configuration

The provider reads config from the subshim provider config dict:

| Key | Meaning |
|---|---|
| `token` | Yandex Music OAuth token. Falls back to `SUBSHIM_YANDEX_OAUTH_TOKEN`. |
| `extra.quality` | Default audio quality when `open_stream` receives no `quality` request: a core named quality (`AAC_64`, `AAC_192`, `AAC_256`, `MP3_128`, `MP3_192`, `MP3_256`, `MP3_320`, `FLAC`, `LOSSLESS`) or the legacy `MP3_64` (default `MP3_320`). Falls back to `SUBSHIM_YANDEX_QUALITY`; unknown names fail at construction. |
| `extra.include_unavailable` | Include unavailable tracks (`true`/`false`). Falls back to `SUBSHIM_YANDEX_INCLUDE_UNAVAILABLE`. |

## Quality mapping

`open_stream(track_id, quality=...)` maps subshim's `Quality` enum to Yandex
`/get-file-info` and `/tracks/{id}/download-info` variants:

| `Quality` | Target / codec | Selection | `content_type` |
|---|---|---|---|
| `LOW` | ~96 kbps, AAC preferred over MP3 | Best lossy variant at or below 96 kbps; else closest available | `audio/aac` or `audio/mpeg` |
| `MEDIUM` | ~192 kbps, AAC preferred over MP3 | Best lossy variant at or below 192 kbps; else closest available | `audio/aac` or `audio/mpeg` |
| `HIGH` | 320 kbps, MP3 preferred over AAC | Best lossy variant at or below 320 kbps; else closest available | `audio/mpeg` or `audio/aac` |
| `LOSSLESS` | FLAC | `flac` variant (then `flac-mp4`); if absent, best available MP3 | `audio/flac` (fallback `audio/mpeg`) |
| `UNKNOWN` / `None` | configured `extra.quality` | Same rules as the configured name (default `MP3_320` -> `HIGH` target) | per selected codec |

`Quality.LOSSLESS` is a request, not a mandate (ADR-0020): when the account
has no Plus or the track has no FLAC variant, the provider falls back to the
best available MP3 instead of raising and signals the real delivery through
`StreamHandle.content_type`. Equal-bitrate ties prefer AAC for `LOW`/`MEDIUM`
and MP3 for `HIGH`.

The primary `/get-file-info` request always asks for `lossless`/`flac,mp3`
(free-token full tracks). For lossy targets it is accepted only for a lossy
codec at the target bitrate; otherwise selection falls back to preference-aware
`/tracks/{id}/download-info`. `LOSSLESS` keeps the file-info path.

Encrypted FLAC variants are decrypted with AES-CTR: the hex-encoded `key` from
download-info (reference `encraw` shape) with a zero 16-byte counter, or a
base64 `encryption.key`/`encryption.iv` pair when present. Decryption runs
chunk-by-chunk on the streamed download; an invalid key or IV raises
`ValueError`.

### Preview-only streams

A limited Yandex account (no full access/Plus) can return a single `mp3`
download-info entry with `bitrate: null` and `preview: false`, or redirect the
stream URL to a `preview` file. The provider detects this from the
download-info entry (`preview: true` or the limited-account shape) and from the
final stream URL/redirect, logs a warning, and raises `PreviewStreamError`
(a `ValueError` subclass carrying Subsonic error code `0` and an explicit
"Preview-only stream ... Yandex Music Plus subscription or full access
required" message) instead of silently serving a 30-second preview as the full
track. A mixed download-info list with at least one full entry still streams
the full entry.

Example config:

```yaml
providers:
  yandex:
    token: yandex-oauth-token
    extra:
      quality: MP3_320
      include_unavailable: false
```

## Install

Install alongside subshim:

```bash
pip install subshim-provider-yandex
```

## Run example

```python
import asyncio
import httpx

from subshim_provider_yandex.provider import YandexProvider


async def main() -> None:
    config = {
        "token": "YOUR_YANDEX_OAUTH_TOKEN",
        "extra": {"quality": "MP3_320", "include_unavailable": False},
    }
    async with httpx.AsyncClient() as client:
        provider = YandexProvider(config, api_client=client)
        try:
            tracks = await provider.search("Queen", limit=20)
            for track in tracks:
                print(track.id, track.title, track.artist, track.album)
        finally:
            await provider.close()


asyncio.run(main())
```

The provider id is `yandex` and the provider name is `Yandex Music`, so
`subshim plugins list` shows it under that id once installed.

## Verify locally

Run the package test suite (mocked Yandex API, no live calls):

```bash
git clone https://github.com/phxrus/subshim-provider-yandex.git
cd subshim-provider-yandex
uv sync --all-extras
uv run pytest -q
```

CI runs the lint/format/mypy/unit/conformance gates on both Ubuntu and Windows
(`windows-latest`); the test suite uses mocked HTTP payloads only.

Or, with plain venv + pip:

```bash
python -m venv .venv
.venv\Scripts\activate  # Windows: .venv/bin/activate on Unix
pip install -e ".[dev]"
pytest -q
```

## License

[MIT](LICENSE)
