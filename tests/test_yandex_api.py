"""Тесты YandexAPI (httpx.MockTransport, без живых вызовов)."""

from __future__ import annotations

import asyncio
import base64
import email.utils
import hashlib
import hmac
import logging
import time
from typing import Any
from unittest.mock import MagicMock
from urllib.parse import parse_qs

import httpx
import pytest

import subshim_provider_yandex.api as api_module
from subshim_provider_yandex.api import LyricsLine, YandexAPI, YandexAPIError
from subshim_provider_yandex.api import _positive_int


@pytest.fixture(autouse=True)
def recorded_sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Replace retry sleeps with an in-memory recorder for every test."""
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr(api_module, "_sleep", fake_sleep)
    return sleeps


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
async def test_search_track_type_forwards_page_and_limit() -> None:
    captured: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(
            (request.url.params.get("type", ""), request.url.params.get("page", ""))
        )
        return httpx.Response(
            200,
            json={"result": {"tracks": {"items": [TRACK1], "total": 1}}},
            request=request,
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        items = await api.search("Queen", type_="track", page=3, limit=5)
    finally:
        await api.close()

    assert captured == [("track", "3")]
    assert items == [TRACK1]


@pytest.mark.asyncio
async def test_search_artist_and_album_types_return_sections() -> None:
    ARTIST = {"id": "a1", "name": "Artist One"}
    ALBUM = {"id": "al1", "title": "Album One", "year": 2020}

    def handler(request: httpx.Request) -> httpx.Response:
        type_ = request.url.params.get("type", "")
        section = {"track": "tracks", "artist": "artists", "album": "albums"}[type_]
        return httpx.Response(
            200,
            json={"result": {section: {"items": [{"id": "x", "name": type_}]}}},
            request=request,
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        artists = await api.search("Q", type_="artist", page=1, limit=10)
        albums = await api.search("Q", type_="album", page=2, limit=10)
    finally:
        await api.close()

    assert artists == [{"id": "x", "name": "artist"}]
    assert albums == [{"id": "x", "name": "album"}]


@pytest.mark.asyncio
async def test_search_non_dict_result_returns_empty() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"result": []}, request=request)

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        assert await api.search("Q", type_="track") == []
    finally:
        await api.close()


@pytest.mark.asyncio
async def test_search_limit_slices_items() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"result": {"tracks": {"items": [TRACK1, TRACK2]}}},
            request=request,
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        items = await api.search("Q", type_="track", page=0, limit=1)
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
async def test_get_liked_tracks_library_shape() -> None:
    captured: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append((request.method, request.url.path))
        return httpx.Response(
            200,
            json={
                "result": {
                    "library": {
                        "uid": 12345,
                        "revision": 7,
                        "tracks": [
                            {
                                "id": "1",
                                "albumId": "al1",
                                "timestamp": "2026-01-01T00:00:00+00:00",
                            },
                            {"id": "2", "albumId": "", "timestamp": "2026-01-02"},
                            {"id": 3, "albumId": 10, "timestamp": "2026-01-03"},
                        ],
                    }
                }
            },
            request=request,
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        tracks = await api.get_liked_tracks("12345")
    finally:
        await api.close()

    assert tracks == ["1:al1", "2", "3:10"]
    assert captured == [("GET", "/users/12345/likes/tracks")]


@pytest.mark.asyncio
async def test_get_liked_tracks_legacy_list_shape() -> None:
    transport = _make_transport({"result": ["1", "3"]})
    api = YandexAPI("token", client=httpx.AsyncClient(transport=transport))
    try:
        assert await api.get_liked_tracks("12345") == ["1", "3"]
    finally:
        await api.close()


@pytest.mark.asyncio
async def test_get_liked_tracks_legacy_tracks_shape() -> None:
    transport = _make_transport(
        {"result": {"tracks": [{"id": "1", "albumId": "al1"}, "3"]}}
    )
    api = YandexAPI("token", client=httpx.AsyncClient(transport=transport))
    try:
        assert await api.get_liked_tracks("12345") == ["1:al1", "3"]
    finally:
        await api.close()


@pytest.mark.asyncio
async def test_get_liked_tracks_404_returns_empty() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            404, json={"error": {"message": "not found", "code": 404}}, request=request
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        assert await api.get_liked_tracks("12345") == []
    finally:
        await api.close()


@pytest.mark.asyncio
async def test_get_liked_tracks_401_raises() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            json={"error": {"message": "unauthorized", "code": 401}},
            request=request,
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        with pytest.raises(YandexAPIError) as exc_info:
            await api.get_liked_tracks("12345")
    finally:
        await api.close()

    assert exc_info.value.code == 401


@pytest.mark.asyncio
async def test_star_tracks_posts_form_to_add_multiple() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"result": {"revision": 2}}, request=request)

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        await api.star_tracks("12345", ["1", "2:al2"])
    finally:
        await api.close()

    assert len(captured) == 1
    request = captured[0]
    assert request.method == "POST"
    assert request.url.path == "/users/12345/likes/tracks/add-multiple"
    assert request.headers["content-type"].startswith(
        "application/x-www-form-urlencoded"
    )
    assert parse_qs(request.content.decode()) == {"track-ids": ["1,2:al2"]}


@pytest.mark.asyncio
async def test_unstar_tracks_posts_form_to_remove() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"result": {"revision": 3}}, request=request)

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        await api.unstar_tracks("12345", ["1"])
    finally:
        await api.close()

    assert len(captured) == 1
    request = captured[0]
    assert request.method == "POST"
    assert request.url.path == "/users/12345/likes/tracks/remove"
    assert request.headers["content-type"].startswith(
        "application/x-www-form-urlencoded"
    )
    assert parse_qs(request.content.decode()) == {"track-ids": ["1"]}


@pytest.mark.asyncio
async def test_like_writes_empty_track_ids_is_noop() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"result": {}}, request=request)

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        await api.star_tracks("12345", [])
        await api.unstar_tracks("12345", [])
    finally:
        await api.close()

    assert captured == []


@pytest.mark.asyncio
async def test_like_writes_batch_over_limit() -> None:
    captured: list[httpx.Request] = []
    track_ids = [str(index) for index in range(1, 121)]

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200, json={"result": {"revision": len(captured)}}, request=request
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        await api.star_tracks("12345", track_ids)
        await api.unstar_tracks("12345", track_ids)
    finally:
        await api.close()

    assert [request.url.path for request in captured] == [
        "/users/12345/likes/tracks/add-multiple",
        "/users/12345/likes/tracks/add-multiple",
        "/users/12345/likes/tracks/add-multiple",
        "/users/12345/likes/tracks/remove",
        "/users/12345/likes/tracks/remove",
        "/users/12345/likes/tracks/remove",
    ]
    assert all(request.method == "POST" for request in captured)
    for request in captured:
        ids = parse_qs(request.content.decode())["track-ids"][0].split(",")
        assert len(ids) <= 50
    assert [
        len(parse_qs(request.content.decode())["track-ids"][0].split(","))
        for request in captured[:3]
    ] == [50, 50, 20]


@pytest.mark.asyncio
async def test_star_tracks_404_is_noop() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            404, json={"error": {"message": "not found", "code": 404}}, request=request
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        await api.star_tracks("12345", ["999"])
        await api.unstar_tracks("12345", ["999"])
    finally:
        await api.close()


@pytest.mark.asyncio
async def test_star_tracks_401_raises() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            json={"error": {"message": "unauthorized", "code": 401}},
            request=request,
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        with pytest.raises(YandexAPIError) as exc_info:
            await api.star_tracks("12345", ["1"])
    finally:
        await api.close()

    assert exc_info.value.code == 401


@pytest.mark.asyncio
async def test_get_tracks_batches_over_limit() -> None:
    captured: list[httpx.Request] = []
    track_ids = [str(index) for index in range(1, 121)]

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        wanted = [
            part.split(":", 1)[0]
            for part in request.url.params.get("track-ids", "").split(",")
            if part
        ]
        return httpx.Response(
            200,
            json={
                "result": [
                    {
                        "id": track_id,
                        "title": f"Track {track_id}",
                        "artists": [{"id": "a1", "name": "Artist"}],
                        "albums": [],
                    }
                    for track_id in wanted
                ]
            },
            request=request,
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        tracks = await api.get_tracks(track_ids)
    finally:
        await api.close()

    assert [track["id"] for track in tracks] == track_ids
    assert len(captured) == 3
    assert [
        len(request.url.params["track-ids"].split(",")) for request in captured
    ] == [50, 50, 20]
    assert all(request.method == "GET" for request in captured)
    assert all(request.url.path == "/tracks" for request in captured)


@pytest.mark.asyncio
async def test_get_tracks_empty_is_noop() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"result": []}, request=request)

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        assert await api.get_tracks([]) == []
    finally:
        await api.close()

    assert captured == []


@pytest.mark.asyncio
async def test_get_tracks_batch_404_falls_back_to_individual_ids() -> None:
    captured: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        track_ids = request.url.params.get("track-ids", "")
        captured.append(track_ids)
        if "," in track_ids:
            return httpx.Response(
                404,
                json={"error": {"message": "not found", "code": 404}},
                request=request,
            )
        if track_ids == "1":
            return httpx.Response(200, json={"result": [TRACK1]}, request=request)
        return httpx.Response(
            404, json={"error": {"message": "not found", "code": 404}}, request=request
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        tracks = await api.get_tracks(["1", "999"])
    finally:
        await api.close()

    assert tracks == [TRACK1]
    assert captured == ["1,999", "1", "999"]


@pytest.mark.asyncio
async def test_get_tracks_single_404_returns_empty() -> None:
    captured: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request.url.params.get("track-ids", ""))
        return httpx.Response(
            404, json={"error": {"message": "not found", "code": 404}}, request=request
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        assert await api.get_tracks(["999"]) == []
    finally:
        await api.close()

    assert captured == ["999"]


@pytest.mark.asyncio
async def test_get_tracks_skips_missing_ids() -> None:
    transport = _make_transport({"result": [TRACK1]})
    api = YandexAPI("token", client=httpx.AsyncClient(transport=transport))
    try:
        tracks = await api.get_tracks(["1", "999"])
    finally:
        await api.close()

    assert tracks == [TRACK1]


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


# --- Item 1: real /search response shapes -----------------------------------


@pytest.mark.asyncio
async def test_search_tracks_real_results_shape_and_limit() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["type"] == "track"
        return httpx.Response(
            200,
            json={
                "result": {
                    "tracks": {"total": 2, "perPage": 10, "results": [TRACK1, TRACK2]}
                }
            },
            request=request,
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        items = await api.search_tracks("Queen", limit=1)
    finally:
        await api.close()

    assert items == [TRACK1]


@pytest.mark.asyncio
async def test_search_real_results_shape_all_types() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        type_ = request.url.params["type"]
        return httpx.Response(
            200,
            json={
                "result": {
                    f"{type_}s": {
                        "results": [{"id": f"{type_}-1"}],
                        "total": 1,
                    }
                }
            },
            request=request,
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        tracks = await api.search("Q", type_="track")
        artists = await api.search("Q", type_="artist")
        albums = await api.search("Q", type_="album")
    finally:
        await api.close()

    assert tracks == [{"id": "track-1"}]
    assert artists == [{"id": "artist-1"}]
    assert albums == [{"id": "album-1"}]


@pytest.mark.asyncio
async def test_search_empty_text_string_result_returns_empty() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"result": "text-is-empty"}, request=request)

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        assert await api.search_tracks("") == []
        assert await api.search("", type_="artist") == []
    finally:
        await api.close()


@pytest.mark.asyncio
async def test_search_section_list_and_empty_section_are_defensive() -> None:
    responses = iter(
        [
            {"result": {"tracks": [TRACK1]}},
            {"result": {"tracks": {}}},
            {"result": {"tracks": {"results": [TRACK1], "items": [TRACK2]}}},
        ]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=next(responses), request=request)

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        assert await api.search_tracks("Q1") == [TRACK1]
        assert await api.search_tracks("Q2") == []
        # Real ``results`` wins over legacy ``items`` when both are present.
        assert await api.search_tracks("Q3") == [TRACK1]
    finally:
        await api.close()


# --- Item 2 + 10: download-info XML / preview shapes -------------------------


DOWNLOAD_INFO_XML = (
    b"<download-info><host>strm.example</host>"
    b"<path>abc/file.mp3</path><ts>1700000000</ts>"
    b"<s>sig-123</s><codec>mp3</codec>"
    b"<bitrate>320</bitrate><fileSize>777</fileSize></download-info>"
)


@pytest.mark.asyncio
async def test_get_download_info_resolves_xml_download_info_url() -> None:
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        if request.url.path == "/tracks/123/download-info":
            return httpx.Response(
                200,
                json={
                    "result": [
                        {
                            "codec": "mp3",
                            "gain": False,
                            "preview": False,
                            "bitrateInKbps": 320,
                            "downloadInfoUrl": "https://dl.example/info.xml",
                        }
                    ]
                },
                request=request,
            )
        if str(request.url) == "https://dl.example/info.xml":
            return httpx.Response(200, content=DOWNLOAD_INFO_XML, request=request)
        return httpx.Response(404, request=request)

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        info = await api.get_download_info("123")
    finally:
        await api.close()

    assert len(info) == 1
    assert info[0]["directLink"] == (
        "https://strm.example/get-mp3/sig-123/1700000000/abc/file.mp3?trackId=123"
    )
    assert info[0]["codec"] == "mp3"
    assert info[0]["bitrateInKbps"] == 320
    assert info[0]["fileSize"] == 777
    assert requests == [
        "https://api.music.yandex.net/tracks/123/download-info",
        "https://dl.example/info.xml",
    ]


@pytest.mark.asyncio
async def test_get_download_info_merges_xml_fields_for_multi_entry() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/tracks/7/download-info":
            return httpx.Response(
                200,
                json={
                    "result": [
                        {
                            "preview": False,
                            "downloadInfoUrl": "https://dl.example/info.xml",
                        },
                        {
                            "codec": "flac",
                            "bitrateInKbps": 1411,
                            "directLink": "https://cdn.example/f.flac",
                        },
                    ]
                },
                request=request,
            )
        return httpx.Response(200, content=DOWNLOAD_INFO_XML, request=request)

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        info = await api.get_download_info("7")
    finally:
        await api.close()

    assert info[0]["codec"] == "mp3"
    assert info[0]["bitrateInKbps"] == 320
    assert info[0]["fileSize"] == 777
    assert info[0]["directLink"] == (
        "https://strm.example/get-mp3/sig-123/1700000000/abc/file.mp3?trackId=7"
    )
    assert info[1]["directLink"] == "https://cdn.example/f.flac"


@pytest.mark.asyncio
@pytest.mark.parametrize("single_dict", [True, False], ids=["dict", "list"])
async def test_get_download_info_flags_limited_preview_entry(
    single_dict: bool,
) -> None:
    entry = {
        "codec": "mp3",
        "bitrate": None,
        "preview": False,
        "downloadInfoUrl": "https://dl.example/info.xml",
    }
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        return httpx.Response(
            200,
            json={"result": entry if single_dict else [entry]},
            request=request,
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        info = await api.get_download_info("1")
    finally:
        await api.close()

    assert len(info) == 1
    assert info[0]["preview"] is True
    # Preview-only entries are flagged without fetching the XML direct link.
    assert requests == ["https://api.music.yandex.net/tracks/1/download-info"]


@pytest.mark.asyncio
async def test_get_download_info_preview_true_entry_multi_list() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "result": [
                    {
                        "codec": "mp3",
                        "preview": True,
                        "bitrateInKbps": 128,
                        "downloadInfoUrl": "https://dl.example/p.xml",
                    },
                    {
                        "codec": "mp3",
                        "preview": False,
                        "bitrateInKbps": 320,
                        "directLink": "https://cdn.example/f.mp3",
                    },
                ]
            },
            request=request,
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        info = await api.get_download_info("1")
    finally:
        await api.close()

    assert info[0]["preview"] is True
    assert "directLink" not in info[0]
    assert info[1]["directLink"] == "https://cdn.example/f.mp3"


@pytest.mark.asyncio
async def test_get_download_info_handles_dict_wrapper_and_snake_url() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/tracks/1/download-info":
            return httpx.Response(
                200,
                json={
                    "result": {
                        "items": [
                            {
                                "codec": "mp3",
                                "bitrateInKbps": 128,
                                "download_info_url": "https://dl.example/info.xml",
                            }
                        ]
                    }
                },
                request=request,
            )
        return httpx.Response(200, content=DOWNLOAD_INFO_XML, request=request)

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        info = await api.get_download_info("1")
    finally:
        await api.close()

    assert info[0]["directLink"] == (
        "https://strm.example/get-mp3/sig-123/1700000000/abc/file.mp3?trackId=1"
    )


@pytest.mark.asyncio
async def test_get_download_info_empty_result_returns_empty() -> None:
    api = YandexAPI(
        "token",
        client=httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(200, json={"result": {}}, request=req)
            )
        ),
    )
    try:
        assert await api.get_download_info("1") == []
    finally:
        await api.close()


@pytest.mark.asyncio
async def test_get_download_info_xml_error_and_malformed_xml_raise() -> None:
    bodies = iter(
        [
            httpx.Response(410, content=b"gone"),
            httpx.Response(200, content=b"not xml"),
            httpx.Response(
                200, content=b"<download-info><host>h</host></download-info>"
            ),
            httpx.Response(200, content=b""),
        ]
    )
    call = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call
        call += 1
        if request.url.path == "/tracks/1/download-info":
            return httpx.Response(
                200,
                json={
                    "result": [
                        {
                            "codec": "mp3",
                            "bitrateInKbps": 320,
                            "downloadInfoUrl": "https://dl.example/info.xml",
                        },
                        {
                            "codec": "mp3",
                            "bitrateInKbps": 128,
                            "directLink": "https://cdn.example/f.mp3",
                        },
                    ]
                },
                request=request,
            )
        return next(bodies)

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        with pytest.raises(YandexAPIError) as exc_410:
            await api.get_download_info("1")
        assert exc_410.value.code == 410

        with pytest.raises(YandexAPIError, match="Invalid download-info XML"):
            await api.get_download_info("1")

        with pytest.raises(YandexAPIError, match="missing path, s, ts"):
            await api.get_download_info("1")

        with pytest.raises(YandexAPIError, match="empty body"):
            await api.get_download_info("1")
    finally:
        await api.close()

    assert call == 8


# --- Item 3 + 5: cover URL normalization ------------------------------------


def test_cover_url_normalizes_avatar_placeholder_and_scheme() -> None:
    api = YandexAPI("token", client=MagicMock())

    assert (
        api._cover_url("avatars.yandex.net/get-music-content/123/%%", size="200x200")
        == "https://avatars.yandex.net/get-music-content/123/200x200"
    )
    assert (
        api._cover_url(
            "https://avatars.yandex.net/get-music-content/123/%%", size="320x320"
        )
        == "https://avatars.yandex.net/get-music-content/123/320x320"
    )
    assert (
        api._cover_url("//avatars.yandex.net/get-music-content/123/%%", size="120x120")
        == "https://avatars.yandex.net/get-music-content/123/120x120"
    )
    assert (
        api._cover_url(
            "yandex:cover:avatars.yandex.net/get-music-content/123/%%", size="50x50"
        )
        == "https://avatars.yandex.net/get-music-content/123/50x50"
    )
    assert api._cover_url("https://cdn.example/cover.jpg") == (
        "https://cdn.example/cover.jpg"
    )
    assert api._cover_url("") == ""


@pytest.mark.asyncio
async def test_get_cover_fetches_normalized_cover_url() -> None:
    captured: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(str(request.url))
        return httpx.Response(200, content=b"cover-bytes", request=request)

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        data = await api.get_cover(
            "yandex:cover:avatars.yandex.net/get-music-content/123/%%",
            size="400x400",
        )
    finally:
        await api.close()

    assert data == b"cover-bytes"
    assert captured == ["https://avatars.yandex.net/get-music-content/123/400x400"]


@pytest.mark.asyncio
async def test_get_cover_empty_and_404_raise_api_error() -> None:
    api = YandexAPI(
        "token",
        client=httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(404, content=b"", request=req)
            )
        ),
    )
    try:
        with pytest.raises(YandexAPIError) as empty_exc:
            await api.get_cover("")
        assert empty_exc.value.code == 404
        with pytest.raises(YandexAPIError) as missing_exc:
            await api.get_cover("avatars.yandex.net/missing/%%")
        assert missing_exc.value.code == 404
    finally:
        await api.close()


# --- Item 8: /artists/{id} and direct-albums --------------------------------


@pytest.mark.asyncio
async def test_get_artist_returns_result_artist() -> None:
    captured: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request.url.path)
        return httpx.Response(
            200,
            json={
                "result": {
                    "artist": {
                        "id": "41075",
                        "name": "КИНО",
                        "counts": {"directAlbums": 18, "alsoAlbums": 5, "tracks": 146},
                    }
                }
            },
            request=request,
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        artist = await api.get_artist("41075")
    finally:
        await api.close()

    assert artist is not None
    assert artist["name"] == "КИНО"
    assert captured == ["/artists/41075"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "body"),
    [
        pytest.param(404, {"error": {"message": "not found", "code": 404}}, id="404"),
        pytest.param(200, {"result": {}}, id="empty-result"),
        pytest.param(200, {"result": {"artist": None}}, id="none-artist"),
        pytest.param(200, {"result": {"artist": "bad"}}, id="bad-artist"),
    ],
)
async def test_get_artist_missing_returns_none(
    status: int, body: dict[str, Any]
) -> None:
    api = YandexAPI(
        "token",
        client=httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(status, json=body, request=req)
            )
        ),
    )
    try:
        assert await api.get_artist("999") is None
    finally:
        await api.close()


@pytest.mark.asyncio
async def test_get_artist_direct_albums_forwards_page_params() -> None:
    captured: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(dict(request.url.params))
        return httpx.Response(
            200,
            json={"result": {"albums": [{"id": 1}, "skip", {"id": 2}]}},
            request=request,
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        albums = await api.get_artist_direct_albums("41075", page=2, page_size=50)
        defaults = await api.get_artist_direct_albums("41075")
    finally:
        await api.close()

    assert albums == [{"id": 1}, {"id": 2}]
    assert defaults == [{"id": 1}, {"id": 2}]
    assert captured == [
        {"page": "2", "page-size": "50"},
        {"page": "0", "page-size": "100"},
    ]


@pytest.mark.asyncio
async def test_get_artist_direct_albums_404_and_non_dict_return_empty() -> None:
    responses = iter(
        [
            httpx.Response(404, json={"error": {"code": 404}}),
            httpx.Response(200, json={"result": []}),
        ]
    )
    api = YandexAPI(
        "token",
        client=httpx.AsyncClient(
            transport=httpx.MockTransport(lambda req: next(responses))
        ),
    )
    try:
        assert await api.get_artist_direct_albums("1") == []
        assert await api.get_artist_direct_albums("1") == []
    finally:
        await api.close()


# --- Item 9: retries, backoff, safe error logging ---------------------------


@pytest.mark.asyncio
async def test_request_retries_429_and_5xx_with_backoff(
    recorded_sleeps: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(api_module._system_random, "uniform", lambda *a, **k: 0.0)
    responses = iter(
        [
            httpx.Response(429, json={"error": {"code": 429}}),
            httpx.Response(500, json={"error": {"code": 500}}),
            httpx.Response(200, json={"result": {"ok": True}}),
        ]
    )
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        response = next(responses)
        response.request = request
        return response

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        data = await api._request("/search", params={"text": "Queen"})
    finally:
        await api.close()

    assert data == {"result": {"ok": True}}
    assert len(calls) == 3
    assert recorded_sleeps == [0.5, 1.0]


@pytest.mark.asyncio
async def test_request_honors_retry_after_and_caps(
    recorded_sleeps: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(api_module._system_random, "uniform", lambda *a, **k: 0.0)
    responses = iter(
        [
            httpx.Response(429, headers={"Retry-After": "2"}),
            httpx.Response(429, headers={"Retry-After": "999"}),
            httpx.Response(429, headers={"Retry-After": "not-a-number"}),
            httpx.Response(200, json={"result": {}}),
        ]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        response = next(responses)
        response.request = request
        return response

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        assert await api._request("/search") == {"result": {}}
    finally:
        await api.close()

    assert recorded_sleeps == [2.0, 30.0, 2.0]


@pytest.mark.asyncio
async def test_request_retries_exhausted_logs_params_and_raises(
    caplog: pytest.LogCaptureFixture,
    recorded_sleeps: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(api_module._system_random, "uniform", lambda *a, **k: 0.0)
    calls = 0
    caplog.set_level(logging.WARNING, logger="subshim_provider_yandex.api")

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(503, json={"error": {"code": 503}}, request=request)

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    caplog.set_level(logging.WARNING, logger="subshim_provider_yandex.api")
    try:
        with pytest.raises(YandexAPIError) as exc:
            await api.search_tracks("Queen")
    finally:
        await api.close()

    assert exc.value.code == 503
    assert "params={'text': 'Queen'" in str(exc.value)
    assert calls == 4
    assert recorded_sleeps == [0.5, 1.0, 2.0]
    assert "retries exhausted" in caplog.text
    assert "'text': 'Queen'" in caplog.text


@pytest.mark.asyncio
async def test_request_400_logs_params_without_leaking_token(
    caplog: pytest.LogCaptureFixture, recorded_sleeps: list[float]
) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(400, json={"error": {"code": 400}}, request=request)

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    caplog.set_level(logging.WARNING, logger="subshim_provider_yandex.api")
    try:
        with pytest.raises(YandexAPIError) as exc:
            await api._request(
                "/search", params={"text": "Queen", "token": "secret-token"}
            )
    finally:
        await api.close()

    message = str(exc.value)
    assert exc.value.code == 400
    assert "params={'text': 'Queen', 'token': '***'}" in message
    assert "secret-token" not in message
    assert "secret-token" not in caplog.text
    assert "'text': 'Queen'" in caplog.text
    assert calls == 1
    assert recorded_sleeps == []


@pytest.mark.asyncio
async def test_request_payload_error_logs_params(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"error": {"code": 400, "message": "bad request"}},
            request=request,
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    caplog.set_level(logging.WARNING, logger="subshim_provider_yandex.api")
    try:
        with pytest.raises(YandexAPIError, match="bad request") as exc:
            await api._request("/search", params={"text": "Queen"})
    finally:
        await api.close()

    assert exc.value.code == 400
    assert "params={'text': 'Queen'}" in str(exc.value)
    assert "'text': 'Queen'" in caplog.text


# --- Y-3: 429/rate-limit hardening -----------------------------------------


def _fixed_jitter(monkeypatch: pytest.MonkeyPatch, value: float) -> None:
    """Force jitter to add exactly ``value`` seconds to each backoff delay."""
    monkeypatch.setattr(api_module._system_random, "uniform", lambda *a, **k: value)


@pytest.mark.asyncio
async def test_request_429_retries_with_jitter_then_success(
    recorded_sleeps: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fixed_jitter(monkeypatch, 0.1)
    responses = iter(
        [
            httpx.Response(429, json={"error": {"code": 429}}),
            httpx.Response(200, json={"result": {"ok": True}}),
        ]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        response = next(responses)
        response.request = request
        return response

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        data = await api._request("/search", params={"text": "Queen"})
    finally:
        await api.close()

    assert data == {"result": {"ok": True}}
    # Exponential base 0.5 s plus 0.1 s jitter.
    assert recorded_sleeps == [0.6]


@pytest.mark.asyncio
async def test_request_429_honors_http_date_retry_after(
    recorded_sleeps: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixed_now = 1000.0
    monkeypatch.setattr(api_module.time, "time", lambda: fixed_now)
    header = email.utils.formatdate(fixed_now + 5, usegmt=True)
    responses = iter(
        [
            httpx.Response(429, headers={"Retry-After": header}),
            httpx.Response(200, json={"result": {}}),
        ]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        response = next(responses)
        response.request = request
        return response

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        assert await api._request("/search") == {"result": {}}
    finally:
        await api.close()

    # Retry-After is an HTTP-date 5 seconds in the future.
    assert recorded_sleeps == [5.0]


@pytest.mark.asyncio
async def test_request_429_exhausted_surfaces_error(
    recorded_sleeps: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fixed_jitter(monkeypatch, 0.0)
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(429, json={"error": {"code": 429}}, request=request)

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        with pytest.raises(YandexAPIError) as exc:
            await api.search_tracks("Queen")
    finally:
        await api.close()

    assert exc.value.code == 429
    assert calls == api_module.MAX_RETRIES + 1
    assert recorded_sleeps == [0.5, 1.0, 2.0]


# --- Y1: 403 retry on /download-info + nested downloadInfo -------------------


@pytest.mark.asyncio
async def test_request_retries_403_on_download_info_then_succeeds(
    recorded_sleeps: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(api_module._system_random, "uniform", lambda *a, **k: 0.0)
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(403, json={"error": {"code": 403}}, request=request)
        return httpx.Response(200, json={"result": {"ok": True}}, request=request)

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        data = await api._request("/tracks/1/download-info")
    finally:
        await api.close()

    assert data == {"result": {"ok": True}}
    assert calls == 2
    assert recorded_sleeps == [0.5]


@pytest.mark.asyncio
async def test_request_403_on_non_download_info_is_not_retried(
    recorded_sleeps: list[float],
) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(403, json={"error": {"code": 403}}, request=request)

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        with pytest.raises(YandexAPIError) as exc:
            await api._request("/tracks/1")
    finally:
        await api.close()

    assert exc.value.code == 403
    assert calls == 1
    assert recorded_sleeps == []


@pytest.mark.asyncio
async def test_get_file_info_unwraps_download_info_wrapper() -> None:
    """A {'downloadInfo': {...}} wrapper is unwrapped before reading url/codec/bitrate/transport."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["quality"] == "lossless"
        assert request.url.params["codecs"] == "flac,mp3"
        return httpx.Response(
            200,
            json={
                "result": {
                    "downloadInfo": {
                        "url": "https://strm.example/get-mp3/sig/ts/file.mp3?trackId=1",
                        "quality": "mp3",
                        "codec": "mp3",
                        "bitrate": 320,
                        "transport": "raw",
                    }
                }
            },
            request=request,
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        info = await api.get_file_info("1", "lossless", ["flac", "mp3"])
    finally:
        await api.close()

    assert info is not None
    assert info["url"] == "https://strm.example/get-mp3/sig/ts/file.mp3?trackId=1"
    assert info["codec"] == "mp3"
    assert info["bitrate"] == 320
    assert info["transport"] == "raw"


@pytest.mark.asyncio
async def test_get_file_info_top_level_url_still_works() -> None:
    """Non-wrapped (top-level) result keeps working."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "result": {
                    "url": "https://strm.example/file.mp3?trackId=1",
                    "quality": "mp3",
                    "codec": "mp3",
                    "bitrate": 320,
                    "transport": "raw",
                }
            },
            request=request,
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        info = await api.get_file_info("1", "lossless", ["flac", "mp3"])
    finally:
        await api.close()

    assert info is not None
    assert info["url"] == "https://strm.example/file.mp3?trackId=1"
    assert info["codec"] == "mp3"
    assert info["bitrate"] == 320
    assert info["transport"] == "raw"


@pytest.mark.asyncio
async def test_request_retries_403_on_download_info_exhausted(
    recorded_sleeps: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(api_module._system_random, "uniform", lambda *a, **k: 0.0)
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(403, json={"error": {"code": 403}}, request=request)

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        with pytest.raises(YandexAPIError) as exc:
            await api._request("/tracks/1/download-info")
    finally:
        await api.close()

    assert exc.value.code == 403
    assert calls == api_module.MAX_RETRIES + 1
    assert recorded_sleeps == [0.5, 1.0, 2.0]


@pytest.mark.asyncio
async def test_request_429_on_download_info_still_retries(
    recorded_sleeps: list[float],
) -> None:
    """429 on /download-info retries like before (unchanged behaviour)."""
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, json={"error": {"code": 429}}, request=request)
        return httpx.Response(200, json={"result": {"ok": True}}, request=request)

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        data = await api._request("/tracks/1/download-info")
    finally:
        await api.close()

    assert data == {"result": {"ok": True}}
    assert calls == 2


# --- End Y1 ---


@pytest.mark.asyncio
async def test_search_cache_hit_performs_no_second_request() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json={"result": {"tracks": {"items": [TRACK1]}}},
            request=request,
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        assert await api.search_tracks("Queen", limit=5) == [TRACK1]
        assert await api.search_tracks("Queen", limit=5) == [TRACK1]  # cache hit
    finally:
        await api.close()

    assert calls == 1


@pytest.mark.asyncio
async def test_search_cache_different_query_makes_another_request() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json={"result": {"tracks": {"items": [TRACK1]}}},
            request=request,
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        assert await api.search_tracks("Queen", limit=5) == [TRACK1]
        assert await api.search_tracks("Beatles", limit=5) == [TRACK1]  # cache miss
    finally:
        await api.close()

    assert calls == 2


@pytest.mark.asyncio
async def test_search_cache_expires_after_ttl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(api_module, "SEARCH_CACHE_TTL_SECONDS", 10.0)
    ticks = [1000.0]
    monkeypatch.setattr(api_module.time, "monotonic", lambda: ticks[0])

    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json={"result": {"tracks": {"items": [TRACK1]}}},
            request=request,
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        assert await api.search_tracks("Queen", limit=5) == [TRACK1]
        assert calls == 1
        ticks[0] = 1005.0  # within TTL
        assert await api.search_tracks("Queen", limit=5) == [TRACK1]
        assert calls == 1  # cache hit
        ticks[0] = 1011.0  # past TTL
        assert await api.search_tracks("Queen", limit=5) == [TRACK1]
        assert calls == 2  # expired, refetched
    finally:
        await api.close()


@pytest.mark.asyncio
async def test_request_concurrency_is_bounded() -> None:
    in_flight = 0
    max_in_flight = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal in_flight, max_in_flight
        in_flight += 1
        max_in_flight = max(max_in_flight, in_flight)
        await asyncio.sleep(0.01)
        in_flight -= 1
        return httpx.Response(
            200,
            json={"result": {"tracks": {"items": []}}},
            request=request,
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        await asyncio.gather(*[api.search_tracks(f"q{i}", limit=5) for i in range(20)])
    finally:
        await api.close()

    assert max_in_flight <= api_module.MAX_CONCURRENT_REQUESTS


@pytest.mark.asyncio
async def test_request_204_and_non_dict_payload() -> None:
    responses = iter(
        [
            httpx.Response(204),
            httpx.Response(200, json=[1, 2, 3]),
        ]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        response = next(responses)
        response.request = request
        return response

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        assert await api._request("/search") == {}
        with pytest.raises(YandexAPIError, match="expected object"):
            await api._request("/search")
    finally:
        await api.close()


@pytest.mark.asyncio
async def test_request_sends_auth_and_client_headers_on_regular_call() -> None:
    """Regular (non-get_file_info) API calls must carry auth headers even with
    an injected client, since YandexProvider always passes its own client."""
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={"result": {"tracks": {"items": []}}},
            request=request,
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        await api.search_tracks("Queen")
    finally:
        await api.close()

    assert len(captured) == 1
    assert captured[0].headers["Authorization"] == "OAuth token"
    assert captured[0].headers["X-Yandex-Music-Client"] == ("YandexMusicAndroid/6.05.0")


@pytest.mark.parametrize("query", ["", "   ", "\t\n"])
async def test_search_empty_query_returns_empty_no_request(query: str) -> None:
    """Empty/whitespace query must return [] without calling the Yandex API."""
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"result": {}}, request=request)

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        assert await api.search_tracks(query) == []
        assert await api.search(query) == []
    finally:
        await api.close()

    assert calls == []


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (True, None),
        ("12", 12),
        ("not-a-number", None),
        (1.5, None),
        (2.0, 2),
        (None, None),
        (0, None),
        (-1, None),
    ],
)
def test_positive_int(value: Any, expected: int | None) -> None:
    assert _positive_int(value) == expected


def test_search_items_non_dict_data_returns_empty() -> None:
    assert YandexAPI._search_items("bad", "track", 10) == []
    assert YandexAPI._search_items(None, "artist", 10) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "call",
    [
        pytest.param("artist", id="artist"),
        pytest.param("download", id="download-info"),
    ],
)
async def test_artist_and_download_info_non_404_errors_raise(call: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"code": 400}}, request=request)

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        with pytest.raises(YandexAPIError) as exc:
            if call == "artist":
                await api.get_artist("1")
            else:
                await api.get_download_info("1")
        assert exc.value.code == 400
    finally:
        await api.close()


def test_cover_url_legacy_template_with_http_scheme() -> None:
    api = YandexAPI("token", client=MagicMock())
    assert api._cover_url("https://cdn.example/{size}/cover", size="50x50") == (
        "https://cdn.example/50x50/cover"
    )


def _expected_sign(
    ts: int, track_id: str, quality: str, codecs: list[str], transport: str
) -> str:
    message = f"{ts}{track_id}{quality}{''.join(codecs)}{transport}"
    digest = hmac.new(
        api_module._FILE_INFO_SIGN_KEY, message.encode("utf-8"), hashlib.sha256
    ).digest()
    return base64.b64encode(digest).decode("ascii")[:-1]


@pytest.mark.asyncio
async def test_get_file_info_signs_and_returns_url() -> None:
    captured: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(str(request.url))
        params = parse_qs(request.url.query.decode())
        ts = int(params["ts"][0])
        expected = _expected_sign(
            ts,
            params["trackId"][0],
            params["quality"][0],
            params["codecs"][0].split(","),
            params["transports"][0],
        )
        assert params["sign"][0] == expected
        assert request.headers["X-Yandex-Music-Client"] == (api_module._DESKTOP_CLIENT)
        assert request.headers["Authorization"] == "OAuth token"
        return httpx.Response(
            200,
            json={
                "result": {
                    "url": "https://get-file.example/full.mp3",
                    "quality": "MP3_320",
                    "codec": "mp3",
                }
            },
            request=request,
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        info = await api.get_file_info("1", "MP3_320", ["mp3", "mpeg"])
    finally:
        await api.close()

    assert info == {
        "url": "https://get-file.example/full.mp3",
        "quality": "MP3_320",
        "codec": "mp3",
        "bitrate": None,
        "transport": None,
    }
    assert len(captured) == 1
    assert "/get-file-info" in captured[0]


@pytest.mark.asyncio
async def test_get_file_info_retries_on_403() -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            return httpx.Response(403, json={"error": {"code": 403}}, request=request)
        return httpx.Response(
            200,
            json={"result": {"url": "https://get-file.example/full.mp3"}},
            request=request,
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        info = await api.get_file_info("1", "MP3_320", ["mp3"])
    finally:
        await api.close()

    assert info == {
        "url": "https://get-file.example/full.mp3",
        "quality": None,
        "codec": None,
        "bitrate": None,
        "transport": None,
    }
    assert attempts == 3


@pytest.mark.asyncio
async def test_get_file_info_preview_retries_then_returns_none(
    recorded_sleeps: list[float],
) -> None:
    """Превью не считается успехом: бэкофф и повтор, в конце None."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "result": {
                    "url": "https://get-file.example/preview.mp3",
                    "quality": "preview",
                }
            },
            request=request,
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        info = await api.get_file_info("1", "MP3_320", ["mp3"], attempts=3)
    finally:
        await api.close()

    assert info is None
    assert recorded_sleeps == [0.4 * 1, 0.4 * 2, 0.4 * 3]


@pytest.mark.asyncio
async def test_get_file_info_non_200_returns_none() -> None:
    """Не-200 ответ — откат на легаси download-info."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"error": {"code": 404}}, request=request)

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        info = await api.get_file_info("1", "MP3_320", ["mp3"])
    finally:
        await api.close()

    assert info is None


@pytest.mark.asyncio
async def test_get_file_info_200_without_url_returns_none() -> None:
    """200 без url — откат на легаси download-info."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"result": {"quality": "MP3_320"}}, request=request
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        info = await api.get_file_info("1", "MP3_320", ["mp3"])
    finally:
        await api.close()

    assert info is None


@pytest.mark.asyncio
async def test_get_similar_tracks_returns_list() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/tracks/1/similar"
        return httpx.Response(
            200,
            json={
                "result": {
                    "similarTracks": [
                        {"id": "2", "title": "Similar One"},
                        {"id": "3", "title": "Similar Two"},
                    ]
                }
            },
            request=request,
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        tracks = await api.get_similar_tracks("1")
    finally:
        await api.close()

    assert len(tracks) == 2
    assert tracks[0]["id"] == "2"
    assert tracks[1]["id"] == "3"


@pytest.mark.asyncio
async def test_get_similar_tracks_404_returns_empty() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"error": {"code": 404}}, request=request)

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        tracks = await api.get_similar_tracks("1")
    finally:
        await api.close()

    assert tracks == []


@pytest.mark.asyncio
async def test_get_artist_tracks_returns_list() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/artists/a1/tracks"
        params = parse_qs(request.url.query.decode())
        assert params["page"][0] == "0"
        assert params["page-size"][0] == "50"
        return httpx.Response(
            200,
            json={"result": {"tracks": [TRACK1, TRACK2]}},
            request=request,
        )

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        tracks = await api.get_artist_tracks("a1")
    finally:
        await api.close()

    assert len(tracks) == 2
    assert tracks[0]["id"] == "1"
    assert tracks[1]["id"] == "2"


@pytest.mark.asyncio
async def test_get_artist_tracks_404_returns_empty() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"error": {"code": 404}}, request=request)

    api = YandexAPI(
        "token", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        tracks = await api.get_artist_tracks("a1")
    finally:
        await api.close()

    assert tracks == []
