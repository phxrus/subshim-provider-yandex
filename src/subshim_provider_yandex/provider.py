"""Провайдер Yandex Music: поиск, трек, стрим, обложка."""

from __future__ import annotations

import base64
import binascii
import os
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, ClassVar

import httpx
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from subshim.core.models import (
    Album,
    Artist,
    Lyrics,
    LyricsLine,
    Playlist,
    Quality,
    StreamHandle,
    Track,
)
from subshim.core.provider import MusicProvider, ProviderFeature
from subshim.core.quality import quality_rank
from .api import YandexAPI

__all__ = ["YandexProvider"]

DEFAULT_QUALITY = "MP3_320"

# Лимит артистов для getIndexes (одна страница search_tracks).
_ALL_ARTISTS_LIMIT = 10_000
# Глубина поиска для резолва одного артиста по имени.
_ARTIST_LOOKUP_LIMIT = 50

# Preferred codec order for equal-bitrate ties. The bitrate target wins; the
# codec order only breaks a tie (AAC over MP3 for LOW/MEDIUM, MP3 for HIGH).
_AAC_FIRST_CODECS: tuple[str, ...] = (
    "aac-mp4",
    "aac",
    "he-aac-mp4",
    "he-aac",
    "mp3",
    "mpeg",
)
_MP3_FIRST_CODECS: tuple[str, ...] = (
    "mp3",
    "mpeg",
    "aac-mp4",
    "aac",
    "he-aac-mp4",
    "he-aac",
)
_LOSSLESS_CODECS: tuple[str, ...] = ("flac", "flac-mp4")
_HEX_RE = re.compile(r"^[0-9a-fA-F]+$")


@dataclass(frozen=True)
class _QualityPreference:
    """Resolved quality request for one stream (lossy target or lossless)."""

    lossless: bool
    target_bitrate_kbps: int | None
    codec_priority: tuple[str, ...]


_QUALITY_PREFERENCES: dict[Quality, _QualityPreference] = {
    Quality.LOW: _QualityPreference(False, 96, _AAC_FIRST_CODECS),
    Quality.MEDIUM: _QualityPreference(False, 192, _AAC_FIRST_CODECS),
    Quality.HIGH: _QualityPreference(False, 320, _MP3_FIRST_CODECS),
    Quality.LOSSLESS: _QualityPreference(True, None, _LOSSLESS_CODECS),
}


def _normalize_codec(codec: Any) -> str:
    """Lower-case Yandex codec name, or empty string when missing."""
    return codec.strip().lower() if isinstance(codec, str) else ""


def _is_lossless_codec(codec: str) -> bool:
    """True for FLAC variants (``flac``/``flac-mp4``)."""
    return codec in _LOSSLESS_CODECS or codec.startswith("flac")


def _bitrate_kbps(info: dict[str, Any]) -> int:
    """Bitrate from a download-info entry (0 when missing/invalid)."""
    raw = info.get("bitrateInKbps", 0)
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        return 0
    return max(0, int(raw))


def _content_type_for_codec(codec: str) -> str:
    """Media type for ``StreamHandle.content_type`` from a Yandex codec."""
    if _is_lossless_codec(codec):
        return "audio/flac"
    if codec in ("mp3", "mpeg"):
        return "audio/mpeg"
    if codec in ("aac", "aac-mp4", "he-aac", "he-aac-mp4"):
        return "audio/aac"
    if codec == "alac":
        return "audio/alac"
    if codec == "wav":
        return "audio/wav"
    return "audio/mpeg"


def _preference_from_quality_name(name: str) -> _QualityPreference:
    """Resolve config-style quality name (``MP3_320``, ``AAC_192``, ...)."""
    normalized = (name or "").strip().upper()
    if normalized in ("LOSSLESS", "FLAC"):
        return _QUALITY_PREFERENCES[Quality.LOSSLESS]
    if normalized == "MP3_64":
        return _QualityPreference(False, 64, _MP3_FIRST_CODECS)
    rank = quality_rank(normalized)
    if rank is None:
        raise ValueError(f"Unknown Yandex quality: {name!r}")
    lossless, bits = rank
    if lossless:
        return _QUALITY_PREFERENCES[Quality.LOSSLESS]
    target = max(1, bits // 1000)
    if normalized.startswith("AAC"):
        priority = _AAC_FIRST_CODECS
    elif normalized.startswith("MP3"):
        priority = _MP3_FIRST_CODECS
    else:
        priority = _AAC_FIRST_CODECS if target <= 192 else _MP3_FIRST_CODECS
    return _QualityPreference(False, target, priority)


def _preference_for_quality(
    quality: Quality | None, configured: str
) -> _QualityPreference:
    """Map a request ``Quality`` (or configured default) to a preference."""
    if quality is not None:
        preference = _QUALITY_PREFERENCES.get(quality)
        if preference is not None:
            return preference
    return _preference_from_quality_name(configured)


def _codec_rank(codec: str, priority: tuple[str, ...]) -> int:
    """Position of a codec in the preference order; unknown codecs rank last."""
    try:
        return priority.index(codec)
    except ValueError:
        return len(priority)


def _pick_by_priority(
    candidates: list[dict[str, Any]], priority: tuple[str, ...]
) -> dict[str, Any]:
    """Pick the candidate whose codec is earliest in ``priority``."""
    return min(
        candidates,
        key=lambda info: _codec_rank(_normalize_codec(info.get("codec")), priority),
    )


def _select_download_info(
    download_infos: list[dict[str, Any]], preference: _QualityPreference
) -> dict[str, Any] | None:
    """Choose one download-info variant for ``preference`` (never raises)."""
    candidates = [info for info in download_infos if isinstance(info, dict)]
    if not candidates:
        return None

    if preference.lossless:
        lossless = [
            info
            for info in candidates
            if _is_lossless_codec(_normalize_codec(info.get("codec")))
        ]
        if lossless:
            best = max(_bitrate_kbps(info) for info in lossless)
            tied = [info for info in lossless if _bitrate_kbps(info) == best]
            return _pick_by_priority(tied, preference.codec_priority)
        # ADR-0020: no FLAC (no Plus / track has no flac variant) -> best mp3.
        mp3 = [
            info
            for info in candidates
            if _normalize_codec(info.get("codec")) in ("mp3", "mpeg")
        ]
        pool = (
            mp3
            or [
                info
                for info in candidates
                if not _is_lossless_codec(_normalize_codec(info.get("codec")))
            ]
            or candidates
        )
        best = max(_bitrate_kbps(info) for info in pool)
        tied = [info for info in pool if _bitrate_kbps(info) == best]
        return _pick_by_priority(tied, _MP3_FIRST_CODECS)

    lossy = [
        info
        for info in candidates
        if not _is_lossless_codec(_normalize_codec(info.get("codec")))
    ]
    pool = lossy or list(candidates)
    target = preference.target_bitrate_kbps or 320
    at_or_below = [info for info in pool if 0 < _bitrate_kbps(info) <= target]
    if at_or_below:
        best = max(_bitrate_kbps(info) for info in at_or_below)
        tied = [info for info in at_or_below if _bitrate_kbps(info) == best]
        return _pick_by_priority(tied, preference.codec_priority)
    positive = [info for info in pool if _bitrate_kbps(info) > 0]
    if positive:
        lowest = min(_bitrate_kbps(info) for info in positive)
        tied = [info for info in positive if _bitrate_kbps(info) == lowest]
        return _pick_by_priority(tied, preference.codec_priority)
    return _pick_by_priority(pool, preference.codec_priority)


def _decode_encryption_blob(value: str, *, what: str) -> bytes:
    """Decode a hex or base64 encryption key/IV value."""
    text = value.strip()
    if not text:
        raise ValueError(f"Empty FLAC encryption {what}")
    try:
        if len(text) in (32, 48, 64) and _HEX_RE.match(text):
            return bytes.fromhex(text)
        return base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError(f"Invalid FLAC encryption {what}") from exc


def _encryption_params(info: dict[str, Any]) -> tuple[str, str | None] | None:
    """Extract ``(key, iv)`` from download-info; None when unencrypted.

    Supports both shapes seen in the wild:
    - top-level ``key`` (hex, as in ``encraw``/get-file-info and the reference
      ma-provider-yandex-music provider), zero IV when no ``iv`` is given;
    - ``encryption`` dict with base64 ``key`` and optional base64 ``iv``
      (the shape used by download-info and previous provider versions).
    """
    encryption = info.get("encryption")
    key_raw: Any = None
    iv_raw: Any = None
    if isinstance(encryption, dict):
        key_raw = encryption.get("key")
        iv_raw = encryption.get("iv")
    if not isinstance(key_raw, str) or not key_raw.strip():
        key_raw = info.get("key")
        iv_raw = info.get("iv") if isinstance(info.get("iv"), str) else iv_raw
    if not isinstance(key_raw, str) or not key_raw.strip():
        return None
    iv = iv_raw if isinstance(iv_raw, str) and iv_raw.strip() else None
    return key_raw, iv


def _decryptor_for(info: dict[str, Any]) -> Any | None:
    """Build an AES-CTR decryptor for an encrypted download-info entry."""
    params = _encryption_params(info)
    if params is None:
        return None
    key_raw, iv_raw = params
    key = _decode_encryption_blob(key_raw, what="key")
    if len(key) not in (16, 24, 32):
        raise ValueError(f"Unsupported AES key length: {len(key)} bytes")
    if iv_raw is None:
        iv = bytes(16)
    else:
        iv = _decode_encryption_blob(iv_raw, what="iv")
        if len(iv) == 12:
            iv += bytes(4)
        if len(iv) != 16:
            raise ValueError(f"Unsupported AES-CTR IV length: {len(iv)} bytes")
    return Cipher(algorithms.AES(key), modes.CTR(iv)).decryptor()


class YandexProvider(MusicProvider):
    """Провайдер для Yandex Music.

    id: ClassVar[str] = "yandex"
    name: ClassVar[str] = "Yandex Music"
    """

    id: ClassVar[str] = "yandex"
    name: ClassVar[str] = "Yandex Music"
    capabilities: ClassVar[frozenset[ProviderFeature]] = frozenset(
        {
            ProviderFeature.SEARCH,
            ProviderFeature.SEARCH_OFFSETS,
            ProviderFeature.GET_TRACK,
            ProviderFeature.GET_ALBUM,
            ProviderFeature.GET_ARTIST,
            ProviderFeature.STREAM,
            ProviderFeature.COVER_ART,
            ProviderFeature.LIBRARY_TRACKS,
            ProviderFeature.PLAYLISTS,
            ProviderFeature.STARRED,
            ProviderFeature.LYRICS,
        }
    )

    def __init__(
        self, config: dict[str, Any], api_client: httpx.AsyncClient | None = None
    ) -> None:
        """Создать провайдер.

        token — config["token"] или переменная окружения SUBSHIM_YANDEX_OAUTH_TOKEN.
        quality — config["extra"]["quality"] или SUBSHIM_YANDEX_QUALITY
        (имя из core Quality, по умолчанию MP3_320).
        include_unavailable — config["extra"]["include_unavailable"] или
        SUBSHIM_YANDEX_INCLUDE_UNAVAILABLE (True/"true").
        api_client — опциональный внешний httpx.AsyncClient для тестов.
        """
        token = config.get("token") or os.environ.get("SUBSHIM_YANDEX_OAUTH_TOKEN", "")
        extra = config.get("extra", {})
        configured_quality = (
            extra.get("quality")
            or os.environ.get("SUBSHIM_YANDEX_QUALITY")
            or DEFAULT_QUALITY
        )
        self._quality = str(configured_quality).strip() or DEFAULT_QUALITY
        _preference_from_quality_name(self._quality)
        self._include_unavailable = (
            extra.get(
                "include_unavailable",
                os.environ.get("SUBSHIM_YANDEX_INCLUDE_UNAVAILABLE"),
            )
        ) in (True, "true", "1")
        self._api = YandexAPI(token, client=api_client or httpx.AsyncClient(timeout=30))

    async def close(self) -> None:
        """Закрыть API-клиент."""
        await self._api.close()

    @staticmethod
    def _artist_id(raw_artist: dict[str, Any]) -> str | None:
        """Числовой Yandex ID артиста из сырого dict, если он валиден."""
        artist_id = raw_artist.get("id")
        if isinstance(artist_id, bool) or not isinstance(artist_id, int | str):
            return None
        artist_id_str = str(artist_id)
        return artist_id_str if artist_id_str.isdigit() else None

    def _first_artist(self, raw: dict[str, Any]) -> Artist | None:
        """Первый артист трека как Artist с реальным Yandex ID (None если нет)."""
        artists_raw = raw.get("artists", [])
        if not artists_raw:
            return None
        first = artists_raw[0]
        if not isinstance(first, dict):
            return None
        name = first.get("name")
        artist_id = self._artist_id(first)
        if not name or artist_id is None:
            return None
        return Artist(
            id=f"{self.id}:{artist_id}",
            provider=self.id,
            name=name,
            cover_url=None,
            album_count=0,
            track_count=0,
        )

    def _lookup_artist(self, raw: dict[str, Any], artist_id: str) -> Artist | None:
        """Найти в ответе API артиста с заданным ID."""
        album = raw.get("album")
        album_artists = album.get("artists", []) if isinstance(album, dict) else []
        for artists_raw in (raw.get("artists", []), album_artists):
            for item in artists_raw:
                if not isinstance(item, dict) or self._artist_id(item) != artist_id:
                    continue
                name = item.get("name")
                if not name:
                    continue
                return Artist(
                    id=f"{self.id}:{artist_id}",
                    provider=self.id,
                    name=name,
                    cover_url=None,
                    album_count=0,
                    track_count=0,
                )
        return None

    def _to_track(self, raw: dict[str, Any]) -> Track:
        """Преобразовать сырый ответ API в Track."""
        artists = raw.get("artists", [])
        artist_name = ", ".join(a.get("name", "") for a in artists if a)
        album_artist = artists[0].get("name") if artists else None

        albums = raw.get("albums", [])
        album = albums[0] if albums else {}
        album_title = album.get("title") if isinstance(album, dict) else None
        cover_uri = album.get("coverUri") if isinstance(album, dict) else None

        cover_url = f"yandex:cover:{cover_uri}" if cover_uri else None

        return Track(
            id=f"yandex:{raw.get('id', '')}",
            provider=self.id,
            title=raw.get("title", ""),
            artist=artist_name,
            album=album_title,
            album_artist=album_artist,
            duration_seconds=(
                raw.get("durationMs", 0) // 1000 if raw.get("durationMs") else None
            ),
            track_number=raw.get("trackPosition"),
            year=album.get("year") if isinstance(album, dict) else None,
            genre=album.get("genre") if isinstance(album, dict) else None,
            cover_url=cover_url,
            explicit=raw.get("explicit"),
            local_path="",
        )

    def _artist_from_search(self, raw: dict[str, Any]) -> Artist | None:
        """ПреобразоватьArtist из /search type=artist в Artist (None если нет id/name)."""
        artist_id = self._artist_id(raw)
        name = raw.get("name")
        if not name or artist_id is None:
            return None
        cover_uri = raw.get("cover") or raw.get("coverUri")
        return Artist(
            id=f"{self.id}:{artist_id}",
            provider=self.id,
            name=name,
            cover_url=f"yandex:cover:{cover_uri}" if cover_uri else None,
            album_count=0,
            track_count=0,
        )

    def _album_from_search(self, raw: dict[str, Any]) -> Album:
        """Преобразовать Album из /search type=album."""
        artists = raw.get("artists", [])
        artist_name = ", ".join(
            a.get("name", "") for a in artists if isinstance(a, dict) and a.get("name")
        )
        first = artists[0] if artists and isinstance(artists[0], dict) else None
        artist_id = self._artist_id(first) if first is not None else None
        cover_uri = raw.get("coverUri")
        album_id = raw.get("id")
        return Album(
            id=f"{self.id}:{album_id}"
            if album_id is not None
            else f"{self.id}:{raw.get('title', '')}",
            provider=self.id,
            title=raw.get("title", ""),
            artist=artist_name,
            year=raw.get("year"),
            cover_url=f"yandex:cover:{cover_uri}" if cover_uri else None,
            track_count=raw.get("trackCount") or 0,
            duration_seconds=0,
            tracks=[],
        )

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        """Поиск треков с фильтрацией unavailable (если не include_unavailable)."""
        raw_items = await self._api.search_tracks(query, page=0, limit=limit)
        tracks: list[Track] = []
        for raw in raw_items:
            if not self._include_unavailable and raw.get("unavailable"):
                continue
            tracks.append(self._to_track(raw))
            if len(tracks) >= limit:
                break
        return tracks

    async def search_all(
        self,
        query: str,
        *,
        limit: int = 20,
        artist_count: int = 10,
        album_count: int = 10,
    ) -> Any:
        """Поиск: треки, уникальные артисты и альбомы без доп. запросов API."""
        from subshim.core.provider import SearchResult

        raw_items = await self._api.search_tracks(query, page=0, limit=limit)

        tracks: list[Track] = []
        seen_artists: set[str] = set()
        artists: list[Artist] = []
        seen_albums: set[str] = set()
        albums: list[Album] = []

        for raw in raw_items:
            if not self._include_unavailable and raw.get("unavailable"):
                continue

            track = self._to_track(raw)
            tracks.append(track)

            artists_raw = raw.get("artists", [])
            if artists_raw:
                first_artist = artists_raw[0]
                artist_name = (
                    first_artist.get("name") if isinstance(first_artist, dict) else None
                )
                if artist_name and artist_name not in seen_artists:
                    seen_artists.add(artist_name)
                    artists.append(
                        Artist(
                            id=f"yandex:{artist_name}",
                            provider=self.id,
                            name=artist_name,
                            cover_url=None,
                            album_count=0,
                            track_count=0,
                        )
                    )

            albums_raw = raw.get("albums", [])
            album = albums_raw[0] if albums_raw else None
            if isinstance(album, dict):
                album_id = album.get("id")
                if album_id and album_id not in seen_albums:
                    seen_albums.add(album_id)
                    cover_uri = album.get("coverUri")
                    albums.append(
                        Album(
                            id=f"yandex:{album_id}",
                            provider=self.id,
                            title=album.get("title", ""),
                            artist=artist_name if artists_raw else "",
                            year=album.get("year"),
                            cover_url=(
                                f"yandex:cover:{cover_uri}" if cover_uri else None
                            ),
                            track_count=0,
                            duration_seconds=0,
                            tracks=[],
                        )
                    )

            if len(tracks) >= limit:
                break

        return SearchResult(
            tracks=tracks[:limit],
            artists=artists[:artist_count],
            albums=albums[:album_count],
        )

    async def search_page(
        self,
        query: str,
        *,
        song_count: int = 20,
        song_offset: int = 0,
        artist_count: int = 10,
        artist_offset: int = 0,
        album_count: int = 10,
        album_offset: int = 0,
    ) -> Any:
        """Поиск с постраничными оффсетами для каждого типа (Yandex /search).

        Yandex /search поддерживает ``type`` + ``page`` + ``limit``, поэтому
        каждый тип запрашивается отдельно со своим оффсетом и лимитом. Отрицательные
        оффсеты и лимиты<=0 нормализуются в 0/пустой результат.
        """
        from subshim.core.provider import SearchResult

        # Нормализуем оффсеты: Yandex page>=0; отрицательные -> 0.
        song_offset = max(song_offset, 0)
        artist_offset = max(artist_offset, 0)
        album_offset = max(album_offset, 0)

        tracks: list[Track] = []
        if song_count > 0:
            raw_tracks = await self._api.search(
                query, type_="track", page=song_offset, limit=song_count
            )
            for raw in raw_tracks:
                if not self._include_unavailable and raw.get("unavailable"):
                    continue
                tracks.append(self._to_track(raw))

        artists: list[Artist] = []
        if artist_count > 0:
            raw_artists = await self._api.search(
                query, type_="artist", page=artist_offset, limit=artist_count
            )
            seen_artists: set[str] = set()
            for raw in raw_artists:
                artist = self._artist_from_search(raw)
                if artist is None or artist.name.casefold().strip() in seen_artists:
                    continue
                seen_artists.add(artist.name.casefold().strip())
                artists.append(artist)

        albums: list[Album] = []
        if album_count > 0:
            raw_albums = await self._api.search(
                query, type_="album", page=album_offset, limit=album_count
            )
            seen_albums: set[str] = set()
            for raw in raw_albums:
                album_id = raw.get("id")
                if not isinstance(album_id, (str, int)) or str(album_id) in seen_albums:
                    continue
                seen_albums.add(str(album_id))
                albums.append(self._album_from_search(raw))

        return SearchResult(
            tracks=tracks[:song_count],
            artists=artists[:artist_count],
            albums=albums[:album_count],
        )

    async def get_all_artists(self) -> list[Artist]:
        """Все артисты для getIndexes из трендов Yandex (без пустого поиска).

        Пустой ``text`` в ``/search`` у Yandex даёт пустой результат, поэтому
        базовая реализация через ``search_all("")`` не годится. Здесь берём
        тренды через ``search_tracks("")``: уникальные первые артисты треков,
        нормализация по ``casefold + strip``.

        ``Artist.id`` — реальный Yandex ID артиста (``yandex:<numeric id>``) из
        ``raw["artists"][0]["id"]``, а не имя: такой ID резолвит
        :meth:`get_artist`, поэтому артист из getIndexes открывается. Треки без
        числового ID артиста пропускаются — для них get_artist вернул бы None.

        Глубина: одна страница ``search_tracks`` с ``limit=_ALL_ARTISTS_LIMIT``,
        без постраничного обхода; недоступные треки отсекаются, если не
        ``include_unavailable``.
        """
        raw_items = await self._api.search_tracks("", page=0, limit=_ALL_ARTISTS_LIMIT)

        seen: set[str] = set()
        artists: list[Artist] = []
        for raw in raw_items:
            if not self._include_unavailable and raw.get("unavailable"):
                continue
            artist = self._first_artist(raw)
            if artist is None:
                continue
            key = artist.name.casefold().strip()
            if not key or key in seen:
                continue
            seen.add(key)
            artists.append(artist)
            if len(artists) >= _ALL_ARTISTS_LIMIT:
                break
        return artists

    async def get_track(self, track_id: str) -> Track | None:
        """Получить трек по external_id."""
        raw = await self._api.get_track(track_id)
        if raw is None:
            return None
        return self._to_track(raw)

    def _to_album(self, raw: dict[str, Any]) -> Album:
        """Преобразовать сырой ответ /albums/{id}/with-tracks в Album."""
        artists = raw.get("artists", [])
        artist_name = ", ".join(
            a.get("name", "") for a in artists if isinstance(a, dict) and a.get("name")
        )
        first = artists[0] if artists and isinstance(artists[0], dict) else None
        artist_id = self._artist_id(first) if first is not None else None
        cover_uri = raw.get("coverUri")
        cover_url = f"yandex:cover:{cover_uri}" if cover_uri else None
        album_title = raw.get("title", "")

        tracks: list[Track] = []
        volumes = raw.get("volumes", [])
        if isinstance(volumes, list):
            for disc in volumes:
                if not isinstance(disc, list):
                    continue
                for raw_track in disc:
                    if not isinstance(raw_track, dict):
                        continue
                    if not self._include_unavailable and raw_track.get("unavailable"):
                        continue
                    track = self._to_track(raw_track)
                    update: dict[str, Any] = {}
                    if track.album is None:
                        update["album"] = album_title or None
                    if track.cover_url is None:
                        update["cover_url"] = cover_url
                    tracks.append(track.model_copy(update=update) if update else track)

        duration_ms = raw.get("durationMs")
        if isinstance(duration_ms, int):
            duration_seconds = duration_ms // 1000
        else:
            duration_seconds = sum(t.duration_seconds or 0 for t in tracks)
        track_count = raw.get("trackCount")
        if not isinstance(track_count, int):
            track_count = len(tracks)

        return Album(
            id=f"{self.id}:{raw.get('id', '')}",
            provider=self.id,
            title=album_title,
            artist=artist_name or None,
            artist_id=f"{self.id}:{artist_id}" if artist_id else None,
            year=raw.get("year"),
            genre=raw.get("genre"),
            cover_url=cover_url,
            track_count=track_count,
            duration_seconds=duration_seconds,
            tracks=tracks,
        )

    async def get_album(self, album_id: str) -> Album | None:
        """Получить альбом с треками по Yandex ID (префикс ``yandex:`` опционален)."""
        raw_id = album_id.removeprefix(f"{self.id}:")
        if not raw_id:
            return None
        raw = await self._api.get_album(raw_id)
        if raw is None:
            return None
        return self._to_album(raw)

    async def get_artist(self, artist_id: str) -> Artist | None:
        """Исполнитель по Yandex ID (или по имени — легаси-формат).

        Отдельного ``/artists/{id}`` в ``YandexAPI`` нет и в этом PR не
        добавляется, поэтому резолвим через уже существующий ``search_tracks``:
        числовой ID ищем в ``artists`` трендовой выдачи, имя — как поисковый
        запрос с фильтром по нормализованному имени. Это делает артистов из
        :meth:`get_all_artists` открываемыми из getIndexes.

        Пустой или невалидный ID, а также отсутствие совпадений → None.
        """
        raw_id = artist_id.removeprefix(f"{self.id}:")
        if not raw_id:
            return None

        if raw_id.isdigit():
            found = await self._find_by_numeric_id(raw_id)
            if found is not None:
                return found
            return None

        raw_items = await self._api.search_tracks(
            raw_id, page=0, limit=_ARTIST_LOOKUP_LIMIT
        )
        wanted = raw_id.casefold().strip()
        for raw in raw_items:
            if not self._include_unavailable and raw.get("unavailable"):
                continue
            artist = self._first_artist(raw)
            if artist is not None and artist.name.casefold().strip() == wanted:
                return artist
        return None

    async def _find_by_numeric_id(self, artist_id: str) -> Artist | None:
        """Найти артиста по числовому ID через ту же трендовую выдачу."""
        raw_items = await self._api.search_tracks("", page=0, limit=_ALL_ARTISTS_LIMIT)
        for raw in raw_items:
            if not self._include_unavailable and raw.get("unavailable"):
                continue
            artist = self._lookup_artist(raw, artist_id)
            if artist is not None:
                return artist
        return None

    @staticmethod
    def _decrypt_flac(data: bytes, info: dict[str, Any]) -> bytes:
        """AES-CTR расшифровать поток (hex/base64 key, optional iv, zero IV).

        Без ключа в download-info данные возвращаются как есть.
        """
        decryptor = _decryptor_for(info)
        if decryptor is None:
            return data
        return decryptor.update(data) + decryptor.finalize()

    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        """Открыть стрим трека.

        ``quality`` — запрос, не обязательство (ADR-0020):
        LOSSLESS -> flac (fallback: лучший mp3), HIGH -> ~320 kbps,
        MEDIUM -> ~192 kbps, LOW -> ~96 kbps; None/UNKNOWN используют
        настроенное ``extra.quality``. Для lossy выбирается лучший вариант не
        выше целевого битрейта, при его отсутствии — ближайший доступный.
        Зашифрованный поток расшифровывается AES-CTR (zero IV, hex key).
        """
        download_infos = await self._api.get_download_info(track_id)
        if not download_infos:
            raise ValueError(f"No download info for track: {track_id}")

        preference = _preference_for_quality(quality, self._quality)
        chosen = _select_download_info(download_infos, preference)
        if chosen is None:
            raise ValueError(f"No download info for track: {track_id}")

        codec = _normalize_codec(chosen.get("codec"))
        content_type = _content_type_for_codec(codec)

        direct_link = chosen.get("directLink")
        if not isinstance(direct_link, str) or not direct_link:
            raise ValueError(f"No directLink for track: {track_id}")

        decryptor = _decryptor_for(chosen)

        request = self._api._client.build_request("GET", direct_link)
        response = await self._api._client.send(
            request, stream=True, follow_redirects=True
        )
        if response.status_code != 200:
            await response.aclose()
            raise ValueError(
                f"Direct link fetch failed {response.status_code} for track: {track_id}"
            )

        content_length_raw = response.headers.get("content-length")
        try:
            content_length = int(content_length_raw) if content_length_raw else None
        except ValueError:
            content_length = None
        if content_length == 0:
            content_length = None

        async def _iterator() -> AsyncIterator[bytes]:
            try:
                async for chunk in response.aiter_bytes():
                    if decryptor is not None:
                        chunk = decryptor.update(chunk)
                    if chunk:
                        yield chunk
                if decryptor is not None:
                    final = decryptor.finalize()
                    if final:
                        yield final
            finally:
                await response.aclose()

        return StreamHandle(
            iterator=_iterator(),
            content_type=content_type,
            content_length=content_length,
        )

    @staticmethod
    def _playlist_cover_url(raw: dict[str, Any]) -> str | None:
        """Обложка плейлиста: legacy ``coverUri`` или Yandex ``cover.uri``."""
        cover_uri = raw.get("coverUri")
        if not isinstance(cover_uri, str) or not cover_uri:
            cover = raw.get("cover")
            cover_uri = cover.get("uri") if isinstance(cover, dict) else None
        if isinstance(cover_uri, str) and cover_uri:
            return f"yandex:cover:{cover_uri}"
        return None

    @staticmethod
    def _playlist_owner_uid(raw: dict[str, Any], fallback: str = "") -> str:
        """UID владельца плейлиста (``owner.uid`` или верхнеуровневый ``uid``)."""
        owner = raw.get("owner")
        owner_uid = owner.get("uid") if isinstance(owner, dict) else None
        if owner_uid is None:
            owner_uid = raw.get("uid")
        if owner_uid is not None:
            return str(owner_uid)
        return fallback

    @staticmethod
    def _playlist_external_id(
        raw: dict[str, Any], fallback_uid: str = "", fallback_id: str = ""
    ) -> str:
        """Внешний ID плейлиста: Yandex ``owner_uid:kind`` либо legacy ``id``."""
        raw_id = raw.get("id")
        if isinstance(raw_id, int | str) and str(raw_id):
            return str(raw_id)
        kind = raw.get("kind")
        owner_uid = YandexProvider._playlist_owner_uid(raw, fallback_uid)
        if owner_uid and kind is not None:
            return f"{owner_uid}:{kind}"
        if kind is not None:
            return str(kind)
        if isinstance(raw.get("playlistUuid"), str) and raw["playlistUuid"]:
            return str(raw["playlistUuid"])
        return fallback_id

    @staticmethod
    def _playlist_is_public(raw: dict[str, Any]) -> bool:
        """Публичность: legacy ``public`` bool или Yandex ``visibility``."""
        public = raw.get("public")
        if isinstance(public, bool):
            return public
        visibility = raw.get("visibility")
        return visibility == "public"

    @staticmethod
    def _playlist_timestamps(raw: dict[str, Any]) -> tuple[str | None, str | None]:
        """Даты создания/изменения (ISO 8601), если Yandex их вернул."""
        created = raw.get("created")
        modified = raw.get("modified")
        return (
            created if isinstance(created, str) else None,
            modified if isinstance(modified, str) else None,
        )

    @staticmethod
    def _index_fetched_tracks(
        fetched: list[dict[str, Any]],
    ) -> dict[str, dict[str, Any]]:
        """Проиндексировать полные треки по ``id`` и ``<id>:<albumId>``."""
        by_id: dict[str, dict[str, Any]] = {}
        for track in fetched:
            if not isinstance(track, dict) or track.get("id") is None:
                continue
            track_id = str(track["id"])
            by_id.setdefault(track_id, track)
            albums = track.get("albums")
            if isinstance(albums, list) and albums:
                first_album = albums[0]
                if isinstance(first_album, dict) and first_album.get("id") is not None:
                    by_id.setdefault(f"{track_id}:{first_album['id']}", track)
        return by_id

    async def _resolve_track_refs(self, track_refs: list[str]) -> list[dict[str, Any]]:
        """Развернуть ссылки ``id``/``id:albumId`` в полные треки через ``/tracks``.

        Дубликаты запрашиваются один раз; неизвестные/удалённые ID, которых
        нет в ответе API, пропускаются. Порядок ссылок сохраняется.
        """
        requested: list[str] = []
        seen: set[str] = set()
        for track_ref in track_refs:
            if track_ref and track_ref not in seen:
                seen.add(track_ref)
                requested.append(track_ref)
        if not requested:
            return []
        fetched = await self._api.get_tracks(requested)
        by_id = self._index_fetched_tracks(fetched)
        resolved: list[dict[str, Any]] = []
        for track_ref in track_refs:
            base_id = track_ref.split(":", 1)[0]
            track = by_id.get(track_ref) or by_id.get(base_id)
            if track is not None:
                resolved.append(track)
        return resolved

    async def _resolve_playlist_tracks(
        self, raw_tracks: list[Any]
    ) -> list[dict[str, Any]]:
        """Развернуть ``tracks`` плейлиста в полные Track-dict.

        Yandex ``/users/{uid}/playlists/{kind}`` отдаёт элементы как
        TrackShort (``id``/``albumId``, иногда с вложенным ``track``), поэтому
        полные треки дозапрашиваются батчем ``/tracks``. Legacy/mock элементы,
        уже содержащие полный трек, используются как есть.
        """
        resolved: list[dict[str, Any] | None] = []
        short_positions: list[tuple[int, str]] = []
        for item in raw_tracks:
            if not isinstance(item, dict):
                continue
            if not self._include_unavailable and item.get("unavailable"):
                continue
            nested = item.get("track")
            if isinstance(nested, dict) and ("title" in nested or "artists" in nested):
                if not self._include_unavailable and nested.get("unavailable"):
                    continue
                resolved.append(nested)
                continue
            if "title" in item or "artists" in item:
                resolved.append(item)
                continue
            track_id = item.get("id")
            if track_id is None:
                continue
            album_id = item.get("albumId") or item.get("album_id")
            request_id = f"{track_id}:{album_id}" if album_id else str(track_id)
            short_positions.append((len(resolved), request_id))
            resolved.append(None)

        if short_positions:
            requested: list[str] = []
            for _, request_id in short_positions:
                if request_id not in requested:
                    requested.append(request_id)
            fetched = await self._api.get_tracks(requested)
            by_id = self._index_fetched_tracks(fetched)
            for position, request_id in short_positions:
                base_id = request_id.split(":", 1)[0]
                resolved[position] = by_id.get(request_id) or by_id.get(base_id)

        return [track for track in resolved if isinstance(track, dict)]

    def _to_playlist(
        self,
        raw: dict[str, Any],
        raw_tracks: list[dict[str, Any]],
        *,
        fallback_uid: str = "",
        fallback_id: str = "",
    ) -> Playlist:
        """Преобразовать сырой ответ Yandex playlist endpoint в Playlist."""
        entries: list[Track] = []
        for raw_track in raw_tracks:
            if not isinstance(raw_track, dict):
                continue
            if not self._include_unavailable and raw_track.get("unavailable"):
                continue
            entries.append(self._to_track(raw_track))

        created, changed = self._playlist_timestamps(raw)
        external_id = self._playlist_external_id(raw, fallback_uid, fallback_id)
        return Playlist(
            id=f"{self.id}:{external_id}",
            provider=self.id,
            name=raw.get("title", ""),
            comment=raw.get("description"),
            owner=self._playlist_owner_uid(raw, fallback_uid),
            public=self._playlist_is_public(raw),
            song_count=int(raw.get("trackCount") or len(entries)),
            duration_seconds=int(raw.get("durationMs", 0)) // 1000
            if raw.get("durationMs")
            else sum(t.duration_seconds or 0 for t in entries),
            created=created,
            changed=changed,
            cover_url=self._playlist_cover_url(raw),
            entries=entries,
        )

    async def get_playlists(self) -> list[Playlist]:
        """Плейлисты пользователя, навешанные на аккаунт."""
        uid = await self._api.get_account_uid()
        if uid is None:
            return []
        raw_list = await self._api.get_playlists(uid)
        playlists: list[Playlist] = []
        for raw in raw_list:
            if not isinstance(raw, dict):
                continue
            created, changed = self._playlist_timestamps(raw)
            external_id = self._playlist_external_id(raw, uid)
            playlists.append(
                Playlist(
                    id=f"{self.id}:{external_id}",
                    provider=self.id,
                    name=raw.get("title", ""),
                    comment=raw.get("description"),
                    owner=self._playlist_owner_uid(raw, uid),
                    public=self._playlist_is_public(raw),
                    song_count=int(raw.get("trackCount") or 0),
                    duration_seconds=int(raw.get("durationMs", 0)) // 1000
                    if raw.get("durationMs")
                    else 0,
                    created=created,
                    changed=changed,
                    cover_url=self._playlist_cover_url(raw),
                    entries=[],
                )
            )
        return playlists

    async def get_playlist(self, playlist_id: str) -> Playlist | None:
        """Один плейлист с треками по Yandex ID (префикс ``yandex:`` опционален)."""
        raw_id = playlist_id.removeprefix(f"{self.id}:")
        if not raw_id:
            return None
        raw = await self._api.get_playlist(raw_id)
        if raw is None:
            return None
        raw_tracks = raw.get("tracks", [])
        if not isinstance(raw_tracks, list):
            raw_tracks = []
        resolved_tracks = await self._resolve_playlist_tracks(raw_tracks)
        fallback_uid = raw_id.split(":", 1)[0] if ":" in raw_id else ""
        return self._to_playlist(
            raw,
            resolved_tracks,
            fallback_uid=fallback_uid,
            fallback_id=raw_id,
        )

    async def get_starred(self) -> list[Track]:
        """Вернуть понравившиеся треки пользователя (get_starred по контракту)."""
        uid = await self._api.get_account_uid()
        if not uid:
            return []
        track_refs = await self._api.get_liked_tracks(uid)
        if not track_refs:
            return []
        raw_tracks = await self._resolve_track_refs(track_refs)
        tracks: list[Track] = []
        for raw in raw_tracks:
            if not self._include_unavailable and raw.get("unavailable"):
                continue
            tracks.append(self._to_track(raw))
        return tracks

    async def star(self, track_id: str) -> None:
        """Добавить трек в понравившиеся (идемпотентно)."""
        raw_id = track_id.removeprefix(f"{self.id}:")
        if not raw_id:
            return
        uid = await self._api.get_account_uid()
        if not uid:
            return
        await self._api.star_tracks(uid, [raw_id])

    async def unstar(self, track_id: str) -> None:
        """Удалить трек из понравившихся (идемпотентно)."""
        raw_id = track_id.removeprefix(f"{self.id}:")
        if not raw_id:
            return
        uid = await self._api.get_account_uid()
        if not uid:
            return
        await self._api.unstar_tracks(uid, [raw_id])

    async def get_cover(self, cover_id: str) -> bytes:
        """Получить обложку альбома.

        cover_id — album coverUri (например "av/..."). Пробрасывает исключение API.
        """
        return await self._api.get_cover(cover_id)

    async def get_lyrics(self, track_id: str) -> Lyrics | None:
        """Получить текст песни по ID трека.

        404 / плюс-only / пустой текст -> None (API уже сводит эти случаи
        к None). Простой текст -> Lyrics(synced=False) со одной строкой
        без start; синхронизированный текст сохраняет start_offset.
        """
        result = await self._api.get_lyrics(track_id)
        if result is None or result.is_empty:
            return None
        return Lyrics(
            synced=not result.plain,
            lines=[
                LyricsLine(text=line.text, start=line.start_ms) for line in result.lines
            ],
        )
