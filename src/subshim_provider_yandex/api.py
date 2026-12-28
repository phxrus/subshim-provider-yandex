"""Yandex Music API клиент."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import logging
import secrets
import time
import xml.etree.ElementTree as ET
from collections import OrderedDict
from dataclasses import dataclass
from datetime import timezone
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

BASE_URL = "https://api.music.yandex.net"
_COVER_URL_TEMPLATE = "https://avatars.yandex.net/get-music-cover/{cover_uri}/{size}"
# /get-file-info: HMAC-подпись привязана к десктопному X-Yandex-Music-Client;
# на бесплатном токене отдаёт полный трек (legacy download-info — превью 30 с).
_DESKTOP_CLIENT = "YandexMusicDesktopAppWindows/5.95.0"
_FILE_INFO_SIGN_KEY = b"kzqU4XhfCaY6B6JTHODeq5"
# Yandex /tracks and likes writes accept a bounded list of track ids. Chunk
# larger requests at the same batch size as the reference provider (50).
TRACKS_BATCH_SIZE = 50

# Transient API errors (429/5xx) are retried with exponential backoff. The
# delay doubles after each retry and is capped at 30 seconds; a Retry-After
# response header (delta-seconds or HTTP-date) overrides the computed delay.
MAX_RETRIES = 3
BACKOFF_BASE_SECONDS = 0.5
BACKOFF_CAP_SECONDS = 30.0
# Fraction of the backoff delay added as jitter so retries do not arrive in
# lockstep (thundering herd).
BACKOFF_JITTER_FRACTION = 0.2

# Global cap on concurrent API requests across all YandexAPI instances, so
# bursts cannot hammer the Yandex API.
MAX_CONCURRENT_REQUESTS = 4
_request_semaphore = asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)

# Search cache: recent search results are cached so repeat identical searches
# skip the API call entirely. Bounded by entry count and TTL.
SEARCH_CACHE_MAX_ENTRIES = 64
SEARCH_CACHE_TTL_SECONDS = 60.0

_XML_FIELDS = frozenset(
    {"host", "path", "s", "ts", "codec", "bitrate", "bitrateInKbps", "fileSize"}
)
_SENSITIVE_PARAM_PARTS = ("token", "authorization", "oauth", "password", "secret")

logger = logging.getLogger(__name__)

# Indirection so tests can replace real delays without touching asyncio.sleep.
_sleep = asyncio.sleep

# System-backed RNG for backoff jitter (not for cryptography; avoids the
# pseudo-random generator lint rule since jitter is security-neutral).
_system_random = secrets.SystemRandom()


def _jitter(delay: float) -> float:
    """Add bounded jitter to a backoff delay to avoid thundering herds."""
    jitter = delay * BACKOFF_JITTER_FRACTION
    return delay + _system_random.uniform(0.0, jitter)


class _SearchCache:
    """Size- and TTL-bounded cache for :meth:`YandexAPI.search` results."""

    def __init__(self, *, max_entries: int, ttl_seconds: float) -> None:
        self._max_entries = max_entries
        self._ttl = ttl_seconds
        self._entries: OrderedDict[tuple, tuple[float, Any]] = OrderedDict()

    def _now(self) -> float:
        return time.monotonic()

    def get(self, key: tuple) -> Any | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        expiry, value = entry
        if self._now() > expiry:
            del self._entries[key]
            return None
        self._entries.move_to_end(key)
        return value

    def set(self, key: tuple, value: Any) -> None:
        if key in self._entries:
            del self._entries[key]
        self._entries[key] = (self._now() + self._ttl, value)
        while len(self._entries) > self._max_entries:
            self._entries.popitem(last=False)

    def clear(self) -> None:
        self._entries.clear()


def _strip_cover_prefixes(cover_uri: str) -> str:
    """Remove provider / cover prefixes from a cover id."""
    text = cover_uri.strip()
    while True:
        if text.startswith("yandex:"):
            text = text[len("yandex:") :]
        elif text.startswith("cover:"):
            text = text[len("cover:") :]
        else:
            break
        text = text.strip()
    return text


def _positive_int(value: Any) -> int | None:
    """Return a positive int from a JSON number/numeric string, otherwise None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text.isdigit():
            return None
        number = int(text)
    elif isinstance(value, int | float):
        if isinstance(value, float) and not value.is_integer():
            return None
        number = int(value)
    else:
        return None
    return number if number > 0 else None


class YandexAPIError(Exception):
    """Ошибка Yandex Music API."""

    def __init__(self, message: str, code: int | None = None) -> None:
        self.message = message
        self.code = code
        super().__init__(message)


class YandexAPI:
    """Клиент Yandex Music API."""

    def __init__(self, token: str, *, client: httpx.AsyncClient | None = None) -> None:
        self.token = token
        self._owns_client = client is None
        self._headers = {
            "Authorization": f"OAuth {token}",
            "User-Agent": "Subshim/0.1.0",
            "X-Yandex-Music-Client": "YandexMusicAndroid/6.05.0",
        }
        if client is None:
            self._client = httpx.AsyncClient(
                timeout=30,
                follow_redirects=True,
                headers=self._headers,
            )
        else:
            self._client = client
        self._search_cache = _SearchCache(
            max_entries=SEARCH_CACHE_MAX_ENTRIES,
            ttl_seconds=SEARCH_CACHE_TTL_SECONDS,
        )

    async def close(self) -> None:
        """Закрыть клиент, если он был создан внутри."""
        if self._owns_client:
            await self._client.aclose()

    def _cover_url(self, cover_uri: str, *, size: str = "1000x1000") -> str:
        raw = _strip_cover_prefixes(cover_uri)
        if not raw:
            return ""
        if "%%" in raw:
            replaced = raw.replace("%%", size)
            if replaced.startswith(("http://", "https://")):
                return replaced
            if replaced.startswith("//"):
                return f"https:{replaced}"
            return f"https://{replaced}"
        if "{size}" in raw:
            replaced = raw.replace("{size}", size)
            if replaced.startswith(("http://", "https://")):
                return replaced
            return f"https://avatars.yandex.net/get-music-cover/{replaced}"
        if raw.startswith(("http://", "https://")):
            return raw
        if raw.startswith("//"):
            return f"https:{raw}"
        return _COVER_URL_TEMPLATE.format(cover_uri=raw, size=size)

    @staticmethod
    def _safe_params(params: dict[str, Any] | None) -> dict[str, Any] | None:
        """Return request params with token-like values masked."""
        if not params:
            return None
        masked: dict[str, Any] = {}
        for key, value in params.items():
            key_lower = str(key).lower()
            if any(part in key_lower for part in _SENSITIVE_PARAM_PARTS):
                masked[key] = "***"
            else:
                masked[key] = value
        return masked

    @staticmethod
    def _retry_after_seconds(raw: str) -> float | None:
        """Seconds from now until ``Retry-After``, or None when not usable.

        Accepts a delta-seconds value or an HTTP-date.
        """
        text = raw.strip()
        try:
            return max(float(text), 0.0)
        except ValueError:
            pass
        try:
            when = parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError):
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return max(when.timestamp() - time.time(), 0.0)

    @staticmethod
    def _retry_delay(response: httpx.Response, fallback: float) -> float:
        """Delay before the next retry.

        Honors ``Retry-After`` (delta-seconds or HTTP-date) when present;
        otherwise returns the jittered exponential backoff ``fallback``.
        """
        raw = response.headers.get("Retry-After")
        if raw:
            retry_after = YandexAPI._retry_after_seconds(raw)
            if retry_after is not None:
                return min(max(retry_after, 0.0), BACKOFF_CAP_SECONDS)
        return _jitter(fallback)

    async def _request(
        self,
        path: str,
        *,
        method: str = "GET",
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        url = f"{BASE_URL}{path}"
        safe_params = self._safe_params(params)
        delay = BACKOFF_BASE_SECONDS
        for attempt in range(MAX_RETRIES + 1):
            async with _request_semaphore:
                response = await self._client.request(
                    method,
                    url,
                    params=params,
                    json=json,
                    data=data,
                    headers=self._headers,
                )
            status = response.status_code
            if status == 204:
                return {}
            if (
                status == 429
                or 500 <= status < 600
                or (status == 403 and path.endswith("/download-info"))
            ):
                if attempt < MAX_RETRIES:
                    wait = self._retry_delay(response, delay)
                    logger.warning(
                        "Yandex API transient %s on %s %s params=%s; "
                        "retry %d/%d in %.2fs",
                        status,
                        method,
                        path,
                        safe_params,
                        attempt + 1,
                        MAX_RETRIES,
                        wait,
                    )
                    await _sleep(wait)
                    delay = min(delay * 2, BACKOFF_CAP_SECONDS)
                    continue
                logger.warning(
                    "Yandex API error %s on %s %s params=%s (retries exhausted)",
                    status,
                    method,
                    path,
                    safe_params,
                )
                raise YandexAPIError(
                    f"Yandex API error {status} for {method} {path} "
                    f"params={safe_params}",
                    status,
                )
            if status != 200:
                logger.warning(
                    "Yandex API error %s on %s %s params=%s",
                    status,
                    method,
                    path,
                    safe_params,
                )
                raise YandexAPIError(
                    f"Yandex API error {status} for {method} {path} "
                    f"params={safe_params}",
                    status,
                )
            try:
                payload = response.json()
            except ValueError as exc:
                raise YandexAPIError(f"Invalid JSON: {exc}", status) from exc
            if isinstance(payload, dict) and "error" in payload:
                error = payload["error"] if isinstance(payload["error"], dict) else {}
                code = error.get("code", status)
                message = error.get("message", "Yandex API error")
                logger.warning(
                    "Yandex API payload error %s on %s %s params=%s: %s",
                    code,
                    method,
                    path,
                    safe_params,
                    message,
                )
                raise YandexAPIError(
                    f"{message} (for {method} {path} params={safe_params})",
                    code,
                )
            if not isinstance(payload, dict):
                raise YandexAPIError("Invalid JSON: expected object", status)
            return payload  # type: ignore[no-any-return]
        raise YandexAPIError("Yandex API retries exhausted")

    async def search_tracks(
        self, query: str, *, page: int = 0, limit: int = 20
    ) -> list[dict[str, Any]]:
        """Поиск треков. Возвращает список сырых dict (режем limit)."""
        if not query or not query.strip():
            return []
        key = ("search_tracks", query, page, limit)
        cached = self._search_cache.get(key)
        if cached is not None:
            return cached
        data = await self._request(
            "/search",
            params={
                "text": query,
                "type": "track",
                "page": page,
                "nocorrect": "true",
            },
        )
        items = self._search_items(data, "tracks", limit)
        self._search_cache.set(key, items)
        return items

    @staticmethod
    def _search_items(data: Any, type_: str, limit: int) -> list[dict[str, Any]]:
        """Extract search items from real and legacy Yandex response shapes.

        Real API: ``result.<type>s.results`` (for example ``result.tracks.results``).
        Legacy/mock shape: ``result.<type>s.items``. Empty text returns
        ``result: "text-is-empty"`` (a string), and missing/non-dict results
        yield an empty list instead of raising.
        """
        if not isinstance(data, dict):
            return []
        result = data.get("result")
        if not isinstance(result, dict):
            return []
        normalized = type_[:-1] if type_.endswith("s") else type_
        keys = (f"{normalized}s", type_)
        items: list[Any] = []
        for key in dict.fromkeys(keys):
            section = result.get(key)
            if isinstance(section, list):
                items = section
                break
            if not isinstance(section, dict):
                continue
            for field in ("results", "items"):
                value = section.get(field)
                if isinstance(value, list):
                    items = value
                    break
            if items or section:
                break
        return [item for item in items if isinstance(item, dict)][:limit]

    async def search(
        self,
        query: str,
        *,
        type_: str = "track",
        page: int = 0,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Search for one type (track/artist/album) with pagination.

        Yandex /search accepts ``type``, ``page`` and ``limit``; real responses
        use ``result.<type>s.results`` and legacy/mock responses use
        ``result.<type>s.items``. Returns raw dicts sliced to ``limit``.
        Empty text (``result: "text-is-empty"``), unknown type or non-dict
        result -> [].
        """
        if not query or not query.strip():
            return []
        key = ("search", type_, query, page, limit)
        cached = self._search_cache.get(key)
        if cached is not None:
            return cached
        data = await self._request(
            "/search",
            params={
                "text": query,
                "type": type_,
                "page": page,
                "limit": limit,
                "nocorrect": "true",
            },
        )
        items = self._search_items(data, type_, limit)
        self._search_cache.set(key, items)
        return items

    async def get_chart_tracks(self) -> list[dict[str, Any]]:
        """Chart tracks from ``/landing3/chart`` (``result.chart.tracks``).

        Each chart entry is a TrackShort with the full track in ``track``;
        entries that are raw track objects (mock/legacy shape) are accepted
        too. Missing or malformed payloads yield an empty list; a 404 returns
        [] while other API errors propagate like the rest of the provider.
        """
        try:
            data = await self._request("/landing3/chart")
        except YandexAPIError as exc:
            if exc.code == 404:
                return []
            raise
        result = data.get("result")
        chart = result.get("chart") if isinstance(result, dict) else None
        entries = chart.get("tracks") if isinstance(chart, dict) else None
        if not isinstance(entries, list):
            return []
        tracks: list[dict[str, Any]] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            nested = entry.get("track")
            if isinstance(nested, dict):
                tracks.append(nested)
            elif isinstance(entry.get("artists"), list):
                tracks.append(entry)
        return tracks

    async def get_track(self, track_id: str) -> dict[str, Any] | None:
        """Получить трек по ID. result — список (один элемент), None если пусто/404."""
        try:
            data = await self._request(f"/tracks/{track_id}")
        except YandexAPIError as exc:
            if exc.code == 404:
                return None
            raise
        result = data.get("result")
        if isinstance(result, list) and result:
            return result[0]  # type: ignore[no-any-return]
        return None

    async def get_similar_tracks(self, track_id: str) -> list[dict[str, Any]]:
        """Похожие треки: ``/tracks/{id}/similar`` → ``result.similarTracks``.

        404 — пустой список, остальные ошибки пробрасываются.
        """
        try:
            data = await self._request(f"/tracks/{track_id}/similar")
        except YandexAPIError as exc:
            if exc.code == 404:
                return []
            raise
        result = data.get("result")
        if not isinstance(result, dict):
            return []
        similar = result.get("similarTracks")
        return similar if isinstance(similar, list) else []

    async def get_artist_tracks(
        self, artist_id: str, *, page: int = 0, page_size: int = 50
    ) -> list[dict[str, Any]]:
        """Треки артиста: ``/artists/{id}/tracks`` → ``result.tracks``.

        404 — пустой список, остальные ошибки пробрасываются.
        """
        try:
            data = await self._request(
                f"/artists/{artist_id}/tracks",
                params={"page": page, "page-size": page_size},
            )
        except YandexAPIError as exc:
            if exc.code == 404:
                return []
            raise
        result = data.get("result")
        if not isinstance(result, dict):
            return []
        tracks = result.get("tracks")
        return (
            [t for t in tracks if isinstance(t, dict)]
            if isinstance(tracks, list)
            else []
        )

    async def get_tracks(self, track_ids: list[str]) -> list[dict[str, Any]]:
        """Пакетно получить треки по списку ID через ``/tracks``.

        Дубликаты сохраняются в ответе, а список запросов режется на батчи
        по :data:`TRACKS_BATCH_SIZE`. Неизвестные/удалённые ID пропускаются:
        Yandex просто не включает их в ``result``, а если батч целиком
        отвечает 404, запросы повторяются по одному, чтобы валидные треки
        из батча всё равно разрешились.
        """
        if not track_ids:
            return []
        tracks: list[dict[str, Any]] = []
        for start in range(0, len(track_ids), TRACKS_BATCH_SIZE):
            batch = track_ids[start : start + TRACKS_BATCH_SIZE]
            tracks.extend(await self._get_tracks_batch(batch))
        return tracks

    async def _get_tracks_batch(self, track_ids: list[str]) -> list[dict[str, Any]]:
        """Один батч ``/tracks`` с fallback по одному ID при 404."""
        try:
            data = await self._request(
                "/tracks", params={"track-ids": ",".join(track_ids)}
            )
        except YandexAPIError as exc:
            if exc.code != 404:
                raise
            if len(track_ids) == 1:
                return []
            tracks: list[dict[str, Any]] = []
            for track_id in track_ids:
                try:
                    item = await self._request(
                        "/tracks", params={"track-ids": track_id}
                    )
                except YandexAPIError as item_exc:
                    if item_exc.code == 404:
                        continue
                    raise
                tracks.extend(self._track_items(item))
            return tracks
        return self._track_items(data)

    @staticmethod
    def _track_items(data: dict[str, Any]) -> list[dict[str, Any]]:
        """Список треков из ``result`` ответа ``/tracks``."""
        result = data.get("result")
        if isinstance(result, list):
            return [t for t in result if isinstance(t, dict)]
        return []

    async def get_album(self, album_id: str) -> dict[str, Any] | None:
        """Получить альбом с треками по ID. result — объект, None если пусто/404.

        Используется ``/albums/{id}/with-tracks``: обычный ``/albums/{id}`` не
        отдаёт треки, а ``Album.tracks`` нужны для getAlbum/getMusicDirectory.
        """
        try:
            data = await self._request(f"/albums/{album_id}/with-tracks")
        except YandexAPIError as exc:
            if exc.code == 404:
                return None
            raise
        result = data.get("result")
        if isinstance(result, dict) and result:
            return result  # type: ignore[no-any-return]
        return None

    async def get_artist(self, artist_id: str) -> dict[str, Any] | None:
        """Get an artist by ID from ``/artists/{id}`` (``result.artist``).

        404 or a missing/empty ``result.artist`` -> None. There is no
        ``/albums`` fallback: that endpoint 404s for artists.
        """
        try:
            data = await self._request(f"/artists/{artist_id}")
        except YandexAPIError as exc:
            if exc.code == 404:
                return None
            raise
        result = data.get("result")
        if isinstance(result, dict):
            artist = result.get("artist")
            if isinstance(artist, dict) and artist:
                return artist  # type: ignore[no-any-return]
        return None

    async def get_artist_direct_albums(
        self, artist_id: str, *, page: int = 0, page_size: int = 100
    ) -> list[dict[str, Any]]:
        """Get an artist's direct albums via ``/artists/{id}/direct-albums``.

        Yandex returns ``result.albums``. 404/empty -> [].
        """
        try:
            data = await self._request(
                f"/artists/{artist_id}/direct-albums",
                params={"page": str(page), "page-size": str(page_size)},
            )
        except YandexAPIError as exc:
            if exc.code == 404:
                return []
            raise
        result = data.get("result")
        if isinstance(result, dict):
            albums = result.get("albums")
            if isinstance(albums, list):
                return [album for album in albums if isinstance(album, dict)]
        return []

    @staticmethod
    def _download_info_entries(data: dict[str, Any]) -> list[dict[str, Any]]:
        """Normalize /download-info ``result`` into a list of entry dicts."""
        result = data.get("result")
        if isinstance(result, list):
            return [dict(entry) for entry in result if isinstance(entry, dict)]
        if isinstance(result, dict):
            items = result.get("items")
            if isinstance(items, list):
                return [dict(entry) for entry in items if isinstance(entry, dict)]
            entry_keys = (
                "codec",
                "directLink",
                "downloadInfoUrl",
                "download_info_url",
                "preview",
            )
            if any(key in result for key in entry_keys):
                return [dict(result)]
        return []

    @staticmethod
    def _download_info_url(info: dict[str, Any]) -> str | None:
        """Return the ``downloadInfoUrl`` from a download-info entry."""
        for key in ("downloadInfoUrl", "download_info_url"):
            value = info.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None

    @staticmethod
    def _entry_bitrate_kbps(info: dict[str, Any]) -> int | None:
        """Bitrate from a download-info entry, or None when absent."""
        for key in ("bitrateInKbps", "bitrate", "bitRate"):
            raw = info.get(key)
            if isinstance(raw, bool) or not isinstance(raw, int | float):
                continue
            return max(0, int(raw))
        return None

    @classmethod
    def _is_preview_only_entry(
        cls, entries: list[dict[str, Any]], info: dict[str, Any]
    ) -> bool:
        """Detect a limited-account preview-only download-info entry.

        Limited accounts return a single ``mp3`` entry with ``bitrate: null``
        (and sometimes ``preview: false``) plus ``downloadInfoUrl``. Explicit
        ``preview: true`` entries are always previews.
        """
        if info.get("preview") is True:
            return True
        if len(entries) != 1:
            return False
        direct_link = info.get("directLink")
        if isinstance(direct_link, str) and direct_link:
            return False
        if cls._download_info_url(info) is None:
            return False
        bitrate = cls._entry_bitrate_kbps(info)
        return bitrate is None or bitrate <= 0

    @staticmethod
    def _parse_download_info_xml(xml_data: str | bytes) -> dict[str, str]:
        """Parse the XML returned by ``downloadInfoUrl`` into fields."""
        if not xml_data:
            raise YandexAPIError("Invalid download-info XML: empty body")
        try:
            root = ET.fromstring(xml_data)  # noqa: S314 - trusted Yandex endpoint
        except ET.ParseError as exc:
            raise YandexAPIError(f"Invalid download-info XML: {exc}") from exc
        fields: dict[str, str] = {}
        for element in root.iter():
            tag = str(element.tag).rsplit("}", 1)[-1]
            if tag not in _XML_FIELDS or element.text is None:
                continue
            value = element.text.strip()
            if value and tag not in fields:
                fields[tag] = value
        return fields

    @staticmethod
    def _build_direct_link(track_id: str, fields: dict[str, str]) -> str:
        """Build the direct stream URL from parsed download-info XML fields."""
        host = fields.get("host", "")
        path = fields.get("path", "")
        signature = fields.get("s", "")
        timestamp = fields.get("ts", "")
        missing = [
            name
            for name, value in (
                ("host", host),
                ("path", path),
                ("s", signature),
                ("ts", timestamp),
            )
            if not value
        ]
        if missing:
            raise YandexAPIError(
                "Invalid download-info XML: missing " + ", ".join(missing)
            )
        if not path.startswith("/"):
            path = f"/{path}"
        return (
            f"https://{host}/get-mp3/{signature}/{timestamp}{path}?trackId={track_id}"
        )

    async def _fetch_download_info_xml(self, url: str) -> dict[str, str]:
        """Fetch and parse the XML behind a ``downloadInfoUrl``."""
        response = await self._client.get(url)
        if response.status_code != 200:
            raise YandexAPIError(
                f"Download-info XML error {response.status_code}",
                response.status_code,
            )
        return self._parse_download_info_xml(response.content)

    async def get_download_info(self, track_id: str) -> list[dict[str, Any]]:
        """Get download variants for a track.

        The real API response is a list of entries (a single dict is also
        accepted) with ``downloadInfoUrl`` instead of ``directLink``. The XML
        at that URL is fetched and parsed into
        ``https://{host}/get-mp3/{s}/{ts}{path}?trackId={id}``. Entries that
        already contain ``directLink`` (legacy/mock shapes) are kept as-is.
        Preview-only entries are flagged with ``preview: True``. 404/empty -> [].
        """
        try:
            data = await self._request(f"/tracks/{track_id}/download-info")
        except YandexAPIError as exc:
            if exc.code == 404:
                return []
            raise
        entries = self._download_info_entries(data)
        resolved: list[dict[str, Any]] = []
        for original in entries:
            entry = dict(original)
            if self._is_preview_only_entry(entries, entry):
                entry["preview"] = True
                resolved.append(entry)
                continue
            direct_link = entry.get("directLink")
            if not isinstance(direct_link, str) or not direct_link:
                info_url = self._download_info_url(entry)
                if info_url is not None:
                    fields = await self._fetch_download_info_xml(info_url)
                    entry["directLink"] = self._build_direct_link(str(track_id), fields)
                    if not entry.get("codec") and fields.get("codec"):
                        entry["codec"] = fields["codec"]
                    if not self._entry_bitrate_kbps(entry):
                        raw_bitrate = fields.get("bitrateInKbps") or fields.get(
                            "bitrate"
                        )
                        bitrate = _positive_int(raw_bitrate)
                        if bitrate is not None:
                            entry["bitrateInKbps"] = bitrate
                    file_size = _positive_int(fields.get("fileSize"))
                    if not _positive_int(entry.get("fileSize")) and file_size:
                        entry["fileSize"] = file_size
            resolved.append(entry)
        return resolved

    async def get_file_info(
        self,
        track_id: str,
        quality: str,
        codecs: list[str],
        *,
        transport: str = "raw",
        attempts: int = 5,
    ) -> dict[str, Any] | None:
        """Полный трек через подписанный ``/get-file-info`` (без Plus).

        ``ts + trackId + quality + ''.join(codecs) + transport`` подписывается
        ``_FILE_INFO_SIGN_KEY`` для HMAC-SHA256, ``sign = base64(hmac)[:-1]``.
        Заголовки: ``X-Yandex-Music-Client`` (десктоп) + ``Authorization``.

        Плавающий 403 у Яндекса — повтор с новым ``ts`` и новой подписью.
        ``quality == 'preview'`` — не успех: бэкофф и повтор (треки по
        бесплатному токену иначе приходят как 30-секундное превью).
        ``None`` — эндпоинт не отдал ``url``: вызывающий откатывается на
        легаси ``/tracks/{id}/download-info``.
        """
        last_error: YandexAPIError | None = None
        for attempt in range(max(1, attempts)):
            ts = int(time.time())
            message = f"{ts}{track_id}{quality}{''.join(codecs)}{transport}"
            digest = hmac.new(
                _FILE_INFO_SIGN_KEY, message.encode("utf-8"), hashlib.sha256
            ).digest()
            sign = base64.b64encode(digest).decode("ascii")[:-1]
            try:
                response = await self._client.get(
                    BASE_URL + "/get-file-info",
                    params={
                        "ts": ts,
                        "trackId": track_id,
                        "quality": quality,
                        "codecs": ",".join(codecs),
                        "transports": transport,
                        "sign": sign,
                    },
                    headers={
                        "X-Yandex-Music-Client": _DESKTOP_CLIENT,
                        "Authorization": f"OAuth {self.token}",
                    },
                )
            except httpx.RequestError:
                continue
            if response.status_code == 403:
                continue
            if response.status_code != 200:
                return None
            try:
                data = response.json()
            except ValueError:
                return None
            if not isinstance(data, dict):
                return None
            result = data.get("result", data)
            if not isinstance(result, dict):
                return None
            nested = result.get("downloadInfo")
            if isinstance(nested, dict):
                result = nested
            is_preview = result.get("quality") == "preview"
            url = result.get("url")
            if isinstance(url, str) and url and not is_preview:
                last_error = None
                return {
                    "url": url,
                    "quality": result.get("quality"),
                    "codec": result.get("codec"),
                    "bitrate": result.get("bitrate"),
                    "transport": result.get("transport"),
                }
            if not is_preview:
                return None
            last_error = YandexAPIError("get-file-info returned preview")
            await _sleep(0.4 * (attempt + 1))
            continue
        return None

    async def get_account_uid(self) -> str | None:
        """UID владельца аккаунта (нужен для likes и плейлистов).

        Yandex отдаёт ``result.account.uid`` на ``/account/status`` (в старых
        ответах/моках встречается ``result.uid``). Если ``/account/status``
        отвечает 404, пробуем legacy ``/account``. None если uid не найден.
        """
        for path in ("/account/status", "/account"):
            try:
                data = await self._request(path)
            except YandexAPIError as exc:
                if exc.code == 404:
                    continue
                raise
            result = data.get("result")
            if isinstance(result, dict):
                uid = result.get("uid")
                if uid is not None:
                    return str(uid)
                account = result.get("account")
                if isinstance(account, dict) and account.get("uid") is not None:
                    return str(account["uid"])
            return None
        return None

    async def get_liked_tracks(self, uid: str) -> list[str]:
        """Список ссылок на понравившиеся треки пользователя.

        ``GET /users/{uid}/likes/tracks`` отдаёт
        ``result.library.tracks`` — список TrackShort (``id``/``albumId``/
        ``timestamp``). Возвращаем ссылки ``"<id>:<albumId>"`` (или просто
        ``"<id>"`` без альбома) для батч-резолва через ``/tracks``.
        Legacy/mock-формы (``result`` списком ID/TrackShort или
        ``result.tracks``) тоже поддерживаются. Пусто/404 -> [].
        """
        try:
            data = await self._request(f"/users/{uid}/likes/tracks")
        except YandexAPIError as exc:
            if exc.code == 404:
                return []
            raise
        result = data.get("result")
        entries: list[Any] = []
        if isinstance(result, list):
            entries = result
        if isinstance(result, dict):
            library = result.get("library")
            source = library if isinstance(library, dict) else result
            tracks = source.get("tracks")
            if isinstance(tracks, list):
                entries = tracks
        track_refs: list[str] = []
        for entry in entries:
            track_ref = self._liked_track_ref(entry)
            if track_ref is not None:
                track_refs.append(track_ref)
        return track_refs

    @staticmethod
    def _liked_track_ref(entry: Any) -> str | None:
        """Ссылка ``id``/``id:albumId`` из элемента likes (TrackShort/dict/ID)."""
        if isinstance(entry, bool):
            return None
        if isinstance(entry, int | str):
            value = str(entry)
            return value or None
        if not isinstance(entry, dict):
            return None
        nested = entry.get("track")
        source = entry
        if source.get("id") is None and isinstance(nested, dict):
            source = nested
        raw_id = source.get("id")
        if raw_id is None:
            return None
        track_id = str(raw_id)
        if not track_id:
            return None
        album_id = source.get("albumId")
        if album_id is None:
            album_id = source.get("album_id")
        if album_id is None and isinstance(nested, dict):
            albums = nested.get("albums")
            if isinstance(albums, list) and albums:
                first_album = albums[0]
                if isinstance(first_album, dict):
                    album_id = first_album.get("id")
        if album_id is not None and str(album_id):
            return f"{track_id}:{album_id}"
        return track_id

    async def _like_action(self, uid: str, track_ids: list[str], action: str) -> None:
        """POST likes-действие батчами; неизвестный трек (404) не роняет."""
        if not track_ids:
            return
        path = f"/users/{uid}/likes/tracks/{action}"
        for start in range(0, len(track_ids), TRACKS_BATCH_SIZE):
            batch = track_ids[start : start + TRACKS_BATCH_SIZE]
            try:
                await self._request(
                    path,
                    method="POST",
                    data={"track-ids": ",".join(batch)},
                )
            except YandexAPIError as exc:
                if exc.code == 404:
                    continue
                raise

    async def star_tracks(self, uid: str, track_ids: list[str]) -> None:
        """Добавить треки в понравившиеся через ``likes/tracks/add-multiple``.

        Yandex принимает POST с form-полем ``track-ids`` (ID через запятую).
        """
        await self._like_action(uid, track_ids, "add-multiple")

    async def unstar_tracks(self, uid: str, track_ids: list[str]) -> None:
        """Удалить треки из понравившихся через ``likes/tracks/remove``.

        Yandex принимает POST с form-полем ``track-ids`` (ID через запятую).
        """
        await self._like_action(uid, track_ids, "remove")

    async def get_playlists(self, uid: str) -> list[dict[str, Any]]:
        """Список плейлистов пользователя.

        API отдаёт ``result`` списком плейлистов; для совместимости
        поддерживаем и ``result.playlists``. [] если список пуст/отсутствует.
        """
        data = await self._request(f"/users/{uid}/playlists/list")
        result = data.get("result")
        if isinstance(result, list):
            return [p for p in result if isinstance(p, dict)]
        if isinstance(result, dict):
            playlists = result.get("playlists")
            if isinstance(playlists, list):
                return [p for p in playlists if isinstance(p, dict)]
        return []

    async def _request_playlist(self, path: str) -> dict[str, Any] | None:
        """GET одного плейлиста; 404/пустой result -> None."""
        try:
            data = await self._request(path)
        except YandexAPIError as exc:
            if exc.code == 404:
                return None
            raise
        result = data.get("result")
        if isinstance(result, dict) and result:
            return result  # type: ignore[no-any-return]
        return None

    async def get_playlist(self, playlist_id: str) -> dict[str, Any] | None:
        """Один плейлист с треками.

        Основной endpoint — ``/users/{owner_uid}/playlists/{kind}``.
        ``playlist_id`` может быть ``"{owner_uid}:{kind}"`` (Yandex Playlist.id
        — owner uid + kind), либо просто ``kind``; во втором случае owner uid
        берётся из аккаунта. Если real endpoint отвечает 404 для kind-only ID,
        пробуем legacy ``/playlists/{id}/with-tracks``. 404/пусто -> None.
        """
        if ":" in playlist_id:
            owner, kind = playlist_id.split(":", 1)
            if owner and kind:
                return await self._request_playlist(f"/users/{owner}/playlists/{kind}")
        else:
            uid = await self.get_account_uid()
            if uid is not None:
                playlist = await self._request_playlist(
                    f"/users/{uid}/playlists/{playlist_id}"
                )
                if playlist is not None:
                    return playlist
        return await self._request_playlist(f"/playlists/{playlist_id}/with-tracks")

    async def get_cover(self, cover_uri: str, *, size: str = "1000x1000") -> bytes:
        """Получить обложку альбома байтами."""
        url = self._cover_url(cover_uri, size=size)
        if not url:
            raise YandexAPIError("Cover error 404", 404)
        response = await self._client.get(url)
        if response.status_code != 200:
            raise YandexAPIError(
                f"Cover error {response.status_code}", response.status_code
            )
        return response.content

    async def get_lyrics(self, track_id: str) -> LyricsResult | None:
        """Получить текст песни по ID трека.

        ``GET /tracks/{id}/lyrics`` — result содержит ``text`` и ``lines`` со
        ``startTimeMs``. Пустой текст / плюс-only / 403 / 404 -> None.
        """
        try:
            data = await self._request(f"/tracks/{track_id}/lyrics")
        except YandexAPIError as exc:
            if exc.code in (403, 404):
                return None
            raise
        result = data.get("result")
        if not isinstance(result, dict):
            return None
        return self._parse_lyrics(result)

    @staticmethod
    def _parse_lyrics(result: dict[str, Any]) -> LyricsResult | None:
        """Спарсить ``result`` ответа /tracks/{id}/lyrics в LyricsResult."""
        lines_raw = result.get("lines")
        text = result.get("text")
        lines: list[LyricsLine] = []

        if isinstance(lines_raw, list):
            for item in lines_raw:
                if not isinstance(item, dict):
                    continue
                line_text = item.get("text")
                if not isinstance(line_text, str) or not line_text:
                    continue
                start_ms = item.get("startTimeMs")
                if not isinstance(start_ms, int):
                    start_ms = None
                lines.append(LyricsLine(text=line_text, start_ms=start_ms))

        if not lines:
            if isinstance(text, str) and text:
                lines.append(LyricsLine(text=text))
            else:
                return None

        plain = not any(line.start_ms is not None for line in lines)
        return LyricsResult(lines=lines, plain=plain)


@dataclass(frozen=True)
class LyricsLine:
    """Одна строка текста песни.

    start_ms — время начала строки в миллисекундах (только для синхронизированных
    текстов, иначе None). text — содержимое строки.
    """

    text: str
    start_ms: int | None = None


@dataclass(frozen=True)
class LyricsResult:
    """Результат получения текста песни из Yandex API.

    lines — строки текста (пусто, если текста нет). plain — True для простого
    текста без временных меток, False если есть хотя бы одна строка со start_ms.
    """

    lines: list[LyricsLine]
    plain: bool

    @property
    def is_empty(self) -> bool:
        """True, если нет ни одной строки текста."""
        return not self.lines
