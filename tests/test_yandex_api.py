"""Тесты YandexAPI (httpx.MockTransport, без живых вызовов)."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock
from urllib.parse import parse_qs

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
