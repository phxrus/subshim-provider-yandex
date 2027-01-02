# Changelog

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.md).

## [Unreleased]

## [0.6.8] - 2027-01-02

### Fixed
- Yandex quality selection now honors `SUBSHIM_YANDEX_QUALITY` and the
  requested `open_stream` quality on the primary `/get-file-info` path: lossy
  targets require an exact target codec and bitrate match and otherwise fall
  back to preference-aware `/tracks/{id}/download-info`; `LOSSLESS` accepts the
  file-info variant per ADR-0020 (item 417, #64). Covered by mocked-HTTP tests
  only; live lossy behavior is unverified.

## [0.6.7] - 2027-01-01

### Changed
- Documented and pinned the remaining upstream metadata limits for catalog
  track `50940521` and podcast episode `66853678` (item 399, #62). The mapper
  continues to populate every field present upstream (`50940521`: artists and
  numeric `artist_id`; `66853678`: album title/ID, track/disc number, track
  count, year, and album-title artist fallback) and leaves fields `None` when
  Yandex exposes no linked entity (`50940521`: album/albumId/track number;
  `66853678`: artistId). Tests now use the live payload shapes for these IDs
  while retaining generic `metaData`/`ugcArtistName` fallback coverage.

## [0.6.6] - 2026-12-31

### Added
- Yandex track metadata now maps the upstream track `isrc` string into
  `Track.isrc` (trimmed; absent, empty, or whitespace-only values become
  `None`) across search, track, album, playlist, and library responses
  (item 377, #59).

### Fixed
- Tracks with empty `albums` (item 389, #60), such as user-uploaded tracks, now
  fall back to the track `metaData` object for album title, track number,
  disc number, year, and genre, and to `ugcArtistName` for the artist name;
  `album_id` stays `None` when the payload contains no album entity/ID.
- Audiocourse/podcast tracks with empty Yandex `artists` no longer expose
  `artist: ""` / `album_artist: null`: the mapper falls back to album artists,
  then album title, then label name, then `Unknown Artist`; `artist_id` uses an
  actual numeric Yandex artist ID when present and stays null otherwise (#58).

## [0.6.5] - 2026-12-29

### Added
- Virtual Yandex Music folders via `get_folder` (`getMusicDirectory`): a tree
  with waves (My Wave and user stations), catalog (new releases, popular
  playlists, chart), collection, pinned (liked tracks), and listening history;
  playlist folders resolve to their tracks (#56).
- Personal playlists from the `/landing3` `personal-playlists` block are merged
  into `get_playlists()` and deduplicated against account playlists; a landing
  request failure degrades to account playlists with a warning (#56).

## [0.6.4] - 2026-12-29

### Fixed
- `get_all_artists()` now falls back to `/landing3/chart` when empty-text
  `/search` returns `text-is-empty` (or fails), so `getArtists`/`getAlbumArtists`
  return Yandex artists instead of an empty index (#54).

## [0.6.3] - 2026-12-27

### Fixed
- D-2: track metadata no longer reports the nominal track `fileSize` or a
  duration-based size estimate as the stream size (those could exceed the actual
  stream and made Range end-seeks return 416). `Track.file_size` is now filled
  only from actual size sources: cached `Content-Length` / `Content-Range`
  totals (including 416 `*/total`) from `open_stream`, or nested
  `downloadInfo.fileSize`; when the actual size is unknown it stays `None`.

## [0.6.2] - 2026-12-25

### Added
- `open_stream(..., range_header=...)`: optional Range passthrough for direct links with 206 `Content-Range`/`Content-Length` relay, 416 total reporting, 200 local-slice fallback, and AES-CTR counter seek so encrypted ranges decrypt to the correct bytes.

### Fixed
- Track metadata now reports `bitrate` in bits per second (raw kbps values and codec defaults are converted), canonicalizes codec names (`mpeg` -> `mp3`), prefers nested `downloadInfo` and the stream variant actually selected by `open_stream` (bounded per-track cache) over nominal fallbacks, and computes `file_size` estimates as `duration_ms * bitrate // 8000`.
- `get_file_info` now unwraps the Yandex `{'downloadInfo': {...}}` response wrapper before reading `url`/`codec`/`bitrate`/`transport`, so full-track streams are no longer lost (`url == None`).
- `_file_info_request` always requests `('lossless', ['flac', 'mp3'])`: on a free token (`hasPlus: false`) Yandex serves the full stream only for `lossless` (server upgrades to mp3 320); `MP3_320`/`MP3_192` yielded a 30-second preview. Paid tokens use the same full-quality request.
- `_request` retries a flaky `403` on `/tracks/{id}/download-info` like `429`/`5xx` (bounded retries + backoff unchanged).

## [0.6.1] - 2026-12-23

### Fixed
- Declared `ProviderFeature.SIMILAR_SONGS` in `YandexProvider.capabilities` so `getSimilarSongs`/`getSimilarSongs2` are served natively by core >= 1.3.0 (previously not native even though `get_similar_songs` was implemented). No floor change: `subshim>=1.3.0` stays.
- README capability row corrected: `similar_songs` (was listed as `get_similar_songs`).

## [0.6.0] - 2026-12-23

### Added
- `get_file_info` — signed `/get-file-info` endpoint (HMAC-SHA256 key `kzqU4XhfCaY6B6JTHODeq5`, `sign = base64(hmac)[:-1]`, `X-Yandex-Music-Client: YandexMusicDesktopAppWindows/5.95.0`) returns the full track URL on free tokens where legacy `/download-info` only gives 30-second previews. Retries on 403 with a fresh `ts`/`sign`; treats `quality == "preview"` as non-success and backs off before retrying; returns `None` when the endpoint has no `url` so the caller falls back to legacy download-info.
- `get_similar_tracks(track_id)` — `/tracks/{id}/similar` → `result.similarTracks`; 404 returns an empty list.
- `get_artist_tracks(artist_id, page, page_size)` — `/artists/{id}/tracks` → `result.tracks`; 404 returns an empty list.
- `get_similar_songs(item_id, count)` — provider-level similar-tracks lookup for `yandex:track:ID` (similar tracks), `yandex:album:ID` (similar to first album track), and `yandex:artist:ID` (artist's own tracks); returns `list[Track]`.
- **Artist-radio limitation**: `/albums/{id}/similar` and `/rotor/similar_artists` return 404, so real artist radio is unavailable through those endpoints; `get_similar_songs` for `yandex:artist:ID` returns only the artist's own tracks (own tracks; no real artist radio).
- `Track.artist_id` / `Track.album_id` — populated from raw track data (no provider prefix) so Subsonic responses include artist/album IDs.
- Rate-limit hardening: HTTP 429 responses honor `Retry-After` (delta-seconds
  or HTTP-date) and otherwise back off exponentially with jitter; retries are
  bounded (~3 attempts) before the error is surfaced to the caller.
- A module-level `asyncio.Semaphore` caps concurrent Yandex API requests
  (`MAX_CONCURRENT_REQUESTS`) so bursts cannot hammer the API.
- A bounded, TTL search cache (`SEARCH_CACHE_MAX_ENTRIES` /
  `SEARCH_CACHE_TTL_SECONDS`) so repeat identical searches avoid extra calls.
- **Track metadata from `albums[0]`**: `track_number`, `disc_number`,
  `total_tracks`, `album_artist`, `explicit` and `extra` (`r128`, `r128_peak`,
  `lyrics_available`, `album_type`, `release_date`, `label`) mapped on `Track`
  from the `albums[0]` object (#44).

### Changed
- `open_stream` now probes signed `/get-file-info` first (full track, no Plus) and falls back to legacy `/tracks/{id}/download-info` when the endpoint has no usable `url`.
- Exponential backoff for transient API errors (429/5xx) now includes jitter.

### Fixed
- `content_type` for `flac-mp4` codec maps to `audio/mp4`.
- Auth headers on every API call: `Authorization`/`X-Yandex-Music-Client` built once and sent on every `_request` (not only when YandexAPI owns its client); empty/whitespace search queries return `[]` without calling `/search` (#43).

## [0.5.1] - 2026-12-23

### Added
- Windows CI job (`windows-latest`) running lint, format check, mypy, the unit test suite and the testkit conformance suite alongside the existing Ubuntu job.

### Fixed
- Real Yandex Music API compatibility (item 73):
  - `/search` now accepts both the real `result.<type>s.results` shape and the legacy `result.<type>s.items` shape; empty text (`result: "text-is-empty"`, a string) and other non-dict results return an empty list instead of crashing.
  - Streams resolve `/tracks/{id}/download-info` entries that have no `directLink` by fetching `downloadInfoUrl` XML and building `https://{host}/get-mp3/{s}/{ts}{path}?trackId={id}`; existing `directLink` and AES-CTR encrypted FLAC handling is unchanged. Both list and single-dict `result` shapes are accepted.
  - Preview-only streams (limited accounts: a single `mp3` entry with `bitrate: null` / `preview: false`, explicit `preview: true`, or a redirect to a `preview` URL) are detected, logged as a warning and rejected with an explicit `PreviewStreamError` (Subsonic code 0 with a clear message) instead of silently serving a 30-second preview as the full track.
  - Covers: `coverUri` values such as `avatars.yandex.net/.../%%` expand `%%` to the requested size and get an `https://` scheme/host; legacy `{size}` templates and bare URIs keep working. Artist covers from `/search` are read from the `cover.uri` object instead of `str(dict)`.
  - `get_cover` strips `yandex:` and `cover:` prefixes (including `yandex:cover:<uri>`) and returns `None` for missing covers (404/400/empty id) per the core `bytes | None` contract.
  - `_to_track` fills `codec`, `bitrate` and `file_size` (from API fields when present, otherwise sensible defaults and duration-based size estimation) so Subsonic responses include `contentType`, `suffix` and `bitRate` and clients such as Feishin do not hit `contentType.startsWith` TypeErrors.
  - Artist `albumCount`/`trackCount` now come from `counts.directAlbums + counts.alsoAlbums` and `counts.tracks` instead of hardcoded zero.
  - `get_artist` uses `/artists/{id}` (`result.artist`) and `/artists/{id}/direct-albums?page=&page-size=` (`result.albums`); numeric 404 returns `None` and there is no `/albums` fallback that 404s. Legacy non-numeric name lookup remains.
  - API errors include sanitized request params (token-like values masked) in logs and exception messages for 400/429 and other failures; 429 and 5xx responses are retried with exponential backoff (0.5 s base, 30 s cap, `Retry-After` honored, 3 retries).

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
