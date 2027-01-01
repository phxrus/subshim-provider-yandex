"""Тесты YandexProvider (MockTransport через YandexAPI client)."""

from __future__ import annotations

import base64
import inspect
import logging
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from subshim.core.models import Lyrics, LyricsLine, Quality
from subshim.core.provider import MusicProvider
from subshim.core.quality import TrackQuality
from subshim_provider_yandex.api import YandexAPI, YandexAPIError
from subshim_provider_yandex.provider import (
    PreviewStreamError,
    ProviderFeature,
    YandexProvider,
)

RAW_TRACKS = [
    {
        "id": "1",
        "title": "Track One",
        "artists": [{"id": "a1", "name": "Artist One"}],
        "albums": [
            {
                "id": "al1",
                "title": "Album One",
                "year": 2020,
                "genre": "Rock",
                "trackPosition": {"volume": 1, "index": 1},
                "coverUri": "av/10994716/63a11b2a.a.2798514-0",
            }
        ],
        "durationMs": 240000,
        "trackPosition": 1,
        "explicit": False,
    },
    {
        "id": "2",
        "title": "Track Two",
        "artists": [{"id": "a2", "name": "Artist Two"}],
        "albums": [],
        "durationMs": 180000,
        "trackPosition": 2,
        "explicit": True,
        "unavailable": True,
    },
    {
        "id": "3",
        "title": "Track Three",
        "artists": [{"id": "a1", "name": "Artist One"}],
        "albums": [
            {
                "id": "al1",
                "title": "Album One",
                "year": 2020,
                "genre": "Rock",
                "trackPosition": {"volume": 1, "index": 3},
                "coverUri": "av/10994716/63a11b2a.a.2798514-0",
            }
        ],
        "durationMs": 200000,
        "trackPosition": 3,
        "explicit": False,
    },
]


def _make_transport(
    json_response: dict[str, Any], status: int = 200
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json=json_response, request=request)

    return httpx.MockTransport(handler)


@pytest.mark.asyncio
async def test_search_filters_unavailable() -> None:
    transport = _make_transport({"result": {"tracks": {"items": RAW_TRACKS}}})
    client = httpx.AsyncClient(transport=transport)
    provider = YandexProvider(
        {"token": "t", "extra": {"include_unavailable": False}},
        api_client=client,
    )
    provider._api = __import__(
        "subshim_provider_yandex.api", fromlist=["YandexAPI"]
    ).YandexAPI("t", client=client)

    try:
        tracks = await provider.search("Queen", limit=20)
    finally:
        await provider.close()

    assert len(tracks) == 2
    assert tracks[0].id == "yandex:1"
    assert tracks[1].id == "yandex:3"
    assert tracks[1].title == "Track Three"
    assert tracks[1].artist == "Artist One"
    assert tracks[1].album == "Album One"
    assert tracks[1].cover_url == "yandex:cover:av/10994716/63a11b2a.a.2798514-0"
    assert tracks[1].explicit is False
    assert tracks[0].title == "Track One"
    assert tracks[0].artist == "Artist One"
    assert tracks[0].album == "Album One"
    assert tracks[0].duration_seconds == 240
    assert tracks[0].track_number == 1
    assert tracks[0].cover_url == "yandex:cover:av/10994716/63a11b2a.a.2798514-0"
    assert tracks[0].explicit is False


@pytest.mark.asyncio
async def test_search_include_unavailable_returns_all() -> None:
    transport = _make_transport({"result": {"tracks": {"items": RAW_TRACKS}}})
    client = httpx.AsyncClient(transport=transport)
    provider = YandexProvider(
        {"token": "t", "extra": {"include_unavailable": True}}, api_client=client
    )
    provider._api = __import__(
        "subshim_provider_yandex.api", fromlist=["YandexAPI"]
    ).YandexAPI("t", client=client)

    try:
        tracks = await provider.search("Queen", limit=20)
    finally:
        await provider.close()

    assert len(tracks) == 3


@pytest.mark.asyncio
async def test_search_all_unique_artists_albums() -> None:
    transport = _make_transport({"result": {"tracks": {"items": RAW_TRACKS[:2]}}})
    client = httpx.AsyncClient(transport=transport)
    provider = YandexProvider(
        {"token": "t", "extra": {"include_unavailable": False}}, api_client=client
    )
    provider._api = __import__(
        "subshim_provider_yandex.api", fromlist=["YandexAPI"]
    ).YandexAPI("t", client=client)

    try:
        result = await provider.search_all(
            "Queen", limit=20, artist_count=10, album_count=10
        )
    finally:
        await provider.close()

    track_ids = {t.id for t in result.tracks}
    assert track_ids == {"yandex:1"}  # track 2 unavailable filtered
    artist_names = {a.name for a in result.artists}
    assert artist_names == {"Artist One"}
    album_ids = {a.id for a in result.albums}
    assert album_ids == {"yandex:al1"}
    assert len(result.tracks) == 1


@pytest.mark.asyncio
async def test_search_page_offsets_forward_to_type_search() -> None:
    captured: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(
            f"{request.url.params.get('type')}:p{request.url.params.get('page')}"
            f":l{request.url.params.get('limit')}"
        )
        return httpx.Response(
            200,
            json={"result": {"tracks": {"items": RAW_TRACKS[:1]}, "total": 1}},
            request=request,
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = YandexProvider(
        {"token": "t", "extra": {"include_unavailable": False}}, api_client=client
    )
    provider._api = __import__(
        "subshim_provider_yandex.api", fromlist=["YandexAPI"]
    ).YandexAPI("t", client=client)

    try:
        result = await provider.search_page(
            "Queen",
            song_count=5,
            song_offset=10,
            artist_count=10,
            artist_offset=0,
            album_count=10,
            album_offset=0,
        )
    finally:
        await provider.close()

    track_ids = {t.id for t in result.tracks}
    assert track_ids == {"yandex:1"}  # track 2 unavailable filtered
    assert "track:p10:l5" in captured


@pytest.mark.asyncio
async def test_search_page_artist_and_album_types() -> None:
    ARTISTS = [
        {"id": "11", "name": "Artist One"},
        {"id": "12", "name": "Artist Two"},
    ]
    ALBUMS = [
        {"id": "al1", "title": "Album One", "year": 2020},
        {"id": "al2", "title": "Album Two", "year": 2021},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        type_ = request.url.params.get("type", "")
        section = {"track": "tracks", "artist": "artists", "album": "albums"}[type_]
        items = {"track": [], "artist": ARTISTS, "album": ALBUMS}[type_]
        return httpx.Response(
            200,
            json={"result": {section: {"items": items}}},
            request=request,
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = YandexProvider(
        {"token": "t", "extra": {"include_unavailable": False}}, api_client=client
    )
    provider._api = __import__(
        "subshim_provider_yandex.api", fromlist=["YandexAPI"]
    ).YandexAPI("t", client=client)

    try:
        result = await provider.search_page(
            "Q",
            song_count=0,
            artist_count=2,
            artist_offset=1,
            album_count=2,
            album_offset=0,
        )
    finally:
        await provider.close()

    artist_names = {a.name for a in result.artists}
    assert artist_names == {"Artist One", "Artist Two"}
    album_ids = {a.id for a in result.albums}
    assert album_ids == {"yandex:al1", "yandex:al2"}


@pytest.mark.asyncio
async def test_search_page_negative_offset_normalized() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"result": {"tracks": {"items": RAW_TRACKS[:1]}, "total": 1}},
            request=request,
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = YandexProvider(
        {"token": "t", "extra": {"include_unavailable": False}}, api_client=client
    )
    provider._api = __import__(
        "subshim_provider_yandex.api", fromlist=["YandexAPI"]
    ).YandexAPI("t", client=client)

    try:
        result = await provider.search_page(
            "Q", song_count=5, song_offset=-3, artist_count=0, album_count=0
        )
    finally:
        await provider.close()

    assert len(result.tracks) == 1
    assert result.tracks[0].id == "yandex:1"


@pytest.mark.asyncio
async def test_get_track_none_on_empty() -> None:
    transport = _make_transport({"result": []})
    client = httpx.AsyncClient(transport=transport)
    provider = YandexProvider({"token": "t"}, api_client=client)
    provider._api = __import__(
        "subshim_provider_yandex.api", fromlist=["YandexAPI"]
    ).YandexAPI("t", client=client)

    try:
        track = await provider.get_track("1")
    finally:
        await provider.close()

    assert track is None


@pytest.mark.asyncio
async def test_get_track_returns_track() -> None:
    transport = _make_transport({"result": [RAW_TRACKS[0]]})
    client = httpx.AsyncClient(transport=transport)
    provider = YandexProvider({"token": "t"}, api_client=client)
    provider._api = __import__(
        "subshim_provider_yandex.api", fromlist=["YandexAPI"]
    ).YandexAPI("t", client=client)

    try:
        track = await provider.get_track("1")
    finally:
        await provider.close()

    assert track is not None
    assert track.id == "yandex:1"
    assert track.title == "Track One"


@pytest.mark.asyncio
async def test_open_stream() -> None:
    dl_response = httpx.Response(200, content=b"data", headers={"content-length": "4"})

    def handler(request: httpx.Request) -> httpx.Response:
        if "/download-info" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "result": [
                        {
                            "codec": "mp3",
                            "bitrateInKbps": 320,
                            "directLink": "https://cdn.example/f.mp3",
                        }
                    ]
                },
                request=request,
            )
        return dl_response

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = YandexProvider({"token": "t"}, api_client=client)
    provider._api = __import__(
        "subshim_provider_yandex.api", fromlist=["YandexAPI"]
    ).YandexAPI("t", client=client)

    try:
        handle = await provider.open_stream("yandex:1", quality=None)
    finally:
        await provider.close()

    chunks = []
    async for chunk in handle:
        chunks.append(chunk)
    data = b"".join(chunks)
    assert data == b"data"
    assert handle.content_type == "audio/mpeg"
    assert handle.content_length == 4


@pytest.mark.asyncio
async def test_open_stream_no_download_info_raises() -> None:
    transport = _make_transport({"result": []})
    client = httpx.AsyncClient(transport=transport)
    provider = YandexProvider({"token": "t"}, api_client=client)
    provider._api = __import__(
        "subshim_provider_yandex.api", fromlist=["YandexAPI"]
    ).YandexAPI("t", client=client)

    try:
        with pytest.raises(ValueError):
            await provider.open_stream("yandex:1")
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_get_cover() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"cover-bytes", request=request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = YandexProvider({"token": "t"}, api_client=client)
    provider._api = __import__(
        "subshim_provider_yandex.api", fromlist=["YandexAPI"]
    ).YandexAPI("t", client=client)

    try:
        data = await provider.get_cover("av/10994716/63a11b2a.a.2798514-0")
    finally:
        await provider.close()

    assert data == b"cover-bytes"


ALBUM = {
    "id": "al1",
    "title": "Album One",
    "artists": [{"id": "100", "name": "Artist One"}],
    "year": 2020,
    "genre": "Rock",
    "coverUri": "av/10994716/63a11b2a.a.2798514-0",
    "trackCount": 1,
    "volumes": [
        [
            {
                "id": "1",
                "title": "Track One",
                "artists": [{"id": "100", "name": "Artist One"}],
                "albums": [],
                "durationMs": 240000,
                "trackPosition": 1,
                "explicit": False,
            }
        ]
    ],
}


@pytest.mark.asyncio
async def test_get_album_maps_album_and_tracks() -> None:
    transport = _make_transport({"result": ALBUM})
    client = httpx.AsyncClient(transport=transport)
    provider = YandexProvider({"token": "t"}, api_client=client)
    provider._api = __import__(
        "subshim_provider_yandex.api", fromlist=["YandexAPI"]
    ).YandexAPI("t", client=client)

    try:
        album = await provider.get_album("yandex:al1")
    finally:
        await provider.close()

    assert album is not None
    assert album.id == "yandex:al1"
    assert album.title == "Album One"
    assert album.artist == "Artist One"
    assert album.artist_id == "yandex:100"
    assert album.year == 2020
    assert album.genre == "Rock"
    assert album.cover_url == "yandex:cover:av/10994716/63a11b2a.a.2798514-0"
    assert album.track_count == 1
    assert album.duration_seconds == 240
    assert len(album.tracks) == 1
    track = album.tracks[0]
    assert track.id == "yandex:1"
    assert track.title == "Track One"
    assert track.album == "Album One"
    assert track.cover_url == "yandex:cover:av/10994716/63a11b2a.a.2798514-0"


@pytest.mark.asyncio
async def test_get_album_returns_none_on_404() -> None:
    transport = _make_transport({"error": {"message": "Not found"}}, status=404)
    client = httpx.AsyncClient(transport=transport)
    provider = YandexProvider({"token": "t"}, api_client=client)
    provider._api = __import__(
        "subshim_provider_yandex.api", fromlist=["YandexAPI"]
    ).YandexAPI("t", client=client)

    try:
        assert await provider.get_album("yandex:al1") is None
        assert await provider.get_album("yandex:") is None
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_get_album_capability_declared() -> None:
    assert ProviderFeature.GET_ALBUM in YandexProvider.capabilities


def test_capabilities_is_frozenset_not_set() -> None:
    """capabilities must be a plain frozenset, not set or a set subclass.

    ``isinstance`` would pass for a set subclass, so the exact type is checked.
    """
    assert type(YandexProvider.capabilities) is frozenset
    assert type(YandexProvider.capabilities) is not set


@pytest.mark.asyncio
async def test_get_artist_none_on_empty_search() -> None:
    transport = _make_transport({"result": {"tracks": {"items": []}}})
    client = httpx.AsyncClient(transport=transport)
    provider = YandexProvider({"token": "t"}, api_client=client)
    provider._api = __import__(
        "subshim_provider_yandex.api", fromlist=["YandexAPI"]
    ).YandexAPI("t", client=client)

    try:
        assert await provider.get_artist("yandex:a1") is None
        assert await provider.get_artist("yandex:999") is None
    finally:
        await provider.close()


def _artist_tracks(
    names: list[str], *, unavailable: set[int] | None = None
) -> list[dict[str, Any]]:
    skip = unavailable or set()
    return [
        {
            "id": str(i + 1),
            "title": f"Track {i + 1}",
            "artists": [{"id": str(100 + i), "name": name}],
            "albums": [],
            "unavailable": i in skip,
        }
        for i, name in enumerate(names)
    ]


def _make_artists_provider(
    raw_tracks: list[dict[str, Any]], *, include_unavailable: bool
) -> YandexProvider:
    transport = _make_transport({"result": {"tracks": {"items": raw_tracks}}})
    client = httpx.AsyncClient(transport=transport)
    provider = YandexProvider(
        {"token": "t", "extra": {"include_unavailable": include_unavailable}},
        api_client=client,
    )
    provider._api = __import__(
        "subshim_provider_yandex.api", fromlist=["YandexAPI"]
    ).YandexAPI("t", client=client)
    return provider


@pytest.mark.asyncio
async def test_get_all_artists_unique_in_order() -> None:
    names = [f"Artist {i:02d}" for i in range(1, 21)]
    names += ["Artist 05", "artist 10", "  Artist 12  "]
    provider = _make_artists_provider(_artist_tracks(names), include_unavailable=False)

    try:
        artists = await provider.get_all_artists()
    finally:
        await provider.close()

    assert [a.name for a in artists] == [f"Artist {i:02d}" for i in range(1, 21)]
    assert all(a.provider == "yandex" for a in artists)
    # id — реальный Yandex id артиста, а не имя.
    assert artists[0].id == "yandex:100"


@pytest.mark.asyncio
async def test_get_all_artists_skips_unavailable() -> None:
    names = ["Artist One", "Artist Two", "Artist Three"]
    provider = _make_artists_provider(
        _artist_tracks(names, unavailable={1}), include_unavailable=False
    )

    try:
        artists = await provider.get_all_artists()
    finally:
        await provider.close()

    assert [a.name for a in artists] == ["Artist One", "Artist Three"]


@pytest.mark.asyncio
async def test_get_all_artists_includes_unavailable() -> None:
    names = ["Artist One", "Artist Two", "Artist Three"]
    provider = _make_artists_provider(
        _artist_tracks(names, unavailable={1}), include_unavailable=True
    )

    try:
        artists = await provider.get_all_artists()
    finally:
        await provider.close()

    assert [a.name for a in artists] == names


@pytest.mark.asyncio
async def test_get_all_artists_skips_tracks_without_artist_id() -> None:
    """Без реального artist id артист не попадает в getIndexes."""
    raw_tracks: list[dict[str, Any]] = [
        {"id": "1", "title": "T1", "artists": [{"name": "No Id"}], "albums": []},
        {"id": "2", "title": "T2", "artists": [], "albums": []},
    ]
    provider = _make_artists_provider(raw_tracks, include_unavailable=False)

    try:
        artists = await provider.get_all_artists()
    finally:
        await provider.close()

    assert artists == []


def _chart_entry(track: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(track["id"]),
        "timestamp": "2026-01-01T00:00:00+00:00",
        "track": track,
    }


def _chart_payload(entries: list[Any]) -> dict[str, Any]:
    return {"result": {"chart": {"tracks": entries}}}


def _make_chart_provider(
    handler: Any, *, include_unavailable: bool = False
) -> YandexProvider:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = YandexProvider(
        {"token": "t", "extra": {"include_unavailable": include_unavailable}},
        api_client=client,
    )
    provider._api = YandexAPI("t", client=client)
    return provider


@pytest.mark.asyncio
async def test_get_all_artists_falls_back_to_chart_on_text_is_empty() -> None:
    raw_tracks = _artist_tracks(
        ["Chart Artist", "chart artist", "Unavailable Artist", "Other Artist"],
        unavailable={2},
    )
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path == "/search":
            assert request.url.params["text"] == ""
            return httpx.Response(
                200, json={"result": "text-is-empty"}, request=request
            )
        if request.url.path == "/landing3/chart":
            return httpx.Response(
                200,
                json=_chart_payload([_chart_entry(track) for track in raw_tracks]),
                request=request,
            )
        return httpx.Response(
            404,
            json={"error": {"message": "not found", "code": 404}},
            request=request,
        )

    provider = _make_chart_provider(handler)
    try:
        artists = await provider.get_all_artists()
    finally:
        await provider.close()

    assert [a.name for a in artists] == ["Chart Artist", "Other Artist"]
    assert [a.id for a in artists] == ["yandex:100", "yandex:103"]
    assert paths == ["/search", "/landing3/chart"]


@pytest.mark.asyncio
async def test_get_all_artists_falls_back_to_chart_on_search_error() -> None:
    raw_tracks = _artist_tracks(["Chart Artist"])

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/search":
            return httpx.Response(
                400,
                json={"error": {"message": "bad request", "code": 400}},
                request=request,
            )
        if request.url.path == "/landing3/chart":
            return httpx.Response(
                200,
                json=_chart_payload([_chart_entry(raw_tracks[0])]),
                request=request,
            )
        return httpx.Response(
            404,
            json={"error": {"message": "not found", "code": 404}},
            request=request,
        )

    provider = _make_chart_provider(handler)
    try:
        artists = await provider.get_all_artists()
    finally:
        await provider.close()

    assert [a.name for a in artists] == ["Chart Artist"]
    assert artists[0].id == "yandex:100"


@pytest.mark.asyncio
async def test_get_all_artists_chart_404_returns_empty() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/search":
            return httpx.Response(
                200, json={"result": "text-is-empty"}, request=request
            )
        return httpx.Response(
            404,
            json={"error": {"message": "not found", "code": 404}},
            request=request,
        )

    provider = _make_chart_provider(handler)
    try:
        assert await provider.get_all_artists() == []
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_get_all_artists_chart_401_raises() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/search":
            return httpx.Response(
                200, json={"result": "text-is-empty"}, request=request
            )
        return httpx.Response(
            401,
            json={"error": {"message": "unauthorized", "code": 401}},
            request=request,
        )

    provider = _make_chart_provider(handler)
    try:
        with pytest.raises(YandexAPIError) as exc_info:
            await provider.get_all_artists()
    finally:
        await provider.close()

    assert exc_info.value.code == 401


@pytest.mark.asyncio
async def test_get_all_artists_malformed_chart_payload_keeps_valid_entries() -> None:
    valid_track = _artist_tracks(["Valid Artist"])[0]
    entries: list[Any] = [
        "not-a-dict",
        {"id": "1"},
        {"track": "not-a-dict"},
        {"track": {"artists": "not-a-list"}},
        {"track": {"id": 1, "artists": [{"name": "No Id"}]}},
        _chart_entry(valid_track),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/search":
            return httpx.Response(
                200, json={"result": "text-is-empty"}, request=request
            )
        return httpx.Response(200, json=_chart_payload(entries), request=request)

    provider = _make_chart_provider(handler)
    try:
        artists = await provider.get_all_artists()
    finally:
        await provider.close()

    assert [a.name for a in artists] == ["Valid Artist"]


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"result": "text-is-empty"},
        {"result": {"chart": None}},
        {"result": {"chart": {"tracks": "not-a-list"}}},
    ],
)
@pytest.mark.asyncio
async def test_get_all_artists_malformed_chart_shapes_return_empty(
    payload: dict[str, Any],
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/search":
            return httpx.Response(
                200, json={"result": "text-is-empty"}, request=request
            )
        return httpx.Response(200, json=payload, request=request)

    provider = _make_chart_provider(handler)
    try:
        assert await provider.get_all_artists() == []
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_get_artist_resolves_id_from_get_all_artists() -> None:
    """Каждый артист из getIndexes открывается через get_artist (не None)."""
    raw_tracks = _artist_tracks(["Artist One", "Artist Two"])
    names = ["Artist One", "Artist Two"]

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/search":
            return httpx.Response(
                200,
                json={"result": {"tracks": {"items": raw_tracks}}},
                request=request,
            )
        if path in ("/artists/100", "/artists/101"):
            index = int(path.rsplit("/", 1)[-1]) - 100
            return httpx.Response(
                200,
                json={
                    "result": {
                        "artist": {
                            "id": 100 + index,
                            "name": names[index],
                            "counts": {
                                "directAlbums": index + 1,
                                "alsoAlbums": 1,
                                "tracks": 5,
                            },
                        }
                    }
                },
                request=request,
            )
        if path in ("/artists/100/direct-albums", "/artists/101/direct-albums"):
            return httpx.Response(200, json={"result": {"albums": []}}, request=request)
        return httpx.Response(
            404, json={"error": {"message": "not found", "code": 404}}, request=request
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = YandexProvider({"token": "t"}, api_client=client)
    provider._api = YandexAPI("t", client=client)

    try:
        artists = await provider.get_all_artists()
        resolved = [await provider.get_artist(a.id) for a in artists]
    finally:
        await provider.close()

    assert [a.id if a else None for a in resolved] == ["yandex:100", "yandex:101"]
    assert [a.name if a else None for a in resolved] == ["Artist One", "Artist Two"]
    assert [a.album_count if a else None for a in resolved] == [2, 3]
    assert [a.track_count if a else None for a in resolved] == [5, 5]


@pytest.mark.asyncio
async def test_get_artist_unknown_id_returns_none() -> None:
    provider = _make_artists_provider(
        _artist_tracks(["Artist One"]), include_unavailable=False
    )

    try:
        assert await provider.get_artist("yandex:999") is None
        assert await provider.get_artist("") is None
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_get_artist_by_legacy_name_format() -> None:
    """Формат yandex:<name> (как в старом getIndexes) резолвится поиском."""
    provider = _make_artists_provider(
        _artist_tracks(["Artist One", "Other"]), include_unavailable=False
    )

    try:
        artist = await provider.get_artist("yandex:artist one")
    finally:
        await provider.close()

    assert artist is not None
    assert artist.id == "yandex:100"
    assert artist.name == "Artist One"


def _download_info(
    codec: str, bitrate: int, link: str | None = None, **extra: Any
) -> dict[str, Any]:
    info: dict[str, Any] = {"codec": codec, "bitrateInKbps": bitrate}
    if link is not None:
        info["directLink"] = link
    info.update(extra)
    return info


def _file_info_result(codec: str, bitrate: int) -> dict[str, Any]:
    return {
        "url": f"https://cdn.example/file-info.{codec}",
        "quality": "lossless",
        "codec": codec,
        "bitrate": bitrate,
        "transport": "raw",
    }


def _make_stream_transport(
    download_infos: list[dict[str, Any]],
    *,
    dl_bytes: bytes = b"stream-bytes",
    dl_status: int = 200,
    requested: list[str] | None = None,
    file_info: dict[str, Any] | None = None,
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/get-file-info" in url:
            if requested is not None:
                requested.append(url)
            if file_info is not None:
                return httpx.Response(
                    200, json={"result": {"downloadInfo": file_info}}, request=request
                )
            return httpx.Response(200, content=dl_bytes, request=request)
        if "/download-info" in url:
            if requested is not None:
                requested.append(url)
            return httpx.Response(200, json={"result": download_infos}, request=request)
        if requested is not None:
            requested.append(url)
        return httpx.Response(dl_status, content=dl_bytes, request=request)

    return httpx.MockTransport(handler)


def _make_stream_provider(
    transport: httpx.MockTransport, extra: dict[str, Any] | None = None
) -> YandexProvider:
    client = httpx.AsyncClient(transport=transport)
    return YandexProvider({"token": "t", "extra": extra or {}}, api_client=client)


PLAYLIST_TRACKS = [
    {
        "id": "1",
        "title": "Track One",
        "artists": [{"id": "a1", "name": "Artist One"}],
        "albums": [
            {
                "id": "al1",
                "title": "Album One",
                "year": 2020,
                "genre": "Rock",
                "trackPosition": {"volume": 1, "index": 1},
                "coverUri": "av/10994716/63a11b2a.a.2798514-0",
            }
        ],
        "durationMs": 240000,
        "trackPosition": 1,
        "explicit": False,
    },
    {
        "id": "2",
        "title": "Track Two",
        "artists": [{"id": "a2", "name": "Artist Two"}],
        "albums": [],
        "durationMs": 180000,
        "trackPosition": 2,
        "explicit": True,
        "unavailable": True,
    },
    {
        "id": "3",
        "title": "Track Three",
        "artists": [{"id": "a1", "name": "Artist One"}],
        "albums": [
            {
                "id": "al1",
                "title": "Album One",
                "year": 2020,
                "genre": "Rock",
                "trackPosition": {"volume": 1, "index": 3},
                "coverUri": "av/10994716/63a11b2a.a.2798514-0",
            }
        ],
        "durationMs": 200000,
        "trackPosition": 3,
        "explicit": False,
    },
]


PLAYLIST_RAW = {
    "id": "pl1",
    "title": "My Playlist",
    "description": "My description",
    "coverUri": "av/10994716/cover",
    "trackCount": 2,
    "owner": {"uid": 12345},
    "public": True,
    "tracks": PLAYLIST_TRACKS[:2],
}


LIST_RAW = [
    {
        "id": "pl1",
        "title": "My Playlist",
        "description": "My description",
        "coverUri": "av/10994716/cover",
        "trackCount": 2,
        "owner": {"uid": 12345},
        "public": True,
    },
    {"id": "pl2", "title": "Empty", "trackCount": 0},
]


def _make_multi_transport(responses: dict[str, dict[str, Any]]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = responses.get(path)
        if body is None:
            return httpx.Response(
                404,
                json={"error": {"message": "not found", "code": 404}},
                request=request,
            )
        return httpx.Response(200, json=body, request=request)

    return httpx.MockTransport(handler)


def _encrypt_aes_ctr(plaintext: bytes, key: bytes, *, iv: bytes | None = None) -> bytes:
    cipher = Cipher(algorithms.AES(key), modes.CTR(iv or bytes(16)))
    encryptor = cipher.encryptor()
    return encryptor.update(plaintext) + encryptor.finalize()


@pytest.mark.asyncio
@pytest.mark.parametrize("key_len", [16, 32])
async def test_open_stream_lossless_flac_decrypts_reference_shape(
    key_len: int,
) -> None:
    """LOSSLESS выбирает flac, расшифровывает AES-CTR (hex key, zero IV)."""
    plaintext = b"fLaC" + bytes(range(256))
    key = bytes(range(key_len))
    ciphertext = _encrypt_aes_ctr(plaintext, key)
    requested: list[str] = []
    transport = _make_stream_transport(
        [
            _download_info("mp3", 320, "https://cdn.example/320.mp3"),
            _download_info(
                "flac",
                1411,
                "https://cdn.example/f.flac",
                key=key.hex(),
                transport="encraw",
            ),
            _download_info("mp3", 128, "https://cdn.example/128.mp3"),
        ],
        dl_bytes=ciphertext,
        requested=requested,
    )
    provider = _make_stream_provider(transport)

    try:
        handle = await provider.open_stream("yandex:1", quality=Quality.LOSSLESS)
    finally:
        await provider.close()

    chunks = [chunk async for chunk in handle]
    assert b"".join(chunks) == plaintext
    assert handle.content_type == "audio/flac"
    assert handle.content_length == len(plaintext)
    assert "/get-file-info" in requested[0]
    assert requested[-1] == "https://cdn.example/f.flac"


@pytest.mark.asyncio
async def test_open_stream_lossless_decrypts_base64_encryption_dict() -> None:
    """Совместимость: download-info с encryption.key/iv в base64."""
    plaintext = b"FLAC-BASE64-ENCRYPTION"
    key = b"\x01" * 16
    iv = bytes(range(16))
    ciphertext = _encrypt_aes_ctr(plaintext, key, iv=iv)
    transport = _make_stream_transport(
        [
            _download_info(
                "flac",
                0,
                "https://cdn.example/f.flac",
                encryption={
                    "key": base64.b64encode(key).decode("ascii"),
                    "iv": base64.b64encode(iv).decode("ascii"),
                },
            )
        ],
        dl_bytes=ciphertext,
    )
    provider = _make_stream_provider(transport)

    try:
        handle = await provider.open_stream("yandex:1", quality=Quality.LOSSLESS)
    finally:
        await provider.close()

    chunks = [chunk async for chunk in handle]
    assert b"".join(chunks) == plaintext
    assert handle.content_type == "audio/flac"


@pytest.mark.asyncio
async def test_open_stream_lossless_no_flac_falls_back_to_best_mp3() -> None:
    """Нет flac (нет Plus) — fallback на лучший mp3, audio/mpeg, без шифрования."""
    requested: list[str] = []
    transport = _make_stream_transport(
        [
            _download_info("aac", 192, "https://cdn.example/f.aac"),
            _download_info("mp3", 128, "https://cdn.example/f128.mp3"),
            _download_info("mp3", 320, "https://cdn.example/f320.mp3"),
        ],
        dl_bytes=b"raw-mp3",
        requested=requested,
    )
    provider = _make_stream_provider(transport)

    try:
        handle = await provider.open_stream("yandex:1", quality=Quality.LOSSLESS)
    finally:
        await provider.close()

    chunks = [chunk async for chunk in handle]
    assert b"".join(chunks) == b"raw-mp3"
    assert handle.content_type == "audio/mpeg"
    assert "/get-file-info" in requested[0]
    assert requested[-1] == "https://cdn.example/f320.mp3"


_QUALITY_FIXTURE = [
    _download_info("aac", 64, "https://cdn.example/64.aac"),
    _download_info("mp3", 128, "https://cdn.example/128.mp3"),
    _download_info("aac", 192, "https://cdn.example/192.aac"),
    _download_info("mp3", 320, "https://cdn.example/320.mp3"),
    _download_info("flac", 0, "https://cdn.example/f.flac"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("quality", "expected_link", "expected_content_type"),
    [
        pytest.param(Quality.LOW, "https://cdn.example/64.aac", "audio/aac", id="low"),
        pytest.param(
            Quality.MEDIUM, "https://cdn.example/192.aac", "audio/aac", id="medium"
        ),
        pytest.param(
            Quality.HIGH, "https://cdn.example/320.mp3", "audio/mpeg", id="high"
        ),
        pytest.param(
            Quality.LOSSLESS,
            "https://cdn.example/f.flac",
            "audio/flac",
            id="lossless",
        ),
        pytest.param(
            Quality.UNKNOWN,
            "https://cdn.example/320.mp3",
            "audio/mpeg",
            id="unknown",
        ),
        pytest.param(None, "https://cdn.example/320.mp3", "audio/mpeg", id="none"),
    ],
)
async def test_open_stream_quality_selection(
    quality: Quality | None, expected_link: str, expected_content_type: str
) -> None:
    """Каждый Quality выбирает ожидаемый download-info вариант и content_type."""
    requested: list[str] = []
    transport = _make_stream_transport(
        _QUALITY_FIXTURE, dl_bytes=b"audio", requested=requested
    )
    provider = _make_stream_provider(transport)

    try:
        handle = await provider.open_stream("yandex:1", quality=quality)
    finally:
        await provider.close()

    assert [chunk async for chunk in handle] == [b"audio"]
    assert handle.content_type == expected_content_type
    assert "/get-file-info" in requested[0]
    assert requested[-1] == expected_link


@pytest.mark.asyncio
async def test_open_stream_uses_configured_quality_when_unset() -> None:
    """Без quality в запросе применяется extra.quality (AAC_192 -> audio/aac)."""
    requested: list[str] = []
    transport = _make_stream_transport(
        _QUALITY_FIXTURE, dl_bytes=b"audio", requested=requested
    )
    provider = _make_stream_provider(transport, {"quality": "AAC_192"})

    try:
        handle = await provider.open_stream("yandex:1")
    finally:
        await provider.close()

    assert handle.content_type == "audio/aac"
    assert "/get-file-info" in requested[0]
    assert requested[-1] == "https://cdn.example/192.aac"


def test_unknown_configured_quality_raises() -> None:
    with pytest.raises(ValueError, match="Unknown Yandex quality"):
        YandexProvider({"token": "t", "extra": {"quality": "NOT_A_CODEC"}})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("configured", "expected_link", "uses_download_info"),
    [
        pytest.param("MP3_128", "https://cdn.example/128.mp3", True, id="mp3-128"),
        pytest.param(
            "MP3_320",
            "https://cdn.example/file-info.mp3",
            False,
            id="mp3-320",
        ),
    ],
)
async def test_open_stream_file_info_honors_configured_quality(
    configured: str, expected_link: str, uses_download_info: bool
) -> None:
    """Item 417 regression: MP3_128 vs MP3_320 differ on the primary path."""
    requested: list[str] = []
    transport = _make_stream_transport(
        [
            _download_info("mp3", 128, "https://cdn.example/128.mp3"),
            _download_info("mp3", 320, "https://cdn.example/320.mp3"),
        ],
        dl_bytes=b"audio",
        requested=requested,
        file_info=_file_info_result("mp3", 320),
    )
    provider = _make_stream_provider(transport, {"quality": configured})

    try:
        handle = await provider.open_stream("yandex:1")
    finally:
        await provider.close()

    assert [chunk async for chunk in handle] == [b"audio"]
    assert handle.content_type == "audio/mpeg"
    assert "/get-file-info" in requested[0]
    assert requested[-1] == expected_link
    assert any("/download-info" in url for url in requested) is uses_download_info


@pytest.mark.asyncio
async def test_open_stream_rejects_lossless_file_info_for_lossy_target() -> None:
    requested: list[str] = []
    transport = _make_stream_transport(
        [
            _download_info("aac", 192, "https://cdn.example/192.aac"),
            _download_info("mp3", 320, "https://cdn.example/320.mp3"),
        ],
        dl_bytes=b"audio",
        requested=requested,
        file_info=_file_info_result("flac", 1411),
    )
    provider = _make_stream_provider(transport)

    try:
        handle = await provider.open_stream("yandex:1", quality=Quality.HIGH)
    finally:
        await provider.close()

    assert handle.content_type == "audio/mpeg"
    assert requested[-1] == "https://cdn.example/320.mp3"
    assert any("/download-info" in url for url in requested)


@pytest.mark.asyncio
async def test_open_stream_file_info_flac_preserved_for_lossless() -> None:
    requested: list[str] = []
    transport = _make_stream_transport(
        [_download_info("mp3", 320, "https://cdn.example/320.mp3")],
        dl_bytes=b"fLaC-stream",
        requested=requested,
        file_info=_file_info_result("flac", 1411),
    )
    provider = _make_stream_provider(transport)

    try:
        handle = await provider.open_stream("yandex:1", quality=Quality.LOSSLESS)
    finally:
        await provider.close()

    assert [chunk async for chunk in handle] == [b"fLaC-stream"]
    assert handle.content_type == "audio/flac"
    assert requested[-1] == "https://cdn.example/file-info.flac"
    assert not any("/download-info" in url for url in requested)


@pytest.mark.parametrize(
    ("name", "lossless", "target", "first_codec"),
    [
        ("AAC_64", False, 64, "aac-mp4"),
        ("AAC_192", False, 192, "aac-mp4"),
        ("AAC_256", False, 256, "aac-mp4"),
        ("MP3_128", False, 128, "mp3"),
        ("MP3_192", False, 192, "mp3"),
        ("MP3_256", False, 256, "mp3"),
        ("MP3_320", False, 320, "mp3"),
        ("FLAC", True, None, "flac"),
        ("LOSSLESS", True, None, "flac"),
    ],
)
def test_quality_name_maps_to_preference(
    name: str, lossless: bool, target: int | None, first_codec: str
) -> None:
    from subshim_provider_yandex.provider import _preference_from_quality_name

    preference = _preference_from_quality_name(name)
    assert preference.lossless is lossless
    assert preference.target_bitrate_kbps == target
    assert preference.codec_priority[0] == first_codec


def test_request_quality_precedes_configured_quality() -> None:
    from subshim_provider_yandex.provider import (
        _QUALITY_PREFERENCES,
        _preference_for_quality,
        _preference_from_quality_name,
    )

    assert (
        _preference_for_quality(Quality.HIGH, "AAC_64")
        == _QUALITY_PREFERENCES[Quality.HIGH]
    )
    assert _preference_for_quality(Quality.LOSSLESS, "MP3_128") == (
        _preference_from_quality_name("FLAC")
    )
    configured = _preference_from_quality_name("AAC_64")
    assert _preference_for_quality(None, "AAC_64") == configured
    assert _preference_for_quality(Quality.UNKNOWN, "AAC_64") == configured


# --- Y1: _file_info_request always requests lossless/flac+mp3 ----------------


def test_file_info_request_always_lossless_flac_mp3_for_lossless_preference() -> None:
    from subshim_provider_yandex.provider import (
        _QualityPreference,
        _file_info_request,
    )

    preference = _QualityPreference(
        lossless=True, target_bitrate_kbps=None, codec_priority=("flac", "flac-mp4")
    )
    assert _file_info_request(preference) == ("lossless", ["flac", "mp3"])


def test_file_info_request_always_lossless_flac_mp3_for_lossy_preference() -> None:
    from subshim_provider_yandex.provider import (
        _QualityPreference,
        _file_info_request,
    )

    preference = _QualityPreference(
        lossless=False, target_bitrate_kbps=320, codec_priority=("mp3", "mpeg")
    )
    assert _file_info_request(preference) == ("lossless", ["flac", "mp3"])


def test_file_info_request_always_lossless_flac_mp3_for_medium_preference() -> None:
    from subshim_provider_yandex.provider import (
        _QualityPreference,
        _file_info_request,
    )

    preference = _QualityPreference(
        lossless=False, target_bitrate_kbps=192, codec_priority=("aac-mp4", "aac")
    )
    assert _file_info_request(preference) == ("lossless", ["flac", "mp3"])


# --- End Y1 ---


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("quality", "expected_link", "expected_content_type"),
    [
        pytest.param(
            Quality.MEDIUM, "https://cdn.example/192.aac", "audio/aac", id="medium"
        ),
        pytest.param(
            Quality.HIGH, "https://cdn.example/192.mp3", "audio/mpeg", id="high"
        ),
    ],
)
async def test_open_stream_equal_bitrate_prefers_tier_codec(
    quality: Quality, expected_link: str, expected_content_type: str
) -> None:
    """При равном битрейте MEDIUM предпочитает AAC, HIGH — MP3."""
    requested: list[str] = []
    transport = _make_stream_transport(
        [
            _download_info("aac", 192, "https://cdn.example/192.aac"),
            _download_info("mp3", 192, "https://cdn.example/192.mp3"),
        ],
        dl_bytes=b"audio",
        requested=requested,
    )
    provider = _make_stream_provider(transport)

    try:
        handle = await provider.open_stream("yandex:1", quality=quality)
    finally:
        await provider.close()

    assert handle.content_type == expected_content_type
    assert "/get-file-info" in requested[0]
    assert requested[-1] == expected_link


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("quality", "expected_link"),
    [
        pytest.param(Quality.LOW, "https://cdn.example/128.mp3", id="low-closest"),
        pytest.param(
            Quality.MEDIUM, "https://cdn.example/128.mp3", id="medium-closest"
        ),
    ],
)
async def test_open_stream_falls_back_to_closest_when_below_target_absent(
    quality: Quality, expected_link: str
) -> None:
    """Если вариантов не выше target нет, берётся ближайший доступный."""
    requested: list[str] = []
    transport = _make_stream_transport(
        [
            _download_info("mp3", 128, "https://cdn.example/128.mp3"),
            _download_info("mp3", 320, "https://cdn.example/320.mp3"),
        ],
        dl_bytes=b"audio",
        requested=requested,
    )
    provider = _make_stream_provider(transport)

    try:
        handle = await provider.open_stream("yandex:1", quality=quality)
    finally:
        await provider.close()

    assert "/get-file-info" in requested[0]
    assert requested[-1] == expected_link
    assert handle.content_type == "audio/mpeg"


@pytest.mark.asyncio
async def test_open_stream_flac_without_key_is_passed_through() -> None:
    plaintext = b"fLaC-raw"
    transport = _make_stream_transport(
        [_download_info("flac", 1411, "https://cdn.example/f.flac")],
        dl_bytes=plaintext,
    )
    provider = _make_stream_provider(transport)

    try:
        handle = await provider.open_stream("yandex:1", quality=Quality.LOSSLESS)
    finally:
        await provider.close()

    chunks = [chunk async for chunk in handle]
    assert b"".join(chunks) == plaintext
    assert handle.content_type == "audio/flac"


@pytest.mark.asyncio
async def test_open_stream_missing_direct_link_raises() -> None:
    transport = _make_stream_transport(
        [_download_info("flac", 1411)], dl_bytes=b"unused"
    )
    provider = _make_stream_provider(transport)

    try:
        with pytest.raises(ValueError, match="No directLink"):
            await provider.open_stream("yandex:1", quality=Quality.LOSSLESS)
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_open_stream_direct_link_failure_raises() -> None:
    transport = _make_stream_transport(
        [_download_info("mp3", 320, "https://cdn.example/broken.mp3")],
        dl_bytes=b"error",
        dl_status=500,
    )
    provider = _make_stream_provider(transport)

    try:
        with pytest.raises(ValueError, match="Direct link fetch failed 500"):
            await provider.open_stream("yandex:1", quality=Quality.HIGH)
    finally:
        await provider.close()


class _TrackingStream(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks
        self.closed = False

    async def __aiter__(self):
        for chunk in self._chunks:
            yield chunk

    async def aclose(self) -> None:
        self.closed = True


def _make_range_transport(
    stream_handler: Any, info: dict[str, Any] | None = None
) -> httpx.MockTransport:
    chosen = info or _download_info("mp3", 320, "https://cdn.example/r.mp3")

    def handler(request: httpx.Request) -> httpx.Response:
        if "/get-file-info" in str(request.url):
            return httpx.Response(404, json={}, request=request)
        if "/download-info" in str(request.url):
            return httpx.Response(200, json={"result": [chosen]}, request=request)
        return stream_handler(request)

    return httpx.MockTransport(handler)


def test_open_stream_signature_accepts_range_header() -> None:
    provider = YandexProvider({"token": "t"})
    assert "range_header" in inspect.signature(provider.open_stream).parameters


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("range_header", "content_range", "body_len"),
    [
        ("bytes=100-199", "bytes 100-199/1000", 100),
        ("bytes=100-", "bytes 100-999/1000", 900),
        ("bytes=-50", "bytes 950-999/1000", 50),
    ],
)
async def test_open_stream_range_206_relays_upstream(
    range_header: str, content_range: str, body_len: int
) -> None:
    body = bytes(i % 251 for i in range(body_len))
    seen: list[httpx.Request] = []

    def stream_handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            206,
            content=body,
            headers={"Content-Range": content_range},
            request=request,
        )

    provider = _make_stream_provider(_make_range_transport(stream_handler))
    try:
        handle = await provider.open_stream(
            "yandex:1", quality=Quality.HIGH, range_header=range_header
        )
    finally:
        await provider.close()

    chunks = [chunk async for chunk in handle]
    assert b"".join(chunks) == body
    assert seen[-1].headers["range"] == range_header
    assert getattr(handle, "status_code", None) == 206
    assert getattr(handle, "content_range", None) == content_range
    assert handle.content_length == body_len
    assert handle.content_type == "audio/mpeg"


@pytest.mark.asyncio
async def test_open_stream_range_upstream_200_falls_back_to_full() -> None:
    full = b"full-stream-audio"
    seen: list[httpx.Request] = []

    def stream_handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=full, request=request)

    provider = _make_stream_provider(_make_range_transport(stream_handler))
    try:
        handle = await provider.open_stream(
            "yandex:1", quality=Quality.HIGH, range_header="bytes=10-19"
        )
    finally:
        await provider.close()

    chunks = [chunk async for chunk in handle]
    assert b"".join(chunks) == full
    assert seen[-1].headers["range"] == "bytes=10-19"
    assert getattr(handle, "status_code", None) == 200
    assert getattr(handle, "content_range", None) is None
    assert handle.content_length == len(full)


@pytest.mark.asyncio
async def test_open_stream_range_416_reports_total_and_closes() -> None:
    tracking = _TrackingStream([b"ignored"])
    seen: list[httpx.Request] = []

    def stream_handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            416,
            headers={"Content-Range": "bytes */1000"},
            stream=tracking,
            request=request,
        )

    provider = _make_stream_provider(_make_range_transport(stream_handler))
    try:
        handle = await provider.open_stream(
            "yandex:1", quality=Quality.HIGH, range_header="bytes=5000-"
        )
    finally:
        await provider.close()

    assert seen[-1].headers["range"] == "bytes=5000-"
    assert tracking.closed is True
    assert getattr(handle, "status_code", None) == 416
    assert getattr(handle, "content_range", None) == "bytes */1000"
    assert [chunk async for chunk in handle] == []


@pytest.mark.asyncio
async def test_open_stream_range_206_caches_total_size_for_metadata() -> None:
    """D-2: a 206 Content-Range total makes metadata report the actual size."""

    def stream_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            206,
            content=b"x",
            headers={"Content-Range": "bytes 0-0/3378185"},
            request=request,
        )

    provider = _make_stream_provider(_make_range_transport(stream_handler))
    try:
        handle = await provider.open_stream(
            "yandex:77262023", quality=Quality.HIGH, range_header="bytes=0-0"
        )
        chunks = [chunk async for chunk in handle]
        track = provider._to_track(
            {
                "id": "77262023",
                "title": "Kino",
                "durationMs": 134390,
                "fileSize": 5_375_600,
            }
        )
    finally:
        await provider.close()

    assert b"".join(chunks) == b"x"
    assert handle.content_length == 1
    assert getattr(handle, "status_code", None) == 206
    assert track.file_size == 3_378_185


@pytest.mark.asyncio
async def test_open_stream_range_416_caches_total_size_and_keeps_416() -> None:
    """D-2: a 416 reports the actual total to later metadata without changing 416."""
    tracking = _TrackingStream([b"ignored"])

    def stream_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            416,
            headers={"Content-Range": "bytes */3378185"},
            stream=tracking,
            request=request,
        )

    provider = _make_stream_provider(_make_range_transport(stream_handler))
    try:
        handle = await provider.open_stream(
            "yandex:77262023",
            quality=Quality.HIGH,
            range_header="bytes=5000000-",
        )
        track = provider._to_track(
            {
                "id": "77262023",
                "title": "Kino",
                "durationMs": 134390,
                "fileSize": 5_375_600,
            }
        )
    finally:
        await provider.close()

    assert tracking.closed is True
    assert getattr(handle, "status_code", None) == 416
    assert getattr(handle, "content_range", None) == "bytes */3378185"
    assert [chunk async for chunk in handle] == []
    assert track.file_size == 3_378_185


@pytest.mark.asyncio
async def test_open_stream_range_encrypted_ctr_seek_matches_full_slice() -> None:
    key = b"\x11" * 16
    iv = bytes(range(16))
    plaintext = b"fLaC" + bytes(i % 251 for i in range(600))
    ciphertext = _encrypt_aes_ctr(plaintext, key, iv=iv)
    start, end = 37, 125
    info = _download_info(
        "flac",
        1411,
        "https://cdn.example/f.flac",
        encryption={
            "key": base64.b64encode(key).decode("ascii"),
            "iv": base64.b64encode(iv).decode("ascii"),
        },
    )
    seen: list[httpx.Request] = []

    def stream_handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.headers["range"] == f"bytes={start}-{end}"
        body = ciphertext[start : end + 1]
        return httpx.Response(
            206,
            content=body,
            headers={
                "Content-Range": f"bytes {start}-{end}/{len(ciphertext)}",
                "Content-Length": str(len(body)),
            },
            request=request,
        )

    provider = _make_stream_provider(_make_range_transport(stream_handler, info))
    try:
        handle = await provider.open_stream(
            "yandex:1",
            quality=Quality.LOSSLESS,
            range_header=f"bytes={start}-{end}",
        )
    finally:
        await provider.close()

    chunks = [chunk async for chunk in handle]
    full_decrypted = provider._decrypt_flac(ciphertext, info)
    assert b"".join(chunks) == full_decrypted[start : end + 1]
    assert b"".join(chunks) == plaintext[start : end + 1]
    assert getattr(handle, "status_code", None) == 206
    assert (
        getattr(handle, "content_range", None)
        == f"bytes {start}-{end}/{len(ciphertext)}"
    )
    assert handle.content_length == end - start + 1
    assert seen[-1].headers["range"] == f"bytes={start}-{end}"


@pytest.mark.parametrize(
    ("info", "message"),
    [
        pytest.param(
            {"codec": "flac", "key": "deadbeef"},
            "Unsupported AES key length",
            id="short-hex-key",
        ),
        pytest.param(
            {"codec": "flac", "key": "not base64!!!"},
            "Invalid FLAC encryption key",
            id="invalid-key",
        ),
        pytest.param(
            {
                "codec": "flac",
                "key": "00" * 16,
                "encryption": {"iv": base64.b64encode(b"short").decode("ascii")},
            },
            "Unsupported AES-CTR IV length",
            id="short-iv",
        ),
    ],
)
def test_decrypt_flac_invalid_key_or_iv_raises(
    info: dict[str, Any], message: str
) -> None:
    provider = YandexProvider({"token": "t"})
    with pytest.raises(ValueError, match=message):
        provider._decrypt_flac(b"ciphertext", info)


def test_decrypt_flac_no_key_returns_data_as_is() -> None:
    """Без ключа в download-info данные возвращаются без изменений."""
    provider = YandexProvider({"token": "t"})
    data = b"raw-flac-bytes"
    assert provider._decrypt_flac(data, {}) == data
    assert provider._decrypt_flac(data, {"key": ""}) == data
    assert provider._decrypt_flac(data, {"encryption": {}}) == data


@pytest.mark.parametrize("key_len", [16, 24, 32])
def test_decrypt_flac_roundtrip_reference_hex_key(key_len: int) -> None:
    """Шифротекст AES-CTR (hex key, zero IV) расшифровывается обратно."""
    key = bytes(range(key_len))
    plaintext = b"fLaC-ROUNDTRIP-DATA" * 3
    ciphertext = _encrypt_aes_ctr(plaintext, key)
    provider = YandexProvider({"token": "t"})
    assert provider._decrypt_flac(ciphertext, {"key": key.hex()}) == plaintext


def test_decrypt_flac_roundtrip_base64_encryption_dict() -> None:
    """Шифротекст AES-CTR (base64 key/iv) расшифровывается обратно."""
    key = b"\x01" * 16
    iv = bytes(range(16))
    plaintext = b"FLAC-ROUNDTRIP-DATA"
    ciphertext = _encrypt_aes_ctr(plaintext, key, iv=iv)
    provider = YandexProvider({"token": "t"})
    assert (
        provider._decrypt_flac(
            ciphertext,
            {
                "encryption": {
                    "key": base64.b64encode(key).decode("ascii"),
                    "iv": base64.b64encode(iv).decode("ascii"),
                }
            },
        )
        == plaintext
    )


def _make_provider(
    transport: httpx.MockTransport, include_unavailable: bool = False
) -> YandexProvider:
    client = httpx.AsyncClient(transport=transport)
    provider = YandexProvider(
        {"token": "t", "extra": {"include_unavailable": include_unavailable}},
        api_client=client,
    )
    provider._api = __import__(
        "subshim_provider_yandex.api", fromlist=["YandexAPI"]
    ).YandexAPI("t", client=client)
    return provider


@pytest.mark.asyncio
async def test_get_playlists_returns_mapped() -> None:
    transport = _make_multi_transport(
        {
            "/account": {"result": {"uid": 12345}},
            "/users/12345/playlists/list": {"result": {"playlists": LIST_RAW}},
        }
    )
    provider = _make_provider(transport, include_unavailable=False)
    try:
        playlists = await provider.get_playlists()
    finally:
        await provider.close()

    assert len(playlists) == 2
    assert playlists[0].id == "yandex:pl1"
    assert playlists[0].provider == "yandex"
    assert playlists[0].name == "My Playlist"
    assert playlists[0].comment == "My description"
    assert playlists[0].owner == "12345"
    assert playlists[0].public is True
    assert playlists[0].song_count == 2
    assert playlists[0].cover_url == "yandex:cover:av/10994716/cover"
    assert playlists[0].entries == []
    assert playlists[1].id == "yandex:pl2"
    assert playlists[1].name == "Empty"
    assert playlists[1].song_count == 0
    assert playlists[1].cover_url is None


@pytest.mark.asyncio
async def test_get_playlists_no_uid_returns_empty() -> None:
    transport = _make_multi_transport({"/account": {"result": {}}})
    provider = _make_provider(transport, include_unavailable=False)
    try:
        assert await provider.get_playlists() == []
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_get_playlist_returns_mapped() -> None:
    transport = _make_multi_transport(
        {"/playlists/pl1/with-tracks": {"result": PLAYLIST_RAW}}
    )
    provider = _make_provider(transport, include_unavailable=False)
    try:
        playlist = await provider.get_playlist("pl1")
    finally:
        await provider.close()

    assert playlist is not None
    assert playlist.id == "yandex:pl1"
    assert playlist.name == "My Playlist"
    assert playlist.comment == "My description"
    assert playlist.owner == "12345"
    assert playlist.public is True
    assert playlist.song_count == 2
    assert playlist.cover_url == "yandex:cover:av/10994716/cover"
    assert len(playlist.entries) == 1
    assert playlist.entries[0].id == "yandex:1"
    assert playlist.entries[0].title == "Track One"
    assert playlist.entries[0].cover_url == (
        "yandex:cover:av/10994716/63a11b2a.a.2798514-0"
    )


@pytest.mark.asyncio
async def test_get_playlist_include_unavailable_returns_all_tracks() -> None:
    transport = _make_multi_transport(
        {"/playlists/pl1/with-tracks": {"result": PLAYLIST_RAW}}
    )
    provider = _make_provider(transport, include_unavailable=True)
    try:
        playlist = await provider.get_playlist("pl1")
    finally:
        await provider.close()

    assert playlist is not None
    assert len(playlist.entries) == 2
    assert playlist.entries[1].id == "yandex:2"


@pytest.mark.asyncio
async def test_get_playlist_404_returns_none() -> None:
    transport = _make_multi_transport({})
    provider = _make_provider(transport, include_unavailable=False)
    try:
        assert await provider.get_playlist("missing") is None
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_get_playlist_legacy_prefix_stripped() -> None:
    transport = _make_multi_transport(
        {"/playlists/pl1/with-tracks": {"result": PLAYLIST_RAW}}
    )
    provider = _make_provider(transport, include_unavailable=False)
    try:
        assert await provider.get_playlist("yandex:pl1") is not None
    finally:
        await provider.close()


ACTUAL_PLAYLIST_TRACKS = [
    {
        "id": "1",
        "albumId": "al1",
        "timestamp": "2026-01-01T00:00:00+00:00",
    },
    {
        "id": "2",
        "albumId": "al2",
        "timestamp": "2026-01-02T00:00:00+00:00",
    },
]

ACTUAL_PLAYLIST_RAW = {
    "owner": {"uid": 12345, "name": "Me"},
    "kind": 7,
    "title": "Actual Playlist",
    "description": "Actual description",
    "cover": {
        "type": "mosaic",
        "uri": "avatars.yandex.net/get-music-content/123/%%",
    },
    "trackCount": 2,
    "durationMs": 420000,
    "visibility": "public",
    "created": "2026-01-01T00:00:00+00:00",
    "modified": "2026-01-02T00:00:00+00:00",
    "tracks": ACTUAL_PLAYLIST_TRACKS,
}

ACTUAL_LIST_RAW = [
    {
        "owner": {"uid": 12345, "name": "Me"},
        "kind": 7,
        "title": "Actual Playlist",
        "description": "Actual description",
        "cover": {
            "type": "mosaic",
            "uri": "avatars.yandex.net/get-music-content/123/%%",
        },
        "trackCount": 2,
        "durationMs": 420000,
        "visibility": "public",
        "created": "2026-01-01T00:00:00+00:00",
        "modified": "2026-01-02T00:00:00+00:00",
    },
    {
        "owner": {"uid": 12345, "name": "Me"},
        "kind": 8,
        "title": "Empty",
        "trackCount": 0,
        "visibility": "private",
    },
]


def _make_actual_playlist_transport() -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/account/status":
            return httpx.Response(
                200,
                json={"result": {"account": {"uid": 12345}}},
                request=request,
            )
        if path == "/users/12345/playlists/list":
            return httpx.Response(
                200, json={"result": ACTUAL_LIST_RAW}, request=request
            )
        if path == "/users/12345/playlists/7":
            return httpx.Response(
                200, json={"result": ACTUAL_PLAYLIST_RAW}, request=request
            )
        if path == "/tracks":
            params = dict(request.url.params)
            wanted = {
                part.split(":", 1)[0]
                for part in params.get("track-ids", "").split(",")
                if part
            }
            return httpx.Response(
                200,
                json={"result": [t for t in RAW_TRACKS if str(t.get("id")) in wanted]},
                request=request,
            )
        return httpx.Response(
            404,
            json={"error": {"message": "not found", "code": 404}},
            request=request,
        )

    return httpx.MockTransport(handler)


@pytest.mark.asyncio
async def test_get_playlists_actual_api_shape() -> None:
    transport = _make_actual_playlist_transport()
    provider = _make_provider(transport, include_unavailable=False)
    try:
        playlists = await provider.get_playlists()
    finally:
        await provider.close()

    assert [p.id for p in playlists] == ["yandex:12345:7", "yandex:12345:8"]
    assert playlists[0].name == "Actual Playlist"
    assert playlists[0].comment == "Actual description"
    assert playlists[0].owner == "12345"
    assert playlists[0].public is True
    assert playlists[0].song_count == 2
    assert playlists[0].duration_seconds == 420
    assert playlists[0].created == "2026-01-01T00:00:00+00:00"
    assert playlists[0].changed == "2026-01-02T00:00:00+00:00"
    assert playlists[0].cover_url == (
        "yandex:cover:avatars.yandex.net/get-music-content/123/%%"
    )
    assert playlists[0].entries == []
    assert playlists[1].id == "yandex:12345:8"
    assert playlists[1].public is False
    assert playlists[1].cover_url is None


@pytest.mark.asyncio
async def test_get_playlist_actual_api_shape_resolves_short_tracks() -> None:
    transport = _make_actual_playlist_transport()
    provider = _make_provider(transport, include_unavailable=False)
    try:
        playlist = await provider.get_playlist("12345:7")
    finally:
        await provider.close()

    assert playlist is not None
    assert playlist.id == "yandex:12345:7"
    assert playlist.owner == "12345"
    assert playlist.public is True
    assert playlist.cover_url == (
        "yandex:cover:avatars.yandex.net/get-music-content/123/%%"
    )
    assert playlist.created == "2026-01-01T00:00:00+00:00"
    assert playlist.changed == "2026-01-02T00:00:00+00:00"
    assert [e.id for e in playlist.entries] == ["yandex:1"]
    assert playlist.entries[0].title == "Track One"
    assert playlist.entries[0].artist == "Artist One"
    assert playlist.entries[0].cover_url == (
        "yandex:cover:av/10994716/63a11b2a.a.2798514-0"
    )


@pytest.mark.asyncio
async def test_get_playlist_actual_include_unavailable_returns_all() -> None:
    transport = _make_actual_playlist_transport()
    provider = _make_provider(transport, include_unavailable=True)
    try:
        playlist = await provider.get_playlist("12345:7")
    finally:
        await provider.close()

    assert playlist is not None
    assert [e.id for e in playlist.entries] == ["yandex:1", "yandex:2"]


@pytest.mark.asyncio
async def test_get_playlist_kind_only_uses_account_uid() -> None:
    transport = _make_actual_playlist_transport()
    provider = _make_provider(transport, include_unavailable=False)
    try:
        playlist = await provider.get_playlist("7")
    finally:
        await provider.close()

    assert playlist is not None
    assert playlist.id == "yandex:12345:7"
    assert [e.id for e in playlist.entries] == ["yandex:1"]


@pytest.mark.asyncio
async def test_get_playlist_actual_404_returns_none() -> None:
    transport = _make_actual_playlist_transport()
    provider = _make_provider(transport, include_unavailable=False)
    try:
        assert await provider.get_playlist("12345:99") is None
    finally:
        await provider.close()


def test_provider_declares_playlists() -> None:
    assert ProviderFeature.PLAYLISTS in YandexProvider.capabilities


def _make_fav_transport(
    uid: str | None = "12345",
    liked: list[str] | None = None,
    tracks: list[dict[str, Any]] | None = None,
    account_status: int = 200,
    likes_status: int = 200,
    requests: list[httpx.Request] | None = None,
) -> httpx.MockTransport:
    if liked is None:
        liked = ["1", "3"]
    if tracks is None:
        tracks = RAW_TRACKS
    tracks_by_id = {str(track.get("id")): track for track in tracks}

    def handler(request: httpx.Request) -> httpx.Response:
        if requests is not None:
            requests.append(request)
        path = request.url.path
        if path == "/account/status":
            if account_status == 404:
                return httpx.Response(
                    404,
                    json={"error": {"message": "not found", "code": 404}},
                    request=request,
                )
            return httpx.Response(
                200,
                json={"result": {"account": {"uid": uid}}},
                request=request,
            )
        if path == f"/users/{uid}/likes/tracks":
            if likes_status != 200:
                return httpx.Response(
                    likes_status,
                    json={
                        "error": {
                            "message": "error",
                            "code": likes_status,
                        }
                    },
                    request=request,
                )
            entries: list[dict[str, Any]] = []
            for index, liked_id in enumerate(liked):
                base_id = liked_id.split(":", 1)[0]
                track = tracks_by_id.get(base_id)
                albums = track.get("albums") if isinstance(track, dict) else None
                entry: dict[str, Any] = {
                    "id": base_id,
                    "timestamp": f"2026-01-{index + 1:02d}T00:00:00+00:00",
                }
                if (
                    isinstance(albums, list)
                    and albums
                    and isinstance(albums[0], dict)
                    and albums[0].get("id") is not None
                ):
                    entry["albumId"] = str(albums[0]["id"])
                entries.append(entry)
            return httpx.Response(
                200,
                json={
                    "result": {
                        "library": {"uid": uid, "revision": 1, "tracks": entries}
                    }
                },
                request=request,
            )
        if (
            path == f"/users/{uid}/likes/tracks/add-multiple"
            and request.method == "POST"
        ):
            return httpx.Response(
                200, json={"result": {"revision": 2}}, request=request
            )
        if path == f"/users/{uid}/likes/tracks/remove" and request.method == "POST":
            return httpx.Response(
                200, json={"result": {"revision": 3}}, request=request
            )
        if path == "/tracks":
            params = dict(request.url.params)
            wanted = [
                part.split(":", 1)[0]
                for part in params.get("track-ids", "").split(",")
                if part
            ]
            return httpx.Response(
                200,
                json={
                    "result": [
                        tracks_by_id[track_id]
                        for track_id in wanted
                        if track_id in tracks_by_id
                    ]
                },
                request=request,
            )
        return httpx.Response(
            404,
            json={"error": {"message": "not found", "code": 404}},
            request=request,
        )

    return httpx.MockTransport(handler)


@pytest.mark.asyncio
async def test_get_starred_round_trip_star_unstar() -> None:
    """list → star → unstar через реальные likes endpoints и form track-ids."""
    requests: list[httpx.Request] = []
    transport = _make_fav_transport(requests=requests)
    provider = _make_provider(transport, include_unavailable=False)
    try:
        starred = await provider.get_starred()
        assert [t.id for t in starred] == ["yandex:1", "yandex:3"]
        assert starred[0].title == "Track One"

        await provider.star("yandex:1")
        await provider.unstar("3")
    finally:
        await provider.close()

    paths = [(r.method, r.url.path) for r in requests]
    assert paths == [
        ("GET", "/account/status"),
        ("GET", "/users/12345/likes/tracks"),
        ("GET", "/tracks"),
        ("GET", "/account/status"),
        ("POST", "/users/12345/likes/tracks/add-multiple"),
        ("GET", "/account/status"),
        ("POST", "/users/12345/likes/tracks/remove"),
    ]
    star_body = parse_qs(requests[4].content.decode())
    unstar_body = parse_qs(requests[6].content.decode())
    assert star_body == {"track-ids": ["1"]}
    assert unstar_body == {"track-ids": ["3"]}


@pytest.mark.asyncio
async def test_get_starred_actual_shape_preserves_liked_order() -> None:
    transport = _make_fav_transport(liked=["3", "1"])
    provider = _make_provider(transport, include_unavailable=False)
    try:
        starred = await provider.get_starred()
    finally:
        await provider.close()

    assert [t.id for t in starred] == ["yandex:3", "yandex:1"]


@pytest.mark.asyncio
async def test_get_starred_legacy_shapes_supported() -> None:
    """Legacy /account uid fallback and flat-list likes response keep working."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/account/status":
            return httpx.Response(404, json={"error": {"code": 404}}, request=request)
        if request.url.path == "/account":
            return httpx.Response(200, json={"result": {"uid": 12345}}, request=request)
        if request.url.path == "/users/12345/likes/tracks":
            return httpx.Response(200, json={"result": ["1", "3"]}, request=request)
        if request.url.path == "/tracks":
            wanted = set(request.url.params.get("track-ids", "").split(","))
            return httpx.Response(
                200,
                json={"result": [t for t in RAW_TRACKS if str(t.get("id")) in wanted]},
                request=request,
            )
        return httpx.Response(404, json={"error": {"code": 404}}, request=request)

    provider = _make_provider(httpx.MockTransport(handler), include_unavailable=False)
    try:
        starred = await provider.get_starred()
    finally:
        await provider.close()

    assert [t.id for t in starred] == ["yandex:1", "yandex:3"]


@pytest.mark.asyncio
async def test_get_starred_no_uid_returns_empty() -> None:
    transport = _make_fav_transport(uid=None, account_status=404)
    provider = _make_provider(transport, include_unavailable=False)
    try:
        assert await provider.get_starred() == []
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_get_starred_empty_returns_empty() -> None:
    requests: list[httpx.Request] = []
    transport = _make_fav_transport(liked=[], requests=requests)
    provider = _make_provider(transport, include_unavailable=False)
    try:
        assert await provider.get_starred() == []
    finally:
        await provider.close()

    assert [request.url.path for request in requests] == [
        "/account/status",
        "/users/12345/likes/tracks",
    ]


@pytest.mark.asyncio
async def test_star_and_unstar_idempotent() -> None:
    """Повторный star/unstar того же трека не падает."""
    transport = _make_fav_transport()
    provider = _make_provider(transport, include_unavailable=False)
    try:
        await provider.star("yandex:1")
        await provider.star("yandex:1")
        await provider.unstar("yandex:1")
        await provider.unstar("yandex:1")
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_star_and_unstar_unknown_track_404_is_noop() -> None:
    """404 на likes-запись (неизвестный ID) не роняет star/unstar."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/account/status":
            return httpx.Response(
                200,
                json={"result": {"account": {"uid": 12345}}},
                request=request,
            )
        return httpx.Response(
            404,
            json={"error": {"message": "not found", "code": 404}},
            request=request,
        )

    provider = _make_provider(httpx.MockTransport(handler), include_unavailable=False)
    try:
        await provider.star("999")
        await provider.unstar("999")
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_get_starred_skips_unknown_track_id() -> None:
    """Лайк удалённого/неизвестного трека пропускается, остальные остаются."""
    transport = _make_fav_transport(liked=["1", "999", "3"])
    provider = _make_provider(transport, include_unavailable=False)
    try:
        starred = await provider.get_starred()
    finally:
        await provider.close()

    assert [t.id for t in starred] == ["yandex:1", "yandex:3"]


@pytest.mark.asyncio
async def test_get_starred_likes_404_returns_empty() -> None:
    transport = _make_fav_transport(likes_status=404)
    provider = _make_provider(transport, include_unavailable=False)
    try:
        assert await provider.get_starred() == []
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_get_starred_401_raises() -> None:
    """401/token error пробрасывается как YandexAPIError, как в остальном API."""
    transport = _make_fav_transport(likes_status=401)
    provider = _make_provider(transport, include_unavailable=False)
    try:
        with pytest.raises(YandexAPIError) as exc_info:
            await provider.get_starred()
    finally:
        await provider.close()

    assert exc_info.value.code == 401


@pytest.mark.asyncio
async def test_get_starred_batches_tracks_over_limit() -> None:
    """120 лайков резолвятся батчами по 50 через /tracks."""
    liked = [str(index) for index in range(1, 121)]
    tracks = [
        {
            "id": track_id,
            "title": f"Track {track_id}",
            "artists": [{"id": "a1", "name": "Artist"}],
            "albums": [{"id": f"al{track_id}", "title": "Album"}],
            "durationMs": 1000,
        }
        for track_id in liked
    ]
    tracks_by_id = {track["id"]: track for track in tracks}
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/account/status":
            return httpx.Response(
                200,
                json={"result": {"account": {"uid": 12345}}},
                request=request,
            )
        if request.url.path == "/users/12345/likes/tracks":
            return httpx.Response(
                200,
                json={
                    "result": {
                        "library": {
                            "uid": 12345,
                            "revision": 1,
                            "tracks": [
                                {"id": track_id, "albumId": f"al{track_id}"}
                                for track_id in liked
                            ],
                        }
                    }
                },
                request=request,
            )
        if request.url.path == "/tracks":
            wanted = [
                part.split(":", 1)[0]
                for part in request.url.params.get("track-ids", "").split(",")
                if part
            ]
            return httpx.Response(
                200,
                json={"result": [tracks_by_id[track_id] for track_id in wanted]},
                request=request,
            )
        return httpx.Response(404, json={"error": {"code": 404}}, request=request)

    provider = _make_provider(httpx.MockTransport(handler), include_unavailable=False)
    try:
        starred = await provider.get_starred()
    finally:
        await provider.close()

    assert [t.id for t in starred] == [f"yandex:{track_id}" for track_id in liked]
    batch_requests = [r for r in requests if r.url.path == "/tracks"]
    assert len(batch_requests) == 3
    batch_sizes = [len(r.url.params["track-ids"].split(",")) for r in batch_requests]
    assert batch_sizes == [50, 50, 20]


@pytest.mark.asyncio
async def test_get_starred_filters_unavailable() -> None:
    """include_unavailable=False отбрасывает треки с unavailable=True."""
    transport = _make_fav_transport(liked=["1", "2", "3"])
    provider = _make_provider(transport, include_unavailable=False)
    try:
        starred = await provider.get_starred()
        assert [t.id for t in starred] == ["yandex:1", "yandex:3"]
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_get_starred_include_unavailable_returns_all() -> None:
    """include_unavailable=True возвращает и недоступные треки."""
    transport = _make_fav_transport(liked=["1", "2", "3"])
    provider = _make_provider(transport, include_unavailable=True)
    try:
        starred = await provider.get_starred()
        assert [t.id for t in starred] == ["yandex:1", "yandex:2", "yandex:3"]
    finally:
        await provider.close()


def test_provider_declares_starred() -> None:
    assert ProviderFeature.STARRED in YandexProvider.capabilities
    assert "get_starred" in YandexProvider.__dict__
    assert "star" in YandexProvider.__dict__
    assert "unstar" in YandexProvider.__dict__


@pytest.mark.asyncio
async def test_get_lyrics_plain() -> None:
    """Простой текст без меток времени -> Lyrics(synced=False) со строкой без start."""
    transport = _make_transport({"result": {"text": "Hello world"}})
    client = httpx.AsyncClient(transport=transport)
    provider = YandexProvider({"token": "t"}, api_client=client)
    provider._api = YandexAPI("t", client=client)
    try:
        lyrics = await provider.get_lyrics("1")
    finally:
        await provider.close()
    assert lyrics == Lyrics(synced=False, lines=[LyricsLine(text="Hello world")])


@pytest.mark.asyncio
async def test_get_lyrics_synced() -> None:
    """Синхронизированный текст -> строки со start в мс."""
    transport = _make_transport(
        {
            "result": {
                "lines": [
                    {"text": "Hello", "startTimeMs": 1000},
                    {"text": "World", "startTimeMs": 2500},
                ]
            }
        }
    )
    client = httpx.AsyncClient(transport=transport)
    provider = YandexProvider({"token": "t"}, api_client=client)
    provider._api = YandexAPI("t", client=client)
    try:
        lyrics = await provider.get_lyrics("1")
    finally:
        await provider.close()
    assert lyrics == Lyrics(
        synced=True,
        lines=[
            LyricsLine(text="Hello", start=1000),
            LyricsLine(text="World", start=2500),
        ],
    )


@pytest.mark.asyncio
async def test_get_lyrics_not_found() -> None:
    """404 -> None."""
    transport = _make_transport({}, status=404)
    client = httpx.AsyncClient(transport=transport)
    provider = YandexProvider({"token": "t"}, api_client=client)
    provider._api = YandexAPI("t", client=client)
    try:
        assert await provider.get_lyrics("1") is None
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_get_lyrics_plus_only() -> None:
    """Плюс-only (result без текста и строк) -> None."""
    transport = _make_transport({"result": {}})
    client = httpx.AsyncClient(transport=transport)
    provider = YandexProvider({"token": "t"}, api_client=client)
    provider._api = YandexAPI("t", client=client)
    try:
        assert await provider.get_lyrics("1") is None
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_get_lyrics_empty_text() -> None:
    """Пустой текст -> None."""
    transport = _make_transport({"result": {"text": ""}})
    client = httpx.AsyncClient(transport=transport)
    provider = YandexProvider({"token": "t"}, api_client=client)
    provider._api = YandexAPI("t", client=client)
    try:
        assert await provider.get_lyrics("1") is None
    finally:
        await provider.close()


def test_provider_declares_lyrics() -> None:
    """LYRICS объявлен вместе с реальным get_lyrics на самом классе."""
    assert ProviderFeature.LYRICS in YandexProvider.capabilities
    assert YandexProvider.get_lyrics is not MusicProvider.get_lyrics


def test_provider_declares_similar_songs() -> None:
    """SIMILAR_SONGS declared together with a real get_similar_songs override."""
    assert ProviderFeature.SIMILAR_SONGS in YandexProvider.capabilities
    assert YandexProvider.get_similar_songs is not MusicProvider.get_similar_songs


# --- Real API compatibility: covers, metadata, artists, streams, previews ----


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cover_id",
    [
        "av/1/cover",
        "yandex:av/1/cover",
        "cover:av/1/cover",
        "yandex:cover:av/1/cover",
    ],
)
async def test_get_cover_strips_provider_and_cover_prefixes(cover_id: str) -> None:
    captured: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(str(request.url))
        return httpx.Response(200, content=b"cover-bytes", request=request)

    provider = _make_provider(httpx.MockTransport(handler), include_unavailable=False)
    try:
        data = await provider.get_cover(cover_id)
    finally:
        await provider.close()

    assert data == b"cover-bytes"
    assert captured == [
        "https://avatars.yandex.net/get-music-cover/av/1/cover/1000x1000"
    ]


@pytest.mark.asyncio
async def test_get_cover_normalizes_avatar_cover_uri() -> None:
    captured: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(str(request.url))
        return httpx.Response(200, content=b"cover-bytes", request=request)

    provider = _make_provider(httpx.MockTransport(handler), include_unavailable=False)
    try:
        data = await provider.get_cover(
            "yandex:cover:avatars.yandex.net/get-music-content/33216/c6d507c7.p.41075/%%"
        )
    finally:
        await provider.close()

    assert data == b"cover-bytes"
    assert captured == [
        "https://avatars.yandex.net/get-music-content/33216/c6d507c7.p.41075/1000x1000"
    ]


@pytest.mark.asyncio
async def test_get_cover_404_and_empty_return_none() -> None:
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        return httpx.Response(404, content=b"", request=request)

    provider = _make_provider(httpx.MockTransport(handler), include_unavailable=False)
    try:
        assert await provider.get_cover("yandex:cover:missing/%%") is None
        assert await provider.get_cover("") is None
        assert await provider.get_cover("yandex:") is None
    finally:
        await provider.close()

    assert len(requests) == 1


@pytest.mark.asyncio
async def test_get_cover_non_404_error_bubbles() -> None:
    provider = _make_provider(
        httpx.MockTransport(lambda req: httpx.Response(403, content=b"", request=req)),
        include_unavailable=False,
    )
    try:
        with pytest.raises(YandexAPIError) as exc:
            await provider.get_cover("yandex:cover:forbidden/%%")
        assert exc.value.code == 403
    finally:
        await provider.close()


def test_to_track_fills_stream_metadata_defaults() -> None:
    provider = YandexProvider({"token": "t"})
    track = provider._to_track(
        {
            "id": "1",
            "title": "Track One",
            "artists": [{"id": "10", "name": "Artist"}],
            "albums": [
                {
                    "id": "al1",
                    "title": "Album",
                    "coverUri": "avatars.yandex.net/get-music-content/1/%%",
                }
            ],
            "durationMs": 240000,
            "fileSize": 0,
        }
    )

    assert track.codec == "mp3"
    assert track.bitrate == 320_000
    assert track.file_size is None
    assert track.cover_url == ("yandex:cover:avatars.yandex.net/get-music-content/1/%%")


def test_to_track_preserves_explicit_metadata_and_uses_actual_size() -> None:
    provider = YandexProvider({"token": "t"})
    explicit = provider._to_track(
        {
            "id": "1",
            "title": "Explicit",
            "codec": "flac",
            "bitrateInKbps": 1411,
            "fileSize": 999999,
            "downloadInfo": {"fileSize": 123456},
            "durationMs": 1000,
        }
    )
    aac = provider._to_track(
        {"id": "2", "title": "AAC", "codec": "aac", "durationMs": 100000}
    )

    assert explicit.codec == "flac"
    assert explicit.bitrate == 1_411_000
    assert explicit.file_size == 123456
    assert aac.codec == "aac"
    assert aac.bitrate == 192_000
    assert aac.file_size is None


@pytest.mark.parametrize(
    ("raw_quality", "expected_codec", "expected_bitrate"),
    [
        ({"codec": "mp3", "bitrateInKbps": 320}, "mp3", 320_000),
        ({"codec": "aac", "bitrate": 192}, "aac", 192_000),
        ({"codec": "mp3", "bitrate": 320_000}, "mp3", 320_000),
        ({"codec": "mp3", "bitRate": 320_000}, "mp3", 320_000),
        ({"codec": "mp3", "bitRate": 128}, "mp3", 128_000),
        ({"codec": "MPEG", "bitrateInKbps": 128}, "mp3", 128_000),
        ({"codec": "FLAC", "bitrateInKbps": 1411}, "flac", 1_411_000),
        ({"codec": "flac-mp4"}, "flac-mp4", 1_411_000),
        ({"codec": "aac"}, "aac", 192_000),
        ({}, "mp3", 320_000),
        ({"codec": "mp3", "bitrateInKbps": 0}, "mp3", 320_000),
    ],
)
def test_to_track_bitrate_units_and_codec_variants(
    raw_quality: dict[str, Any], expected_codec: str, expected_bitrate: int
) -> None:
    provider = YandexProvider({"token": "t"})
    track = provider._to_track(
        {"id": "1", "title": "T", "durationMs": 100000, **raw_quality}
    )

    assert track.codec == expected_codec
    assert track.bitrate == expected_bitrate
    assert track.file_size is None
    expected_lossless = 1 if expected_codec == "flac" else 0
    assert TrackQuality(bitrate=track.bitrate, codec=track.codec).rank() == (
        expected_lossless,
        expected_bitrate,
    )


def test_to_track_uses_nested_download_info_metadata() -> None:
    provider = YandexProvider({"token": "t"})
    track = provider._to_track(
        {
            "id": "1",
            "title": "T",
            "durationMs": 2000,
            "downloadInfo": {"codec": "mp3", "bitrate": 320, "fileSize": 4321},
        }
    )
    explicit = provider._to_track(
        {
            "id": "2",
            "title": "T",
            "codec": "aac",
            "bitrateInKbps": 192,
            "downloadInfo": {"codec": "mp3", "bitrate": 320},
        }
    )

    assert (track.codec, track.bitrate, track.file_size) == (
        "mp3",
        320_000,
        4321,
    )
    assert (explicit.codec, explicit.bitrate) == ("aac", 192_000)
    assert explicit.file_size is None


def test_to_track_ignores_nominal_file_size_and_duration_estimate() -> None:
    """D-2: nominal fileSize/estimated size must not be reported as actual."""
    provider = YandexProvider({"token": "t"})
    track = provider._to_track(
        {
            "id": "77262023",
            "title": "Nominal",
            "durationMs": 134390,
            "fileSize": 5_375_600,
            "codec": "mp3",
            "bitrateInKbps": 320,
        }
    )

    assert track.file_size is None


@pytest.mark.asyncio
async def test_stream_selection_fixes_nominal_192k_to_actual_320k() -> None:
    """A track nominal AAC 192k must report the stream actually selected (MP3 320k)."""
    streamed: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if "/get-file-info" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "result": {
                        "downloadInfo": {
                            "url": "https://cdn.example/320.mp3",
                            "quality": "lossless",
                            "codec": "mp3",
                            "bitrate": 320,
                            "transport": "raw",
                        }
                    }
                },
                request=request,
            )
        streamed.append(str(request.url))
        return httpx.Response(
            200,
            content=b"audio",
            headers={"Content-Length": "5"},
            request=request,
        )

    provider = _make_stream_provider(httpx.MockTransport(handler))
    try:
        handle = await provider.open_stream("yandex:1")
        await handle.close()
        track = provider._to_track(
            {"id": "1", "title": "Actual 320", "codec": "aac", "durationMs": 100000}
        )
    finally:
        await provider.close()

    assert streamed == ["https://cdn.example/320.mp3"]
    assert (track.codec, track.bitrate) == ("mp3", 320_000)
    assert track.file_size == 5


@pytest.mark.asyncio
async def test_stream_selection_records_download_info_actual_aac() -> None:
    """Legacy download-info selection records the chosen AAC 192k variant."""

    def handler(request: httpx.Request) -> httpx.Response:
        if "/get-file-info" in str(request.url):
            return httpx.Response(404, json={"error": {"code": 404}}, request=request)
        if "/download-info" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "result": [
                        _download_info("aac", 192, "https://cdn.example/192.aac"),
                        _download_info("mp3", 320, "https://cdn.example/320.mp3"),
                    ]
                },
                request=request,
            )
        return httpx.Response(
            200,
            content=b"audio",
            headers={"Content-Length": "5"},
            request=request,
        )

    provider = _make_stream_provider(httpx.MockTransport(handler))
    try:
        handle = await provider.open_stream("yandex:1", quality=Quality.MEDIUM)
        await handle.close()
        track = provider._to_track(
            {"id": "1", "title": "Actual 192", "codec": "mp3", "durationMs": 1000}
        )
    finally:
        await provider.close()

    assert (track.codec, track.bitrate) == ("aac", 192_000)
    assert track.file_size == 5


def test_to_track_map_track_position_from_albums() -> None:
    """track_number/disc_number/total_tracks come from albums[0], not the track."""
    provider = YandexProvider({"token": "t"})
    track = provider._to_track(
        {
            "id": "1",
            "title": "Track One",
            "artists": [{"id": "10", "name": "Artist"}],
            "albums": [
                {
                    "id": "al1",
                    "title": "Album",
                    "trackPosition": {"volume": 2, "index": 5},
                    "trackCount": 12,
                }
            ],
            "durationMs": 240000,
        }
    )

    assert track.track_number == 5
    assert track.disc_number == 2
    assert track.total_tracks == 12


def test_to_track_missing_albums_leave_position_fields_none() -> None:
    provider = YandexProvider({"token": "t"})
    track = provider._to_track(
        {
            "id": "1",
            "title": "No Album",
            "artists": [{"id": "10", "name": "Artist"}],
            "durationMs": 1000,
        }
    )

    assert track.track_number is None
    assert track.disc_number is None
    assert track.total_tracks is None
    # No albums -> falls back to track artists[0].name.
    assert track.album_artist == "Artist"


def test_to_track_missing_trackPosition_leaves_position_fields_none() -> None:
    provider = YandexProvider({"token": "t"})
    track = provider._to_track(
        {
            "id": "1",
            "title": "Track",
            "artists": [{"id": "10", "name": "Artist"}],
            "albums": [
                {
                    "id": "al1",
                    "title": "Album",
                    "trackPosition": None,
                    "trackCount": 7,
                }
            ],
            "durationMs": 1000,
        }
    )

    assert track.track_number is None
    assert track.disc_number is None
    assert track.total_tracks == 7


def test_to_track_album_artist_falls_back_to_track_artist() -> None:
    """album_artist uses albums[0].artists[0].name, then artists[0].name."""
    provider = YandexProvider({"token": "t"})
    track = provider._to_track(
        {
            "id": "1",
            "title": "Compilation",
            "artists": [{"id": "9", "name": "Track Artist"}],
            "albums": [
                {
                    "id": "al1",
                    "title": "Album",
                    "artists": [{"id": "1", "name": "Album Artist"}],
                }
            ],
            "durationMs": 1000,
        }
    )

    assert track.album_artist == "Album Artist"

    track2 = provider._to_track(
        {
            "id": "2",
            "title": "Single",
            "artists": [{"id": "9", "name": "Track Artist"}],
            "albums": [{"id": "al1", "title": "Album"}],
            "durationMs": 1000,
        }
    )

    assert track2.album_artist == "Track Artist"


def test_to_track_explicit_from_search_raw_explicit() -> None:
    provider = YandexProvider({"token": "t"})
    assert (
        provider._to_track(
            {
                "id": "1",
                "title": "T",
                "artists": [{"id": "1", "name": "A"}],
                "explicit": True,
                "durationMs": 1000,
            }
        ).explicit
        is True
    )
    assert (
        provider._to_track(
            {
                "id": "2",
                "title": "T",
                "artists": [{"id": "1", "name": "A"}],
                "explicit": False,
                "durationMs": 1000,
            }
        ).explicit
        is False
    )


def test_to_track_explicit_from_tracks_id_contentwarning_disclaimers() -> None:
    """/tracks/{id} has no explicit key; use contentWarning/disclaimers."""
    provider = YandexProvider({"token": "t"})
    assert (
        provider._to_track(
            {
                "id": "1",
                "title": "T",
                "artists": [{"id": "1", "name": "A"}],
                "contentWarning": "explicit",
                "disclaimers": [],
                "durationMs": 1000,
            }
        ).explicit
        is True
    )
    assert (
        provider._to_track(
            {
                "id": "2",
                "title": "T",
                "artists": [{"id": "1", "name": "A"}],
                "contentWarning": None,
                "disclaimers": ["explicit"],
                "durationMs": 1000,
            }
        ).explicit
        is True
    )
    assert (
        provider._to_track(
            {
                "id": "3",
                "title": "T",
                "artists": [{"id": "1", "name": "A"}],
                "contentWarning": "mild",
                "disclaimers": [],
                "durationMs": 1000,
            }
        ).explicit
        is False
    )


def test_to_track_explicit_prefers_search_field_over_contentwarning() -> None:
    provider = YandexProvider({"token": "t"})
    track = provider._to_track(
        {
            "id": "1",
            "title": "T",
            "artists": [{"id": "1", "name": "A"}],
            "explicit": False,
            "contentWarning": "explicit",
            "disclaimers": ["explicit"],
            "durationMs": 1000,
        }
    )
    assert track.explicit is False


def test_to_track_extra_fields() -> None:
    provider = YandexProvider({"token": "t"})
    track = provider._to_track(
        {
            "id": "1",
            "title": "T",
            "artists": [{"id": "1", "name": "A"}],
            "r128": {"i": -7.07, "tp": 1.48},
            "lyricsAvailable": True,
            "albums": [
                {
                    "id": "al1",
                    "title": "Album",
                    "type": "single",
                    "releaseDate": "2020-10-22T00:00:00+03:00",
                    "labels": [{"id": "1", "name": "Label One"}],
                }
            ],
            "durationMs": 1000,
        }
    )

    assert track.extra == {
        "r128": -7.07,
        "r128_peak": 1.48,
        "lyrics_available": True,
        "album_type": "single",
        "release_date": "2020-10-22T00:00:00+03:00",
        "label": "Label One",
    }


def test_to_track_extra_fields_with_missing_optional() -> None:
    provider = YandexProvider({"token": "t"})
    track = provider._to_track(
        {
            "id": "1",
            "title": "T",
            "artists": [{"id": "1", "name": "A"}],
            "durationMs": 1000,
        }
    )

    assert track.extra == {
        "r128": None,
        "r128_peak": None,
        "lyrics_available": None,
        "album_type": None,
        "release_date": None,
        "label": None,
    }


REAL_TRACK = {
    "id": "64072310",
    "title": "Кино",
    "coverUri": "avatars.yandex.net/get-music-content/2358262/d217c998.a.10252343-1/%%",
    "fileSize": 0,
    "durationMs": 184440,
    "available": True,
    "artists": [{"id": "3892062", "name": "MACAN"}],
    "albums": [
        {
            "id": "10252343",
            "title": "Кино",
            "year": 2020,
            "genre": "rusrap",
        }
    ],
}

REAL_ARTIST = {
    "id": 41075,
    "name": "КИНО",
    "genres": ["rusrock"],
    "cover": {
        "type": "from-artist-photos",
        "uri": "avatars.yandex.net/get-music-content/33216/c6d507c7.p.41075/%%",
        "prefix": "c6d507c7.p.41075/",
    },
    "counts": {
        "tracks": 146,
        "directAlbums": 18,
        "alsoAlbums": 5,
        "alsoTracks": 7,
    },
}


@pytest.mark.asyncio
async def test_search_page_real_results_shape_and_track_metadata() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        type_ = request.url.params.get("type")
        results = [REAL_TRACK] if type_ == "track" else []
        return httpx.Response(
            200,
            json={"result": {f"{type_}s": {"results": results, "total": len(results)}}},
            request=request,
        )

    provider = _make_provider(httpx.MockTransport(handler), include_unavailable=False)
    try:
        result = await provider.search_page(
            "Кино", song_count=5, artist_count=0, album_count=0
        )
    finally:
        await provider.close()

    assert len(result.tracks) == 1
    track = result.tracks[0]
    assert track.id == "yandex:64072310"
    assert track.title == "Кино"
    assert track.codec == "mp3"
    assert track.bitrate == 320_000
    # D-2: no nominal/estimated size is exposed before an actual stream size is known.
    assert track.file_size is None
    assert track.cover_url == (
        "yandex:cover:avatars.yandex.net/get-music-content/"
        "2358262/d217c998.a.10252343-1/%%"
    )


@pytest.mark.asyncio
async def test_search_page_artist_dict_cover_and_counts() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        type_ = request.url.params.get("type")
        results = [REAL_ARTIST] if type_ == "artist" else []
        return httpx.Response(
            200,
            json={"result": {f"{type_}s": {"results": results, "total": len(results)}}},
            request=request,
        )

    provider = _make_provider(httpx.MockTransport(handler), include_unavailable=False)
    try:
        result = await provider.search_page(
            "КИНО", song_count=0, artist_count=1, album_count=0
        )
    finally:
        await provider.close()

    assert len(result.artists) == 1
    artist = result.artists[0]
    assert artist.id == "yandex:41075"
    assert artist.name == "КИНО"
    assert artist.genres == ["rusrock"]
    assert artist.cover_url == (
        "yandex:cover:avatars.yandex.net/get-music-content/33216/c6d507c7.p.41075/%%"
    )
    assert artist.album_count == 23
    assert artist.track_count == 146


def test_artist_counts_missing_are_zero() -> None:
    provider = YandexProvider({"token": "t"})
    artist = provider._artist_from_raw({"id": 1, "name": "No Counts"})
    assert artist is not None
    assert artist.album_count == 0
    assert artist.track_count == 0
    assert artist.cover_url is None


def test_to_track_flac_default_bitrate_and_cover_fallbacks() -> None:
    provider = YandexProvider({"token": "t"})
    track = provider._to_track(
        {
            "id": "1",
            "title": "FLAC default",
            "codec": "flac",
            "durationMs": 1000,
        }
    )
    artist_items = provider._artist_from_raw(
        {
            "id": 2,
            "name": "Items Cover",
            "cover": {"itemsUri": ["avatars.yandex.net/items/%%"]},
        }
    )
    artist_og = provider._artist_from_raw(
        {"id": 3, "name": "OG Cover", "ogImage": "avatars.yandex.net/og/%%"}
    )

    assert track.bitrate == 1_411_000
    assert artist_items is not None
    assert artist_items.cover_url == "yandex:cover:avatars.yandex.net/items/%%"
    assert artist_og is not None
    assert artist_og.cover_url == "yandex:cover:avatars.yandex.net/og/%%"


@pytest.mark.asyncio
async def test_open_stream_empty_track_id_raises() -> None:
    provider = YandexProvider({"token": "t"})
    with pytest.raises(ValueError, match="No download info"):
        await provider.open_stream("yandex:")


@pytest.mark.asyncio
async def test_get_artist_numeric_uses_artist_and_direct_albums() -> None:
    requests: list[tuple[str, dict[str, str]]] = []
    album_a = {
        "id": 1,
        "title": "Album A",
        "year": 2000,
        "genre": "Rock",
        "coverUri": "avatars.yandex.net/cover/a/%%",
        "trackCount": 2,
        "artists": [{"id": 41075, "name": "КИНО"}],
    }
    album_b = {
        "id": 2,
        "title": "Album B",
        "year": 2001,
        "coverUri": "avatars.yandex.net/cover/b/%%",
        "trackCount": 3,
        "artists": [{"id": 41075, "name": "КИНО"}],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append((request.url.path, dict(request.url.params)))
        if request.url.path == "/artists/41075":
            return httpx.Response(
                200, json={"result": {"artist": REAL_ARTIST}}, request=request
            )
        if request.url.path == "/artists/41075/direct-albums":
            return httpx.Response(
                200,
                json={
                    "result": {
                        "albums": [album_a, album_a, {"title": "No id"}, album_b]
                    }
                },
                request=request,
            )
        return httpx.Response(
            404, json={"error": {"message": "not found", "code": 404}}, request=request
        )

    provider = _make_provider(httpx.MockTransport(handler), include_unavailable=False)
    try:
        artist = await provider.get_artist("yandex:41075")
    finally:
        await provider.close()

    assert artist is not None
    assert artist.id == "yandex:41075"
    assert artist.name == "КИНО"
    assert artist.genres == ["rusrock"]
    assert artist.cover_url == (
        "yandex:cover:avatars.yandex.net/get-music-content/33216/c6d507c7.p.41075/%%"
    )
    assert artist.album_count == 23
    assert artist.track_count == 146
    assert [album.id for album in artist.albums] == ["yandex:1", "yandex:2"]
    assert artist.albums[0].title == "Album A"
    assert artist.albums[0].track_count == 2
    assert artist.albums[0].cover_url == "yandex:cover:avatars.yandex.net/cover/a/%%"
    assert requests == [
        ("/artists/41075", {}),
        (
            "/artists/41075/direct-albums",
            {"page": "0", "page-size": "100"},
        ),
    ]


@pytest.mark.asyncio
async def test_get_artist_numeric_404_returns_none_without_albums_fallback() -> None:
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        return httpx.Response(
            404, json={"error": {"message": "not found", "code": 404}}, request=request
        )

    provider = _make_provider(httpx.MockTransport(handler), include_unavailable=False)
    try:
        assert await provider.get_artist("yandex:999") is None
    finally:
        await provider.close()

    assert requests == ["/artists/999"]


@pytest.mark.asyncio
async def test_get_artist_invalid_artist_payload_returns_none() -> None:
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        return httpx.Response(
            200,
            json={"result": {"artist": {"name": "No numeric id"}}},
            request=request,
        )

    provider = _make_provider(httpx.MockTransport(handler), include_unavailable=False)
    try:
        assert await provider.get_artist("yandex:123") is None
    finally:
        await provider.close()

    assert requests == ["/artists/123"]


@pytest.mark.asyncio
async def test_get_artist_direct_albums_404_returns_empty_list() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/artists/41075":
            return httpx.Response(
                200, json={"result": {"artist": REAL_ARTIST}}, request=request
            )
        return httpx.Response(
            404, json={"error": {"message": "not found", "code": 404}}, request=request
        )

    provider = _make_provider(httpx.MockTransport(handler), include_unavailable=False)
    try:
        artist = await provider.get_artist("41075")
    finally:
        await provider.close()

    assert artist is not None
    assert artist.albums == []
    assert artist.album_count == 23


@pytest.mark.asyncio
async def test_open_stream_resolves_download_info_xml_url() -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/tracks/1/download-info":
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
            return httpx.Response(
                200,
                content=(
                    b"<download-info><host>strm.example</host>"
                    b"<path>abc/file.mp3</path><ts>1700000000</ts>"
                    b"<s>sig</s></download-info>"
                ),
                request=request,
            )
        requested.append(str(request.url))
        return httpx.Response(
            200,
            content=b"audio-bytes",
            headers={"content-length": "11"},
            request=request,
        )

    provider = _make_provider(httpx.MockTransport(handler), include_unavailable=False)
    try:
        handle = await provider.open_stream("yandex:1")
    finally:
        await provider.close()

    chunks = [chunk async for chunk in handle]
    assert b"".join(chunks) == b"audio-bytes"
    assert handle.content_type == "audio/mpeg"
    assert "/get-file-info" in requested[0]
    assert requested[-1] == (
        "https://strm.example/get-mp3/sig/1700000000/abc/file.mp3?trackId=1"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "download_info",
    [
        pytest.param(
            {
                "codec": "mp3",
                "bitrate": None,
                "preview": False,
                "downloadInfoUrl": "https://dl.example/info.xml",
            },
            id="limited-account-single-dict",
        ),
        pytest.param(
            [
                {
                    "codec": "mp3",
                    "bitrate": None,
                    "preview": False,
                    "downloadInfoUrl": "https://dl.example/info.xml",
                }
            ],
            id="limited-account-list",
        ),
        pytest.param(
            [
                {
                    "codec": "mp3",
                    "bitrateInKbps": 128,
                    "preview": True,
                    "downloadInfoUrl": "https://dl.example/info.xml",
                }
            ],
            id="explicit-preview",
        ),
    ],
)
async def test_open_stream_preview_only_raises_and_logs(
    download_info: Any, caplog: pytest.LogCaptureFixture
) -> None:
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        return httpx.Response(200, json={"result": download_info}, request=request)

    provider = _make_provider(httpx.MockTransport(handler), include_unavailable=False)
    caplog.set_level(logging.WARNING, logger="subshim_provider_yandex.provider")
    try:
        with pytest.raises(PreviewStreamError, match="Preview-only stream") as exc:
            await provider.open_stream("yandex:1")
    finally:
        await provider.close()

    assert exc.value.code == 0
    assert "Yandex Music Plus" in exc.value.message
    assert "/get-file-info" in requests[0]
    assert requests[-1] == "https://api.music.yandex.net/tracks/1/download-info"
    assert "preview-only" in caplog.text.lower()


@pytest.mark.asyncio
async def test_open_stream_preview_redirect_raises_and_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        if request.url.path == "/tracks/1/download-info":
            return httpx.Response(
                200,
                json={
                    "result": [
                        {
                            "codec": "mp3",
                            "bitrateInKbps": 320,
                            "preview": False,
                            "directLink": "https://cdn.example/start.mp3",
                        }
                    ]
                },
                request=request,
            )
        if str(request.url) == "https://cdn.example/start.mp3":
            return httpx.Response(
                302,
                headers={"Location": "https://cdn.example/preview.mp3"},
                request=request,
            )
        return httpx.Response(
            200,
            content=b"preview-audio",
            headers={"content-length": "13"},
            request=request,
        )

    provider = _make_provider(httpx.MockTransport(handler), include_unavailable=False)
    caplog.set_level(logging.WARNING, logger="subshim_provider_yandex.provider")
    try:
        with pytest.raises(PreviewStreamError, match="Preview-only stream"):
            await provider.open_stream("yandex:1")
    finally:
        await provider.close()

    # Сначала get_file_info, затем download-info, редирект на превью.
    assert "/get-file-info" in requested[0]
    assert requested[1:] == [
        "https://api.music.yandex.net/tracks/1/download-info",
        "https://cdn.example/start.mp3",
        "https://cdn.example/preview.mp3",
    ]
    assert "preview-only" in caplog.text.lower()


@pytest.mark.asyncio
async def test_open_stream_mixed_preview_and_full_entries_selects_full() -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/tracks/1/download-info":
            return httpx.Response(
                200,
                json={
                    "result": [
                        {
                            "codec": "mp3",
                            "bitrateInKbps": 128,
                            "preview": True,
                            "downloadInfoUrl": "https://dl.example/p.xml",
                        },
                        {
                            "codec": "mp3",
                            "bitrateInKbps": 320,
                            "preview": False,
                            "directLink": "https://cdn.example/full.mp3",
                        },
                    ]
                },
                request=request,
            )
        requested.append(str(request.url))
        return httpx.Response(200, content=b"full-audio", request=request)

    provider = _make_provider(httpx.MockTransport(handler), include_unavailable=False)
    try:
        handle = await provider.open_stream("yandex:1")
    finally:
        await provider.close()

    chunks = [chunk async for chunk in handle]
    assert b"".join(chunks) == b"full-audio"
    assert "/get-file-info" in requested[0]
    assert requested[-1] == "https://cdn.example/full.mp3"


TRACK1_PROVIDER = {
    "id": "1",
    "title": "Track One",
    "artists": [{"id": "100", "name": "Artist One"}],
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

TRACK2_PROVIDER = {
    "id": "2",
    "title": "Track Two",
    "artists": [{"id": "200", "name": "Artist Two"}],
    "albums": [],
    "durationMs": 180000,
    "trackPosition": 2,
    "explicit": True,
}


@pytest.mark.asyncio
async def test_get_track_artist_id_and_album_id_no_prefix() -> None:
    """Patch 9: _to_track передаёт artist_id/album_id без префикса провайдера."""
    transport = _make_multi_transport({"/tracks/1": {"result": [TRACK1_PROVIDER]}})
    provider = _make_provider(transport, include_unavailable=False)
    try:
        track = await provider.get_track("1")
    finally:
        await provider.close()

    assert track is not None
    assert track.id == "yandex:1"
    assert track.artist_id == "100"
    assert track.album_id == "al1"


@pytest.mark.asyncio
async def test_get_track_no_artist_or_album_ids() -> None:
    """Если нет артиста или альбома — id равны None."""
    raw = {"id": "2", "title": "Track Two", "artists": [], "albums": []}
    transport = _make_multi_transport({"/tracks/2": {"result": [raw]}})
    provider = _make_provider(transport, include_unavailable=False)
    try:
        track = await provider.get_track("2")
    finally:
        await provider.close()

    assert track is not None
    assert track.id == "yandex:2"
    assert track.artist_id is None
    assert track.album_id is None


@pytest.mark.asyncio
async def test_get_similar_songs_for_track() -> None:
    """Patch 11: yandex:track:ID -> похожие к треку."""
    transport = _make_multi_transport(
        {"/tracks/1/similar": {"result": {"similarTracks": [TRACK2_PROVIDER]}}}
    )
    provider = _make_provider(transport, include_unavailable=False)
    try:
        tracks = await provider.get_similar_songs("yandex:track:1")
    finally:
        await provider.close()

    assert len(tracks) == 1
    assert tracks[0].id == "yandex:2"


@pytest.mark.asyncio
async def test_get_similar_songs_for_album() -> None:
    """Patch 11: yandex:album:ID -> похожие к первому треку альбома."""
    transport = _make_multi_transport(
        {
            "/albums/al1/with-tracks": {"result": ALBUM},
            "/tracks/1/similar": {"result": {"similarTracks": [TRACK2_PROVIDER]}},
        }
    )
    provider = _make_provider(transport, include_unavailable=False)
    try:
        tracks = await provider.get_similar_songs("yandex:album:al1")
    finally:
        await provider.close()

    assert len(tracks) == 1
    assert tracks[0].id == "yandex:2"


@pytest.mark.asyncio
async def test_get_similar_songs_for_artist() -> None:
    """Patch 11: yandex:artist:ID -> собственные треки артиста."""
    transport = _make_multi_transport(
        {
            "/artists/a1/tracks": {
                "result": {"tracks": [TRACK1_PROVIDER, TRACK2_PROVIDER]}
            }
        }
    )
    provider = _make_provider(transport, include_unavailable=False)
    try:
        tracks = await provider.get_similar_songs("yandex:artist:a1")
    finally:
        await provider.close()

    assert len(tracks) == 2
    assert tracks[0].id == "yandex:1"
    assert tracks[1].id == "yandex:2"


@pytest.mark.asyncio
async def test_get_similar_songs_unknown_kind_treats_as_track() -> None:
    """Безопознанный префикс — как трек."""
    transport = _make_multi_transport(
        {"/tracks/1/similar": {"result": {"similarTracks": []}}}
    )
    provider = _make_provider(transport, include_unavailable=False)
    try:
        tracks = await provider.get_similar_songs("yandex:1")
    finally:
        await provider.close()

    assert tracks == []


@pytest.mark.asyncio
async def test_get_similar_songs_adr_0028_native_even_when_empty() -> None:
    """ADR-0028 contract: declared capability + override is native, never relayed.

    The provider declares ``ProviderFeature.SIMILAR_SONGS`` and overrides
    ``get_similar_songs`` on the class itself, so core >= 1.3.0 serves
    getSimilarSongs/getSimilarSongs2 natively — calling the provider directly and
    returning its result as-is, even when it returns ``[]`` (no fallback to
    relay/empty).
    """
    assert ProviderFeature.SIMILAR_SONGS in YandexProvider.capabilities
    assert YandexProvider.get_similar_songs is not MusicProvider.get_similar_songs

    transport = _make_multi_transport(
        {"/tracks/1/similar": {"result": {"similarTracks": []}}}
    )
    provider = _make_provider(transport, include_unavailable=False)
    try:
        tracks = await provider.get_similar_songs("yandex:track:1")
    finally:
        await provider.close()

    # Native path: the provider is called directly and its ``[]`` is returned
    # verbatim (never converted into a relay).
    assert tracks == []


PERSONAL_LANDING_RAW = {
    "result": {
        "blocks": [
            {
                "type": "personal-playlists",
                "entities": [
                    {
                        "data": {
                            "data": {
                                "uid": 12345,
                                "kind": 7,
                                "title": "Duplicate of account playlist",
                            }
                        }
                    },
                    {
                        "data": {
                            "data": {
                                "uid": 12345,
                                "kind": 100,
                                "title": "Плейлист дня",
                            }
                        }
                    },
                    {
                        "data": {
                            "data": {
                                "uid": 12345,
                                "kind": 100,
                                "title": "Duplicate personal playlist",
                            }
                        }
                    },
                    {"data": {"data": {"uid": 12345, "kind": 101}}},
                ],
            },
            {
                "type": "other",
                "entities": [
                    {"data": {"data": {"uid": 1, "kind": 2, "title": "Ignored"}}}
                ],
            },
        ]
    }
}


@pytest.mark.asyncio
async def test_get_playlists_merges_personal_and_deduplicates() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        path = request.url.path
        if path == "/account/status":
            return httpx.Response(
                200,
                json={"result": {"account": {"uid": 12345}}},
                request=request,
            )
        if path == "/users/12345/playlists/list":
            return httpx.Response(
                200, json={"result": ACTUAL_LIST_RAW}, request=request
            )
        if path == "/landing3":
            return httpx.Response(200, json=PERSONAL_LANDING_RAW, request=request)
        return httpx.Response(
            404,
            json={"error": {"message": "not found", "code": 404}},
            request=request,
        )

    provider = _make_provider(httpx.MockTransport(handler), include_unavailable=False)
    try:
        playlists = await provider.get_playlists()
    finally:
        await provider.close()

    assert [p.id for p in playlists] == [
        "yandex:12345:7",
        "yandex:12345:8",
        "yandex:12345:100",
    ]
    personal = playlists[2]
    assert personal.provider == "yandex"
    assert personal.name == "Плейлист дня"
    assert personal.owner == "12345"
    assert personal.public is False
    assert personal.song_count == 0
    assert personal.duration_seconds == 0
    assert personal.entries == []
    landing_requests = [r for r in requests if r.url.path == "/landing3"]
    assert len(landing_requests) == 1
    assert landing_requests[0].url.params.get("blocks") == "personal-playlists"


@pytest.mark.asyncio
async def test_get_playlists_personal_error_keeps_existing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger="subshim_provider_yandex.provider")

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/account/status":
            return httpx.Response(
                200,
                json={"result": {"account": {"uid": 12345}}},
                request=request,
            )
        if path == "/users/12345/playlists/list":
            return httpx.Response(
                200, json={"result": ACTUAL_LIST_RAW}, request=request
            )
        return httpx.Response(
            404,
            json={"error": {"message": "not found", "code": 404}},
            request=request,
        )

    provider = _make_provider(httpx.MockTransport(handler), include_unavailable=False)
    try:
        playlists = await provider.get_playlists()
    finally:
        await provider.close()

    assert [p.id for p in playlists] == ["yandex:12345:7", "yandex:12345:8"]
    assert "yandex_personal_playlists_failed" in caplog.text


def _make_folder_transport(
    routes: dict[tuple[str, str | None], dict[str, Any]],
    requests: list[httpx.Request] | None = None,
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if requests is not None:
            requests.append(request)
        path = request.url.path
        body = routes.get((path, request.url.params.get("blocks")))
        if body is None:
            body = routes.get((path, None))
        if body is None:
            return httpx.Response(
                404,
                json={"error": {"message": "not found", "code": 404}},
                request=request,
            )
        return httpx.Response(200, json=body, request=request)

    return httpx.MockTransport(handler)


@pytest.mark.asyncio
@pytest.mark.parametrize("node", ["root", "", "  "])
async def test_get_folder_root_returns_virtual_tree(node: str) -> None:
    provider = _make_provider(_make_multi_transport({}), include_unavailable=False)
    try:
        folder = await provider.get_folder(node)
    finally:
        await provider.close()

    assert folder is not None
    assert folder["name"] == "Yandex Music"
    assert [f["id"] for f in folder["folders"]] == [
        "waves",
        "catalog",
        "collection",
        "pinned",
        "history",
    ]
    assert folder["tracks"] == []
    assert folder["albums"] == []


@pytest.mark.asyncio
async def test_get_folder_waves_lists_wave_and_user_stations() -> None:
    requests: list[httpx.Request] = []
    transport = _make_folder_transport(
        {
            ("/rotor/stations/list", None): {
                "result": [
                    {
                        "station": {
                            "id": {"type": "user", "tag": "onyourwave"},
                            "name": "Default wave",
                        }
                    },
                    {
                        "station": {
                            "id": {"type": "user", "tag": "road"},
                            "name": "Road",
                        }
                    },
                    {
                        "station": {
                            "id": {"type": "artist", "tag": "artist1"},
                            "name": "Artist station",
                        }
                    },
                    {
                        "station": {
                            "id": {"type": "user", "tag": ""},
                            "name": "No tag",
                        }
                    },
                ]
            }
        },
        requests,
    )
    provider = _make_provider(transport, include_unavailable=False)
    try:
        folder = await provider.get_folder("waves")
    finally:
        await provider.close()

    assert folder is not None
    assert folder["name"] == "Мои волны"
    assert folder["folders"] == [
        {"id": "wave:user:onyourwave", "name": "Моя волна"},
        {"id": "wave:user:road", "name": "Road"},
    ]
    assert folder["tracks"] == []
    assert folder["albums"] == []
    assert any(r.url.path == "/rotor/stations/list" for r in requests)


@pytest.mark.asyncio
async def test_get_folder_waves_degrades_when_stations_fail(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger="subshim_provider_yandex.provider")
    provider = _make_provider(_make_multi_transport({}), include_unavailable=False)
    try:
        folder = await provider.get_folder("waves")
    finally:
        await provider.close()

    assert folder is not None
    assert folder["folders"] == [{"id": "wave:user:onyourwave", "name": "Моя волна"}]
    assert "yandex_stations_list_failed" in caplog.text


@pytest.mark.asyncio
async def test_get_folder_wave_returns_rotor_station_tracks() -> None:
    requests: list[httpx.Request] = []
    transport = _make_folder_transport(
        {
            ("/rotor/station/user:onyourwave/tracks", None): {
                "result": {
                    "sequence": [
                        {"track": RAW_TRACKS[0]},
                        {"track": RAW_TRACKS[2]},
                        {"track": None},
                        "junk",
                    ]
                }
            }
        },
        requests,
    )
    provider = _make_provider(transport, include_unavailable=False)
    try:
        folder = await provider.get_folder("wave:user:onyourwave")
    finally:
        await provider.close()

    assert folder is not None
    assert folder["name"] == "Волна"
    assert [t.id for t in folder["tracks"]] == ["yandex:1", "yandex:3"]
    assert folder["folders"] == []
    assert folder["albums"] == []
    track_requests = [
        r for r in requests if r.url.path == "/rotor/station/user:onyourwave/tracks"
    ]
    assert len(track_requests) == 1
    assert track_requests[0].url.params.get("settings2") == "true"


@pytest.mark.asyncio
@pytest.mark.parametrize("node", ["pl:12345:7", "pl:7"])
async def test_get_folder_playlist_returns_tracks(node: str) -> None:
    provider = _make_provider(
        _make_actual_playlist_transport(), include_unavailable=False
    )
    try:
        folder = await provider.get_folder(node)
    finally:
        await provider.close()

    assert folder is not None
    assert folder["name"] == "Actual Playlist"
    assert [t.id for t in folder["tracks"]] == ["yandex:1"]
    assert folder["folders"] == []
    assert folder["albums"] == []


@pytest.mark.asyncio
async def test_get_folder_playlist_missing_returns_none() -> None:
    provider = _make_provider(
        _make_actual_playlist_transport(), include_unavailable=False
    )
    try:
        assert await provider.get_folder("pl:12345:99") is None
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_get_folder_pinned_returns_starred() -> None:
    provider = _make_provider(_make_fav_transport(), include_unavailable=False)
    try:
        folder = await provider.get_folder("pinned")
    finally:
        await provider.close()

    assert folder is not None
    assert folder["name"] == "Закреплённое"
    assert [t.id for t in folder["tracks"]] == ["yandex:1", "yandex:3"]
    assert folder["folders"] == []
    assert folder["albums"] == []


@pytest.mark.asyncio
async def test_get_folder_history_deduplicates_and_caps_at_50() -> None:
    requests: list[httpx.Request] = []

    def history_entry(track_id: str) -> dict[str, Any]:
        return {
            "data": {
                "fullModel": {
                    "id": track_id,
                    "title": f"History {track_id}",
                    "artists": [{"id": "a1", "name": "Artist One"}],
                    "albums": [],
                    "durationMs": 120000,
                }
            }
        }

    track_entries = [history_entry("1"), history_entry("1")] + [
        history_entry(str(index)) for index in range(2, 56)
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "result": {
                    "historyTabs": [
                        {"items": [{"tracks": track_entries}, "junk"]},
                    ]
                }
            },
            request=request,
        )

    provider = _make_provider(httpx.MockTransport(handler), include_unavailable=False)
    try:
        folder = await provider.get_folder("history")
    finally:
        await provider.close()

    assert folder is not None
    assert folder["name"] == "История прослушиваний"
    assert len(folder["tracks"]) == 50
    ids = [t.id for t in folder["tracks"]]
    assert len(set(ids)) == 50
    assert ids[:3] == ["yandex:1", "yandex:2", "yandex:3"]
    assert folder["folders"] == []
    assert folder["albums"] == []
    assert len(requests) == 1
    assert requests[0].url.path == "/music-history"
    assert requests[0].url.params.get("fullModelsCount") == "50"
    assert requests[0].url.params.get("page") == "0"


@pytest.mark.asyncio
async def test_get_folder_catalog_lists_sections() -> None:
    provider = _make_provider(_make_multi_transport({}), include_unavailable=False)
    try:
        folder = await provider.get_folder("catalog")
    finally:
        await provider.close()

    assert folder is not None
    assert folder["name"] == "Каталог музыки"
    assert folder["folders"] == [
        {"id": "catalog:new-releases", "name": "Новые релизы"},
        {"id": "catalog:new-playlists", "name": "Популярные плейлисты"},
        {"id": "catalog:chart", "name": "Чарт"},
    ]
    assert folder["tracks"] == []
    assert folder["albums"] == []


@pytest.mark.asyncio
async def test_get_folder_catalog_chart_returns_tracks() -> None:
    transport = _make_folder_transport(
        {
            ("/landing3", "chart"): {
                "result": {
                    "blocks": [
                        {
                            "type": "chart",
                            "entities": [
                                {"data": {"track": RAW_TRACKS[0]}},
                                {"data": {"track": RAW_TRACKS[2]}},
                            ],
                        }
                    ]
                }
            }
        }
    )
    provider = _make_provider(transport, include_unavailable=False)
    try:
        folder = await provider.get_folder("catalog:chart")
    finally:
        await provider.close()

    assert folder is not None
    assert folder["name"] == "Чарт"
    assert [t.id for t in folder["tracks"]] == ["yandex:1", "yandex:3"]
    assert folder["folders"] == []
    assert folder["albums"] == []


@pytest.mark.asyncio
async def test_get_folder_catalog_new_releases_skips_missing_albums() -> None:
    transport = _make_folder_transport(
        {
            ("/landing3", "new-releases"): {
                "result": {
                    "blocks": [
                        {
                            "type": "new-releases",
                            "entities": [
                                {"data": {"id": "al1"}},
                                {"data": {"id": "missing"}},
                                {"data": {}},
                            ],
                        }
                    ]
                }
            },
            ("/albums/al1/with-tracks", None): {"result": ALBUM},
        }
    )
    provider = _make_provider(transport, include_unavailable=False)
    try:
        folder = await provider.get_folder("catalog:new-releases")
    finally:
        await provider.close()

    assert folder is not None
    assert folder["name"] == "Новые релизы"
    assert [a.id for a in folder["albums"]] == ["yandex:al1"]
    assert folder["folders"] == []
    assert folder["tracks"] == []


@pytest.mark.asyncio
async def test_get_folder_catalog_new_playlists_lists_folders() -> None:
    transport = _make_folder_transport(
        {
            ("/landing3", "new-playlists"): {
                "result": {
                    "blocks": [
                        {
                            "type": "new-playlists",
                            "entities": [
                                {
                                    "data": {
                                        "owner": {"uid": 12345},
                                        "kind": 7,
                                        "title": "Mix",
                                    }
                                },
                                {
                                    "data": {
                                        "uid": 12345,
                                        "kind": 8,
                                        "name": "Named Mix",
                                    }
                                },
                                {"data": {"uid": 12345, "kind": 9}},
                                {"data": {"uid": 12345, "title": "No kind"}},
                            ],
                        }
                    ]
                }
            }
        }
    )
    provider = _make_provider(transport, include_unavailable=False)
    try:
        folder = await provider.get_folder("catalog:new-playlists")
    finally:
        await provider.close()

    assert folder is not None
    assert folder["name"] == "Популярные плейлисты"
    assert folder["folders"] == [
        {"id": "pl:12345:7", "name": "Mix"},
        {"id": "pl:12345:8", "name": "Named Mix"},
    ]
    assert folder["tracks"] == []
    assert folder["albums"] == []


@pytest.mark.asyncio
async def test_get_folder_collection_lists_playlists() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/account/status":
            return httpx.Response(
                200,
                json={"result": {"account": {"uid": 12345}}},
                request=request,
            )
        if path == "/users/12345/playlists/list":
            return httpx.Response(
                200, json={"result": ACTUAL_LIST_RAW}, request=request
            )
        if path == "/landing3":
            return httpx.Response(200, json={"result": {"blocks": []}}, request=request)
        return httpx.Response(
            404,
            json={"error": {"message": "not found", "code": 404}},
            request=request,
        )

    provider = _make_provider(httpx.MockTransport(handler), include_unavailable=False)
    try:
        folder = await provider.get_folder("collection")
    finally:
        await provider.close()

    assert folder is not None
    assert folder["name"] == "Коллекция"
    assert folder["folders"] == [
        {"id": "pl:12345:7", "name": "Actual Playlist"},
        {"id": "pl:12345:8", "name": "Empty"},
    ]
    assert folder["tracks"] == []
    assert folder["albums"] == []


@pytest.mark.asyncio
async def test_get_folder_unknown_node_returns_none() -> None:
    provider = _make_provider(_make_multi_transport({}), include_unavailable=False)
    try:
        assert await provider.get_folder("unknown") is None
    finally:
        await provider.close()


# Raw shape observed for Yandex audiocourse/podcast items (track 66853678):
# track and album both have artists: [], authors are not exposed as a
# dedicated entity; album title/label describe the course.
AUDIOCOURSE_TRACK = {
    "id": "66853678",
    "title": "Урок 1 — Настроиться на продуктивный день утром",
    "type": "podcast-episode",
    "artists": [],
    "albums": [
        {
            "id": 10935633,
            "title": "Увеличение продуктивности",
            "type": "podcast",
            "metaType": "podcast",
            "year": 2020,
            "releaseDate": "2020-06-02T00:00:00+03:00",
            "artists": [],
            "labels": [{"id": 2615544, "name": "Яндекс Музыка"}],
            "trackCount": 5,
            "trackPosition": {"volume": 1, "index": 5},
            "shortDescription": "Курс медитаций для концентрации от FITMOST",
        }
    ],
    "durationMs": 551480,
}


def test_to_track_audiocourse_fallback_artist_non_empty() -> None:
    provider = YandexProvider({"token": "t"})
    track = provider._to_track(AUDIOCOURSE_TRACK)
    assert track.album == "Увеличение продуктивности"
    assert track.album_id == "10935633"
    assert track.track_number == 5
    assert track.disc_number == 1
    assert track.total_tracks == 5
    assert track.year == 2020
    assert track.artist == "Увеличение продуктивности"
    assert track.artist_id is None
    assert track.album_artist == "Увеличение продуктивности"


def test_to_track_uses_album_artists_when_track_artists_empty() -> None:
    raw = {
        "id": "900",
        "title": "Chapter 1",
        "artists": [],
        "albums": [
            {
                "id": 800,
                "title": "Sample Audiobook",
                "type": "audiobook",
                "metaType": "podcast",
                "artists": [
                    {"id": 81, "name": "Book Author"},
                    {"id": 82, "name": "Co-Author"},
                ],
            }
        ],
    }
    provider = YandexProvider({"token": "t"})
    track = provider._to_track(raw)
    assert track.artist == "Book Author, Co-Author"
    assert track.artist_id == "81"
    assert track.album_artist == "Book Author, Co-Author"


def test_to_track_missing_artists_without_metadata_uses_unknown_artist() -> None:
    provider = YandexProvider({"token": "t"})
    track = provider._to_track({"id": "1", "title": "Mystery"})
    assert track.artist == "Unknown Artist"
    assert track.artist_id is None
    assert track.album_artist == "Unknown Artist"


@pytest.mark.asyncio
async def test_get_track_audiocourse_artist_not_empty() -> None:
    transport = _make_transport({"result": [AUDIOCOURSE_TRACK]})
    provider = _make_provider(transport)
    try:
        track = await provider.get_track("yandex:66853678")
    finally:
        await provider.close()

    assert track is not None
    assert track.album == "Увеличение продуктивности"
    assert track.album_id == "10935633"
    assert track.track_number == 5
    assert track.disc_number == 1
    assert track.total_tracks == 5
    assert track.year == 2020
    assert track.artist == "Увеличение продуктивности"
    assert track.artist_id is None


@pytest.mark.asyncio
async def test_get_album_audiocourse_propagates_artist_to_tracks() -> None:
    raw_album = {
        "id": 10935633,
        "title": "Увеличение продуктивности",
        "type": "podcast",
        "metaType": "podcast",
        "artists": [],
        "labels": [{"id": 2615544, "name": "Яндекс Музыка"}],
        "trackCount": 1,
        "volumes": [
            [
                {
                    "id": "66853678",
                    "title": "Урок 1",
                    "type": "podcast-episode",
                    "artists": [],
                    "albums": [],
                    "durationMs": 551480,
                }
            ]
        ],
    }
    provider = _make_provider(_make_transport({"result": raw_album}))
    try:
        album = await provider.get_album("yandex:10935633")
    finally:
        await provider.close()

    assert album is not None
    assert album.artist == "Увеличение продуктивности"
    assert album.artist_id is None
    assert len(album.tracks) == 1
    assert album.tracks[0].artist == "Увеличение продуктивности"
    assert album.tracks[0].artist_id is None


@pytest.mark.asyncio
async def test_get_album_propagates_album_artist_id_to_artistless_tracks() -> None:
    raw_album = {
        "id": 800,
        "title": "Sample Audiobook",
        "type": "audiobook",
        "artists": [{"id": 81, "name": "Book Author"}],
        "trackCount": 1,
        "volumes": [
            [
                {
                    "id": "900",
                    "title": "Chapter 1",
                    "artists": [],
                    "albums": [],
                }
            ]
        ],
    }
    provider = _make_provider(_make_transport({"result": raw_album}))
    try:
        album = await provider.get_album("yandex:800")
    finally:
        await provider.close()

    assert album is not None
    assert album.artist == "Book Author"
    assert album.artist_id == "yandex:81"
    assert album.tracks[0].artist == "Book Author"
    assert album.tracks[0].artist_id == "81"


@pytest.mark.asyncio
async def test_get_playlist_audiocourse_track_artist_not_empty() -> None:
    raw_playlist = {
        "id": "pl1",
        "title": "Courses",
        "trackCount": 1,
        "owner": {"uid": 12345},
        "tracks": [AUDIOCOURSE_TRACK],
    }
    transport = _make_multi_transport(
        {"/playlists/pl1/with-tracks": {"result": raw_playlist}}
    )
    provider = _make_provider(transport)
    try:
        playlist = await provider.get_playlist("pl1")
    finally:
        await provider.close()

    assert playlist is not None
    assert playlist.entries[0].artist == "Увеличение продуктивности"
    assert playlist.entries[0].artist_id is None


@pytest.mark.asyncio
async def test_search_all_and_search_page_audiocourse_artists_not_empty() -> None:
    transport = _make_transport({"result": {"tracks": {"items": [AUDIOCOURSE_TRACK]}}})
    provider = _make_provider(transport)
    try:
        all_result = await provider.search_all("course", limit=5)
    finally:
        await provider.close()

    assert all_result.tracks[0].artist == "Увеличение продуктивности"
    assert all_result.albums[0].artist == "Увеличение продуктивности"

    def handler(request: httpx.Request) -> httpx.Response:
        type_ = request.url.params.get("type")
        if type_ == "track":
            section = {"tracks": {"results": [AUDIOCOURSE_TRACK]}}
        elif type_ == "album":
            section = {
                "albums": {
                    "results": [
                        {
                            "id": 10935633,
                            "title": "Увеличение продуктивности",
                            "artists": [],
                        }
                    ]
                }
            }
        else:
            section = {"artists": {"results": []}}
        return httpx.Response(200, json={"result": section}, request=request)

    provider = _make_provider(httpx.MockTransport(handler))
    try:
        page = await provider.search_page(
            "course", song_count=5, artist_count=0, album_count=5
        )
    finally:
        await provider.close()

    assert page.tracks[0].artist == "Увеличение продуктивности"
    assert page.albums[0].artist == "Увеличение продуктивности"


# Live shape for catalog track 50940521: artist entities are present, but
# albums is empty and there is no metaData/ugcArtistName.
ALBUM_LESS_TRACK = {
    "id": "50940521",
    "title": "I Got 5 On It",
    "version": "Tethered Mix from US",
    "type": "music",
    "available": False,
    "artists": [
        {"id": 2616084, "name": "Michael Abels"},
        {"id": 36706, "name": "Luniz"},
        {"id": 12866, "name": "Michael Marshall"},
    ],
    "albums": [],
    "trackSharingFlag": "COVER_ONLY",
    "trackSource": "OWN",
    "error": "no-rights",
}

# Generic user-upload shape: albums is empty, but structured metaData and
# ugcArtistName carry the album/position/artist fallback values.
UGC_TRACK = {
    "id": "1001",
    "title": "User Upload",
    "artists": [],
    "albums": [],
    "metaData": {
        "album": "Changes",
        "number": 12,
        "volume": 2,
        "year": 2007,
        "genre": "Pop - Punk",
    },
    "ugcArtistName": "Vanilla Sky",
    "trackSource": "UGC",
}


def test_to_track_populated_album_and_artists_lists() -> None:
    provider = YandexProvider({"token": "t"})
    raw = {
        "id": "1",
        "title": "Song",
        "artists": [{"id": 100, "name": "Artist One"}],
        "albums": [
            {
                "id": 200,
                "title": "Album One",
                "trackPosition": {"volume": 2, "index": 3},
            }
        ],
        "metaData": {
            "album": "Metadata Album",
            "number": 4,
            "volume": 1,
            "year": 2018,
            "genre": "Indie",
        },
    }
    track = provider._to_track(raw)
    assert (track.album, track.album_id) == ("Album One", "200")
    assert (track.track_number, track.disc_number) == (3, 2)
    assert (track.year, track.genre) == (2018, "Indie")
    assert (track.artist, track.artist_id) == ("Artist One", "100")
    assert track.album_artist == "Artist One"


def test_to_track_ugc_metadata_fallback() -> None:
    provider = YandexProvider({"token": "t"})
    track = provider._to_track(UGC_TRACK)
    assert (track.album, track.album_id) == ("Changes", None)
    assert (track.track_number, track.disc_number) == (12, 2)
    assert (track.year, track.genre) == (2007, "Pop - Punk")
    assert (track.artist, track.artist_id) == ("Vanilla Sky", None)
    assert track.album_artist == "Vanilla Sky"

    no_artist = provider._to_track({**UGC_TRACK, "ugcArtistName": "   "})
    assert (no_artist.album, no_artist.artist) == ("Changes", "Changes")


def test_to_track_album_less_catalog_track_keeps_album_fields_none() -> None:
    provider = YandexProvider({"token": "t"})
    track = provider._to_track(ALBUM_LESS_TRACK)
    assert track.title == "I Got 5 On It"
    assert track.album is None
    assert track.album_id is None
    assert track.track_number is None
    assert track.disc_number is None
    assert track.total_tracks is None
    assert track.year is None
    assert track.genre is None
    assert track.artist == "Michael Abels, Luniz, Michael Marshall"
    assert track.artist_id == "2616084"
    assert track.album_artist == "Michael Abels, Luniz, Michael Marshall"


@pytest.mark.parametrize(
    "raw",
    [
        {"id": "1", "title": "Mystery"},
        {
            "id": "2",
            "title": "Malformed",
            "artists": None,
            "albums": None,
            "metaData": "broken",
            "ugcArtistName": 42,
        },
        {
            "id": "3",
            "title": "Blank",
            "artists": [],
            "albums": [],
            "metaData": {"album": "  ", "number": 0, "genre": " "},
            "ugcArtistName": "   ",
        },
    ],
)
def test_to_track_missing_or_malformed_metadata_keeps_none(
    raw: dict[str, Any],
) -> None:
    track = YandexProvider({"token": "t"})._to_track(raw)
    assert track.album is None
    assert track.album_id is None
    assert track.track_number is None
    assert track.disc_number is None
    assert track.year is None
    assert track.genre is None
    assert track.artist == "Unknown Artist"
    assert track.artist_id is None


@pytest.mark.asyncio
async def test_get_track_ugc_metadata_fallback() -> None:
    provider = _make_provider(_make_transport({"result": [UGC_TRACK]}))
    try:
        track = await provider.get_track("yandex:1001")
    finally:
        await provider.close()

    assert track is not None
    assert (track.album, track.album_id) == ("Changes", None)
    assert (track.track_number, track.artist) == (12, "Vanilla Sky")


@pytest.mark.asyncio
async def test_get_track_album_less_catalog_track_keeps_album_fields_none() -> None:
    provider = _make_provider(_make_transport({"result": [ALBUM_LESS_TRACK]}))
    try:
        track = await provider.get_track("yandex:50940521")
    finally:
        await provider.close()

    assert track is not None
    assert (track.album, track.album_id, track.track_number) == (None, None, None)
    assert (track.artist, track.artist_id) == (
        "Michael Abels, Luniz, Michael Marshall",
        "2616084",
    )


def _isrc_track(raw_id: str, **extra: Any) -> dict[str, Any]:
    track: dict[str, Any] = {
        "id": raw_id,
        "title": f"Track {raw_id}",
        "artists": [{"id": "a1", "name": "Artist One"}],
        "albums": [],
        "durationMs": 200000,
    }
    track.update(extra)
    return track


@pytest.mark.asyncio
async def test_search_maps_isrc_from_raw_results() -> None:
    raw = _isrc_track("1", isrc=" USRC17607839 ")
    transport = _make_transport({"result": {"tracks": {"results": [raw]}}})
    provider = _make_provider(transport)
    try:
        tracks = await provider.search("track", limit=5)
    finally:
        await provider.close()

    assert [track.isrc for track in tracks] == ["USRC17607839"]


@pytest.mark.asyncio
async def test_get_track_maps_isrc() -> None:
    raw = _isrc_track("2", isrc="GBAYE0601498")
    transport = _make_transport({"result": [raw]})
    provider = _make_provider(transport)
    try:
        track = await provider.get_track("2")
    finally:
        await provider.close()

    assert track is not None
    assert track.isrc == "GBAYE0601498"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "extra",
    [
        pytest.param({}, id="absent"),
        pytest.param({"isrc": None}, id="none"),
        pytest.param({"isrc": ""}, id="empty"),
        pytest.param({"isrc": "   "}, id="whitespace"),
    ],
)
async def test_isrc_absent_or_blank_maps_to_none(extra: dict[str, Any]) -> None:
    raw = _isrc_track("3", **extra)
    transport = _make_transport({"result": [raw]})
    provider = _make_provider(transport)
    try:
        track = await provider.get_track("3")
    finally:
        await provider.close()

    assert track is not None
    assert track.isrc is None
