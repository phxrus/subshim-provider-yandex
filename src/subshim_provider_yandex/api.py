"""Yandex Music API клиент."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

BASE_URL = "https://api.music.yandex.net"
_COVER_URL_TEMPLATE = "https://avatars.yandex.net/get-music-cover/{cover_uri}/{size}"
# Yandex /tracks and likes writes accept a bounded list of track ids. Chunk
# larger requests at the same batch size as the reference provider (50).
TRACKS_BATCH_SIZE = 50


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
        if client is None:
            self._client = httpx.AsyncClient(
                timeout=30,
                follow_redirects=True,
                headers={
                    "Authorization": f"OAuth {token}",
                    "User-Agent": "Subshim/0.1.0",
                    "X-Yandex-Music-Client": "YandexMusicAndroid/6.05.0",
                },
            )
        else:
            self._client = client

    async def close(self) -> None:
        """Закрыть клиент, если он был создан внутри."""
        if self._owns_client:
            await self._client.aclose()

    def _cover_url(self, cover_uri: str, *, size: str = "1000x1000") -> str:
        if "{size}" in cover_uri:
            replaced = cover_uri.replace("{size}", size)
            return f"https://avatars.yandex.net/get-music-cover/{replaced}"
        return _COVER_URL_TEMPLATE.format(cover_uri=cover_uri, size=size)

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
        response = await self._client.request(
            method, url, params=params, json=json, data=data
        )
        if response.status_code == 204:
            return {}
        if response.status_code != 200:
            raise YandexAPIError(
                f"Yandex API error {response.status_code}", response.status_code
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise YandexAPIError(f"Invalid JSON: {exc}", response.status_code) from exc
        if isinstance(payload, dict) and "error" in payload:
            error = payload["error"] if isinstance(payload["error"], dict) else {}
            raise YandexAPIError(
                error.get("message", "Yandex API error"),
                error.get("code", response.status_code),
            )
        if not isinstance(payload, dict):
            raise YandexAPIError("Invalid JSON: expected object", response.status_code)
        return payload  # type: ignore[no-any-return]

    async def search_tracks(
        self, query: str, *, page: int = 0, limit: int = 20
    ) -> list[dict[str, Any]]:
        """Поиск треков. Возвращает список сырых dict (режем limit)."""
        data = await self._request(
            "/search",
            params={
                "text": query,
                "type": "track",
                "page": page,
                "nocorrect": "true",
            },
        )
        items = data.get("result", {}).get("tracks", {}).get("items", [])
        if not isinstance(items, list):
            return []
        return items[:limit]

    async def search(
        self,
        query: str,
        *,
        type_: str = "track",
        page: int = 0,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Поиск по конкретному типу (track/artist/album) со страницей.

        Yandex /search принимает ``type``, ``page`` и ``limit``; ``result.<type>s.items``
        содержит найденные объекты того типа. Возвращает сырые dict, резаные по
        ``limit``. Пустой/неизвестный тип или несловарный result -> [].
        """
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
        result = data.get("result")
        if not isinstance(result, dict):
            return []
        section_key = f"{type_}s"
        section = result.get(section_key)
        if not isinstance(section, dict):
            return []
        items = section.get("items", [])
        if not isinstance(items, list):
            return []
        return items[:limit]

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

    async def get_download_info(self, track_id: str) -> list[dict[str, Any]]:
        """Получить варианты скачивания. 404/пусто -> [] (не падать)."""
        try:
            data = await self._request(f"/tracks/{track_id}/download-info")
        except YandexAPIError as exc:
            if exc.code == 404:
                return []
            raise
        result = data.get("result")
        if isinstance(result, list):
            return result
        return []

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
