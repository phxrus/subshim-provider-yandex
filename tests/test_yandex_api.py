"""Тесты YandexAPI (httpx.MockTransport, без живых вызовов)."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest

from subshim_provider_yandex.api import LyricsLine, YandexAPI, YandexAPIError

TRACK1 = {
    "id": "1",
    "title": "Track One",
    "artists": [{"id": "a1", "name": "Artist One"}],
    "albums": [
        {
            "id": "al1",
            "title": "Album One",
            "year": 2020,
            "genre": "Rock",
            "coverUri": "av/10994716/63a11b2a.a.2798514-0",
        }
    ],
    "durationMs": 240000,
    "trackPosition": 1,
    "explicit": False,
}

TRACK2 = {
    "id": "2",
    "title": "Track Two",
    "artists": [{"id": "a2", "name": "Artist Two"}],
    "albums": [],
    "durationMs": 180000,
    "trackPosition": 2,
    "explicit": True,
}

ALBUM = {
    "id": "al1",
    "title": "Album One",
    "artists": [{"id": "a1", "name": "Artist One"}],
    "year": 2020,
    "genre": "Rock",
    "coverUri": "av/10994716/63a11b2a.a.2798514-0",
    "trackCount": 1,
    "volumes": [[TRACK1]],
}


def _make_transport(
    json_response: dict[str, Any], status: int = 200
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json=json_response, request=request)

    return httpx.MockTransport(handler)


@pytest.mark.asyncio
async def test_search_tracks_returns_items() -> None:
    transport = _make_transport({"result": {"tracks": {"items": [TRACK1, TRACK2]}}})
    api = YandexAPI("token", client=httpx.AsyncClient(transport=transport))

    try:
        items = await api.search_tracks("Queen", page=0, limit=20)
    finally:
        await api.close()

    assert len(items) == 2
    assert items[0]["id"] == "1"
    assert items[1]["id"] == "2"


@pytest.mark.asyncio
async def test_search_tracks_limit_slice() -> None:
    transport = _make_transport({"result": {"tracks": {"items": [TRACK1, TRACK2]}}})
    api = YandexAPI("token", client=httpx.AsyncClient(transport=transport))

    try:
        items = await api.search_tracks("Queen", limit=1)
    finally:
        await api.close()

    assert len(items) == 1
    assert items[0]["id"] == "1"


@pytest.mark.asyncio
async def test_get_track_returns_dict() -> None:
    transport = _make_transport({"result": [TRACK1]})
    api = YandexAPI("token", client=httpx.AsyncClient(transport=transport))

    try:
        track = await api.get_track("1")
    finally:
        await api.close()

    assert track == TRACK1


@pytest.mark.asyncio
async def test_get_track_empty_returns_none() -> None:
    transport = _make_transport({"result": []})
    api = YandexAPI("token", client=httpx.AsyncClient(transport=transport))

    try:
        track = await api.get_track("1")
    finally:
        await api.close()

    assert track is None


@pytest.mark.asyncio
async def test_get_album_returns_dict() -> None:
    captured: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request.url.path)
        return httpx.Response(200, json={"result": ALBUM}, request=request)

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )

    try:
        album = await api.get_album("al1")
    finally:
        await api.close()

    assert album == ALBUM
    assert captured == ["/albums/al1/with-tracks"]


@pytest.mark.asyncio
async def test_get_album_404_returns_none() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            404, json={"error": {"message": "Not found"}}, request=request
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )

    try:
        album = await api.get_album("al1")
    finally:
        await api.close()

    assert album is None


@pytest.mark.asyncio
async def test_get_download_info_returns_list() -> None:
    transport = _make_transport(
        {
            "result": [
                {
                    "codec": "mp3",
                    "bitrateInKbps": 320,
                    "directLink": "https://x/y.mp3",
                }
            ]
        }
    )
    api = YandexAPI("token", client=httpx.AsyncClient(transport=transport))

    try:
        info = await api.get_download_info("1")
    finally:
        await api.close()

    assert len(info) == 1
    assert info[0]["codec"] == "mp3"
    assert info[0]["bitrateInKbps"] == 320


@pytest.mark.asyncio
async def test_get_download_info_404_returns_empty() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            404, json={"error": {"message": "Not found"}}, request=request
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )

    try:
        info = await api.get_download_info("1")
    finally:
        await api.close()

    assert info == []


@pytest.mark.asyncio
async def test_get_cover_uses_template() -> None:
    captured: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(str(request.url))
        return httpx.Response(200, content=b"cover-bytes", request=request)

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )

    try:
        data = await api.get_cover("av/10994716/63a11b2a.a.2798514-0", size="1000x1000")
    finally:
        await api.close()

    assert data == b"cover-bytes"
    assert captured
    url = captured[0]
    assert "get-music-cover" in url
    assert "1000x1000" in url


@pytest.mark.asyncio
async def test_non_200_raises_yandex_api_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            500, json={"error": {"message": "Server error"}}, request=request
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )

    try:
        with pytest.raises(YandexAPIError) as exc:
            await api.search_tracks("Queen")
        assert exc.value.code == 500
    finally:
        await api.close()


def test_cover_url_replaces_size_placeholder() -> None:
    api = YandexAPI("token", client=MagicMock())

    assert api._cover_url("avatars/{size}/cover", size="200x200") == (
        "https://avatars.yandex.net/get-music-cover/avatars/200x200/cover"
    )
    assert api._cover_url("av/1/cover") == (
        "https://avatars.yandex.net/get-music-cover/av/1/cover/1000x1000"
    )


@pytest.mark.asyncio
async def test_request_invalid_json_keeps_cause() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"not json", request=request)

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )

    try:
        with pytest.raises(YandexAPIError, match="Invalid JSON") as exc:
            await api.search_tracks("Queen")
        assert isinstance(exc.value.__cause__, ValueError)
    finally:
        await api.close()


@pytest.mark.asyncio
async def test_get_account_uid_returns_uid() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"result": {"uid": 12345}}, request=request)

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        assert await api.get_account_uid() == "12345"
    finally:
        await api.close()


@pytest.mark.asyncio
async def test_get_account_uid_404_returns_none() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            404, json={"error": {"message": "not found", "code": 404}}, request=request
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        assert await api.get_account_uid() is None
    finally:
        await api.close()


@pytest.mark.asyncio
async def test_get_account_uid_uses_account_status() -> None:
    captured: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request.url.path)
        return httpx.Response(
            200,
            json={"result": {"account": {"uid": 12345}}},
            request=request,
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        assert await api.get_account_uid() == "12345"
    finally:
        await api.close()

    assert captured == ["/account/status"]


@pytest.mark.asyncio
async def test_get_account_uid_falls_back_to_legacy_account() -> None:
    captured: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request.url.path)
        if request.url.path == "/account/status":
            return httpx.Response(
                404,
                json={"error": {"message": "not found", "code": 404}},
                request=request,
            )
        return httpx.Response(200, json={"result": {"uid": 12345}}, request=request)

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        assert await api.get_account_uid() == "12345"
    finally:
        await api.close()

    assert captured == ["/account/status", "/account"]


@pytest.mark.asyncio
async def test_get_playlists_returns_list() -> None:
    captured: list[str] = []
    PLAYLISTS = [
        {"id": "pl1", "title": "My Playlist", "trackCount": 2, "public": True},
        {"id": "pl2", "title": "Empty", "trackCount": 0},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request.url.path)
        return httpx.Response(
            200, json={"result": {"playlists": PLAYLISTS}}, request=request
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        result = await api.get_playlists("12345")
    finally:
        await api.close()

    assert result == PLAYLISTS
    assert captured == ["/users/12345/playlists/list"]


@pytest.mark.asyncio
async def test_get_playlists_result_is_list() -> None:
    PLAYLISTS = [
        {"kind": 7, "title": "My Playlist", "owner": {"uid": 12345}},
        {"kind": 8, "title": "Empty", "trackCount": 0},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"result": PLAYLISTS}, request=request)

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        result = await api.get_playlists("12345")
    finally:
        await api.close()

    assert result == PLAYLISTS


@pytest.mark.asyncio
async def test_get_playlists_empty_returns_empty_list() -> None:
    api = YandexAPI(
        "token",
        client=httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(200, json={"result": {}}, request=req)
            )
        ),
    )
    try:
        assert await api.get_playlists("12345") == []
    finally:
        await api.close()


@pytest.mark.asyncio
async def test_get_playlist_returns_with_tracks() -> None:
    PLAYLIST = {
        "id": "pl1",
        "title": "My Playlist",
        "coverUri": "av/10994716/cover",
        "trackCount": 2,
        "tracks": [TRACK1, TRACK2],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"result": PLAYLIST}, request=request)

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        result = await api.get_playlist("pl1")
    finally:
        await api.close()

    assert result == PLAYLIST
    assert result["tracks"][0]["id"] == "1"


@pytest.mark.asyncio
async def test_get_playlist_uses_users_playlist_endpoint() -> None:
    PLAYLIST = {"kind": 7, "title": "My Playlist", "tracks": []}
    captured: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request.url.path)
        return httpx.Response(200, json={"result": PLAYLIST}, request=request)

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        result = await api.get_playlist("12345:7")
    finally:
        await api.close()

    assert result == PLAYLIST
    assert captured == ["/users/12345/playlists/7"]


@pytest.mark.asyncio
async def test_get_playlist_kind_only_resolves_account_uid() -> None:
    PLAYLIST = {"kind": 7, "title": "My Playlist", "tracks": []}
    captured: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request.url.path)
        if request.url.path == "/account/status":
            return httpx.Response(
                200,
                json={"result": {"account": {"uid": 12345}}},
                request=request,
            )
        return httpx.Response(200, json={"result": PLAYLIST}, request=request)

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        result = await api.get_playlist("7")
    finally:
        await api.close()

    assert result == PLAYLIST
    assert captured == ["/account/status", "/users/12345/playlists/7"]


@pytest.mark.asyncio
async def test_get_playlist_404_returns_none() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            404, json={"error": {"message": "not found", "code": 404}}, request=request
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        assert await api.get_playlist("missing") is None
    finally:
        await api.close()


@pytest.mark.asyncio
async def test_get_playlist_cover_url() -> None:
    api = YandexAPI("token", client=httpx.AsyncClient())
    try:
        assert api._cover_url("av/10994716/cover") == (
            "https://avatars.yandex.net/get-music-cover/av/10994716/cover/1000x1000"
        )
    finally:
        await api.close()


@pytest.mark.asyncio
async def test_get_lyrics_plain() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"result": {"text": "Hello\nWorld"}},
            request=request,
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        result = await api.get_lyrics("1")
    finally:
        await api.close()

    assert result is not None
    assert result.plain is True
    assert result.lines == [LyricsLine(text="Hello\nWorld")]


@pytest.mark.asyncio
async def test_get_lyrics_synced() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "result": {
                    "lines": [
                        {"text": "First line", "startTimeMs": 0},
                        {"text": "Second line", "startTimeMs": 5000},
                    ]
                }
            },
            request=request,
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        result = await api.get_lyrics("1")
    finally:
        await api.close()

    assert result is not None
    assert result.plain is False
    assert result.lines == [
        LyricsLine(text="First line", start_ms=0),
        LyricsLine(text="Second line", start_ms=5000),
    ]


@pytest.mark.asyncio
async def test_get_lyrics_404_returns_none() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            404, json={"error": {"message": "not found", "code": 404}}, request=request
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        assert await api.get_lyrics("missing") is None
    finally:
        await api.close()


@pytest.mark.asyncio
async def test_get_lyrics_403_returns_none() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            403,
            json={"error": {"message": "premium only", "code": 403}},
            request=request,
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        assert await api.get_lyrics("paid") is None
    finally:
        await api.close()


@pytest.mark.asyncio
async def test_get_lyrics_empty_returns_none() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"result": {}}, request=request)

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        assert await api.get_lyrics("empty") is None
    finally:
        await api.close()
