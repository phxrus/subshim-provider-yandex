# Changelog

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.md).

## [Unreleased]

## [0.5.0] - 2026-12-22

### Added
- `SEARCH_OFFSETS` capability declared and `MusicProvider.search_page` implemented: Yandex `/search` supports `type` + `page` + `limit`, so tracks/artists/albums are paged independently via three type-specific calls (`type=track`, `type=artist`, `type=album`) each mapping its offset to `page`. Negative offsets are normalized to 0; `count<=0` yields an empty section.
- `YandexAPI.search(query, *, type_, page, limit)` — type-specific `/search` forwarding `text`, `type`, `page`, `limit`, `nocorrect` and returning `result.<type>s.items` (sliced to `limit`).

### Changed
- Minimum `subshim` dependency bumped to `>=1.0.2` (required for `ProviderFeature.SEARCH_OFFSETS` / `search_page`); `pyproject.toml` and `manifest.json` updated.

### Not implemented
- `ALBUM_LIST_BY_YEAR` / `get_album_list_by_year` skipped: Yandex Music has no ordered album-list endpoint with `byYear` year filtering (`fromYear`/`toYear`), so the capability is not declared.


## [0.4.1] - 2026-12-21

### Fixed
- `manifest.json` is now included as package data so it ships in the wheel and `check_manifest` can locate it next to the provider module (issue #56).

## [0.4.0] - 2026-12-21

### Fixed
- Quality-aware streaming: `YandexProvider.open_stream` now maps core `Quality` values to Yandex `download-info` variants (`LOW` -> ~96 kbps AAC-first, `MEDIUM` -> ~192 kbps AAC-first, `HIGH` -> 320 kbps MP3, `LOSSLESS` -> FLAC; `None`/`UNKNOWN` use `extra.quality`) instead of treating every non-lossless request as the same MP3. Lossless falls back to the best available MP3 when the account/track has no FLAC, encrypted streams are decrypted chunk-by-chunk with AES-CTR (hex key, zero IV, matching the reference provider; base64 `encryption.key`/`iv` remains supported), and invalid keys/IVs or direct-link failures raise `ValueError`.
- Favourites now match the Yandex Music API: likes are read from `/users/{uid}/likes/tracks` (`result.library.tracks` TrackShort entries), writes use POST `likes/tracks/add-multiple` and `likes/tracks/remove` with a form `track-ids` field, and liked IDs resolve to tracks through chunked `/tracks` batches (50 ids per request). Unknown/removed track IDs and 404s are skipped, 401/token errors bubble up as `YandexAPIError`, and legacy likes/account response shapes remain supported.
- Playlist endpoints and field mapping now match the Yandex Music API: account UID via `/account/status`, playlist IDs as `owner_uid:kind`, single playlist via `/users/{uid}/playlists/{kind}` with TrackShort resolution through `/tracks`, and cover/visibility/created/modified fields (`cover.uri`, `visibility`, `created`, `modified`). Legacy response shapes remain supported.

## [0.3.0] - 2026-12-20

### Added
- Lossless FLAC streaming: `Quality.LOSSLESS` selects a `flac` download-info variant (`content_type: audio/flac`) and AES-CTR decrypts the stream when `encryption.key`/`encryption.iv` are present; when no FLAC variant exists the provider falls back to the best MP3 stream instead of raising.
- `cryptography>=42.0.0` added as a dependency for AES-CTR FLAC decryption.
- Album lookup: `get_album` implemented through Yandex `/albums/{id}/with-tracks`, with tracks mapped from `volumes`; `ProviderFeature.GET_ALBUM` is declared again.
- Playlists: `get_playlists` and `get_playlist` implemented via `/users/{uid}/playlists/list` and `/playlists/{id}/with-tracks`; `ProviderFeature.PLAYLISTS` declared.
- Favourites (issue #9): `get_starred`/`star`/`unstar` implemented via `/users/{uid}/likes/tracks` (read/add/remove) with track mapping through batch `/tracks`; `ProviderFeature.STARRED` declared.
- Lyrics (issue #22): `get_lyrics` implemented via `/tracks/{id}/lyrics`; `ProviderFeature.LYRICS` declared. Plain lyrics return `Lyrics(synced=False)`, synced lyrics keep line start offsets, and plus-only tracks, 404 and empty lyrics return `None`.
- manifest.json static metadata (`id`, `name`, `version`, `requirements`, `stage: beta`) next to provider.py, validated by the testkit `check_manifest` (issue #20).
- CI runs the `subshim.testkit` conformance suite (`pytest --conformance`) against YandexProvider; the package declares a `testkit` extra (`subshim[testkit]>=0.4.0`) and transportless conformance tests skip with the documented reason (issue #17).

### Fixed
- README no longer says `GET_ALBUM` is declared while `get_album` returns `None` until 0.2.0; the capability table matches the code.

## [0.2.0] - 2026-12-29

### Fixed
- Yandex provider advertises `ProviderFeature.GET_ALBUM` while `get_album` always returns `None` because `YandexAPI` has no album endpoint; `GET_ALBUM` capability removed so declared capabilities match implemented methods.
