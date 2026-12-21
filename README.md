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
| `search` | Search Yandex Music tracks by query. |
| `get_track` | Get a single track by Yandex ID. |
| `get_album` | Get an album with its tracks by Yandex ID (`/albums/{id}/with-tracks`). |
| `get_artist` | Get an artist by Yandex ID. |
| `stream` | Open a direct audio stream for a track. |
| `cover_art` | Fetch album cover art bytes. |
| `library_tracks` | List all library artists/albums (getIndexes-style). |
| `playlists` | List user playlists and fetch a single playlist with tracks. |
| `starred` | List user's liked tracks and add/remove a single track (star/unstar). |
| `lyrics` | Get track lyrics (`get_lyrics`): plain text or synced lines with start offsets. |

Yandex-specific: lyrics for plus-only tracks (and 404/empty responses) return `None`; synced lyrics come with timed lines.

## Configuration

The provider reads config from the subshim provider config dict:

| Key | Meaning |
|---|---|
| `token` | Yandex Music OAuth token. Falls back to `SUBSHIM_YANDEX_OAUTH_TOKEN`. |
| `extra.quality` | Default audio quality when `open_stream` receives no `quality` request: a core named quality (`AAC_64`, `AAC_192`, `AAC_256`, `MP3_128`, `MP3_192`, `MP3_256`, `MP3_320`, `FLAC`, `LOSSLESS`) or the legacy `MP3_64` (default `MP3_320`). Falls back to `SUBSHIM_YANDEX_QUALITY`; unknown names fail at construction. |
| `extra.include_unavailable` | Include unavailable tracks (`true`/`false`). Falls back to `SUBSHIM_YANDEX_INCLUDE_UNAVAILABLE`. |

## Quality mapping

`open_stream(track_id, quality=...)` maps subshim's `Quality` enum to Yandex
`/tracks/{id}/download-info` variants:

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

Encrypted FLAC variants are decrypted with AES-CTR: the hex-encoded `key` from
download-info (reference `encraw` shape) with a zero 16-byte counter, or a
base64 `encryption.key`/`encryption.iv` pair when present. Decryption runs
chunk-by-chunk on the streamed download; an invalid key or IV raises
`ValueError`.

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

Or, with plain venv + pip:

```bash
python -m venv .venv
.venv\Scripts\activate  # Windows: .venv/bin/activate on Unix
pip install -e ".[dev]"
pytest -q
```

## License

[MIT](LICENSE)
