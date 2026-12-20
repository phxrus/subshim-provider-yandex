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
| `extra.quality` | Audio quality: `MP3_320`, `MP3_192`, `MP3_128`, `MP3_64`, or `LOSSLESS` (default `MP3_320`). Falls back to `SUBSHIM_YANDEX_QUALITY`. Lossless is requested via `StreamHandle.content_type == "audio/flac"`; when no FLAC variant exists, the provider falls back to the best MP3 stream instead of raising. |
| `extra.include_unavailable` | Include unavailable tracks (`true`/`false`). Falls back to `SUBSHIM_YANDEX_INCLUDE_UNAVAILABLE`. |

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
