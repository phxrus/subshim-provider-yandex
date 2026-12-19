"""Тесты YandexProvider (MockTransport через YandexAPI client)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from subshim_provider_yandex.provider import ProviderFeature, YandexProvider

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


@pytest.mark.asyncio
async def test_get_artist_resolves_id_from_get_all_artists() -> None:
    """Каждый артист из getIndexes открывается через get_artist (не None)."""
    provider = _make_artists_provider(
        _artist_tracks(["Artist One", "Artist Two"]), include_unavailable=False
    )

    try:
        artists = await provider.get_all_artists()
        resolved = [await provider.get_artist(a.id) for a in artists]
    finally:
        await provider.close()

    assert [a.id if a else None for a in resolved] == ["yandex:100", "yandex:101"]
    assert [a.name if a else None for a in resolved] == ["Artist One", "Artist Two"]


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
