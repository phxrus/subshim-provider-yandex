"""Провайдер Yandex Music: поиск, трек, стрим, обложка."""

from __future__ import annotations

import os
import base64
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
from .api import YandexAPI

__all__ = ["YandexProvider"]

DEFAULT_QUALITY = "MP3_320"

# Лимит артистов для getIndexes (одна страница search_tracks).
_ALL_ARTISTS_LIMIT = 10_000
# Глубина поиска для резолва одного артиста по имени.
_ARTIST_LOOKUP_LIMIT = 50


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
        (по умолчанию MP3_320).
        include_unavailable — config["extra"]["include_unavailable"] или
        SUBSHIM_YANDEX_INCLUDE_UNAVAILABLE (True/"true").
        api_client — опциональный внешний httpx.AsyncClient для тестов.
        """
        token = config.get("token") or os.environ.get("SUBSHIM_YANDEX_OAUTH_TOKEN", "")
        extra = config.get("extra", {})
        self._quality = extra.get(
            "quality", os.environ.get("SUBSHIM_YANDEX_QUALITY", DEFAULT_QUALITY)
        )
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

    def _codec_for_quality(self, quality: Quality | None) -> tuple[str, str]:
        """Вернуть (codec, content_type) для запрошенного качества.

        LOSSLESS -> flac/audio/flac; все остальные (включая None) -> mp3/audio/mpeg.
        """
        if quality is Quality.LOSSLESS:
            return "flac", "audio/flac"
        return "mp3", "audio/mpeg"

    def _decrypt_flac(self, data: bytes, encryption: dict[str, Any]) -> bytes:
        """AES-CTR расшифровать FLAC-поток.

        encryption содержит "key" (base64) и опционально "iv" (base64, 16 байт).
        Блок шифрования — 16 байт. Без ключа данные возвращаются как есть.
        """
        key_b64 = encryption.get("key", "")
        if not key_b64:
            return data
        key = base64.b64decode(key_b64)
        iv_b64 = encryption.get("iv")
        nonce = base64.b64decode(iv_b64) if iv_b64 else bytes(16)
        cipher = Cipher(algorithms.AES(key), modes.CTR(nonce))
        decryptor = cipher.decryptor()
        return decryptor.update(data) + decryptor.finalize()

    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        """Открыть стрим трека.

        Выбирает вариант download-info по качеству (flac для LOSSLESS, иначе mp3).
        FLAC-поток расшифровывается AES-CTR. При отсутствии запрошенного кодека —
        fallback на лучший доступный стрим, никогда не падает.
        """
        download_infos = await self._api.get_download_info(track_id)
        if not download_infos:
            raise ValueError(f"No download info for track: {track_id}")

        codec, content_type = self._codec_for_quality(quality)

        chosen = None
        max_bitrate = -1
        for info in download_infos:
            info_codec = info.get("codec", "")
            bitrate = info.get("bitrateInKbps", 0)
            if info_codec == codec and bitrate > max_bitrate:
                chosen = info
                max_bitrate = bitrate
        if chosen is None:
            chosen = download_infos[0]
            codec = chosen.get("codec", codec)
            content_type = {
                "flac": "audio/flac",
                "mp3": "audio/mpeg",
                "aac": "audio/aac",
            }.get(codec, "audio/mpeg")

        direct_link = chosen.get("directLink")
        if not direct_link:
            raise ValueError(f"No directLink for track: {track_id}")

        response = await self._api._client.get(direct_link, follow_redirects=True)
        if response.status_code != 200:
            raise ValueError(
                f"Direct link fetch failed {response.status_code} for track: {track_id}"
            )

        data = response.content

        if codec == "flac":
            encryption = chosen.get("encryption") or {}
            data = self._decrypt_flac(data, encryption)
            content_type = "audio/flac"

        content_length = len(data) or None

        async def _iterator() -> Any:
            yield data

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
