"""Тесты YandexProvider (MockTransport через YandexAPI client)."""

from __future__ import annotations

import base64
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from subshim.core.models import Lyrics, LyricsLine, Quality
from subshim.core.provider import MusicProvider
from subshim_provider_yandex.api import YandexAPI, YandexAPIError
from subshim_provider_yandex.provider import (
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


def _make_flac_transport(
    download_infos: list[dict[str, Any]], dl_bytes: bytes = b"encrypted-flac"
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if "/download-info" in str(request.url):
            return httpx.Response(200, json={"result": download_infos}, request=request)
        return httpx.Response(200, content=dl_bytes, request=request)

    return httpx.MockTransport(handler)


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


@pytest.mark.asyncio
async def test_open_stream_lossless_flac_decrypts() -> None:
    """LOSSLESS выбирает вариант с codec == flac, расшифровывает AES-CTR,
    возвращает content_type audio/flac."""
    key = base64.b64encode(b"\x00" * 16).decode("ascii")
    plaintext = b"FLACfLaC"
    nonce = bytes(16)
    cipher = Cipher(algorithms.AES(b"\x00" * 16), modes.CTR(nonce))
    encryptor = cipher.encryptor()
    ciphertext = encryptor.update(plaintext) + encryptor.finalize()
    transport = _make_flac_transport(
        [
            {
                "codec": "flac",
                "bitrateInKbps": 1411,
                "directLink": "https://cdn.example/f.flac",
                "encryption": {
                    "key": key,
                    "iv": base64.b64encode(nonce).decode("ascii"),
                },
            }
        ],
        dl_bytes=ciphertext,
    )
    client = httpx.AsyncClient(transport=transport)
    provider = YandexProvider({"token": "t"}, api_client=client)
    provider._api = __import__(
        "subshim_provider_yandex.api", fromlist=["YandexAPI"]
    ).YandexAPI("t", client=client)

    try:
        handle = await provider.open_stream("yandex:1", quality=Quality.LOSSLESS)
    finally:
        await provider.close()

    chunks = []
    async for chunk in handle:
        chunks.append(chunk)
    assert b"".join(chunks) == plaintext
    assert handle.content_type == "audio/flac"
    assert handle.content_length == len(plaintext)


@pytest.mark.asyncio
async def test_open_stream_lossless_no_flac_falls_back_to_mp3() -> None:
    """Нет варианта flac — fallback на лучший mp3, audio/mpeg, без шифрования."""
    transport = _make_flac_transport(
        [
            {
                "codec": "mp3",
                "bitrateInKbps": 320,
                "directLink": "https://cdn.example/f.mp3",
            },
            {
                "codec": "mp3",
                "bitrateInKbps": 128,
                "directLink": "https://cdn.example/f128.mp3",
            },
        ]
    )
    client = httpx.AsyncClient(transport=transport)
    provider = YandexProvider({"token": "t"}, api_client=client)
    provider._api = __import__(
        "subshim_provider_yandex.api", fromlist=["YandexAPI"]
    ).YandexAPI("t", client=client)

    try:
        handle = await provider.open_stream("yandex:1", quality=Quality.LOSSLESS)
    finally:
        await provider.close()

    chunks = []
    async for chunk in handle:
        chunks.append(chunk)
    assert b"".join(chunks) == b"encrypted-flac"
    assert handle.content_type == "audio/mpeg"


@pytest.mark.asyncio
async def test_codec_for_quality_all_values() -> None:
    """Каждое значение Quality отображается в корректный (codec, content_type)."""
    provider = YandexProvider({"token": "t"})
    cases = [
        (Quality.LOSSLESS, ("flac", "audio/flac")),
        (Quality.HIGH, ("mp3", "audio/mpeg")),
        (Quality.MEDIUM, ("mp3", "audio/mpeg")),
        (Quality.LOW, ("mp3", "audio/mpeg")),
        (Quality.UNKNOWN, ("mp3", "audio/mpeg")),
        (None, ("mp3", "audio/mpeg")),
    ]
    for quality, expected in cases:
        assert provider._codec_for_quality(quality) == expected


@pytest.mark.asyncio
async def test_decrypt_flac_no_key_returns_data_as_is() -> None:
    """Без ключа в encryption данные возвращаются без изменений."""
    provider = YandexProvider({"token": "t"})
    data = b"raw-flac-bytes"
    assert provider._decrypt_flac(data, {}) == data
    assert provider._decrypt_flac(data, {"key": ""}) == data


@pytest.mark.asyncio
async def test_decrypt_flac_roundtrip() -> None:
    """Созданный шифротекст расшифровывается обратно в исходный текст."""
    import base64

    key = b"\x01" * 16
    nonce = bytes(16)
    plaintext = b"FLAC-ROUNDTRIP-DATA"
    cipher = Cipher(algorithms.AES(key), modes.CTR(nonce))
    encryptor = cipher.encryptor()
    ciphertext = encryptor.update(plaintext) + encryptor.finalize()
    provider = YandexProvider({"token": "t"})
    decrypted = provider._decrypt_flac(
        ciphertext,
        {
            "key": base64.b64encode(key).decode("ascii"),
            "iv": base64.b64encode(nonce).decode("ascii"),
        },
    )
    assert decrypted == plaintext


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
