"""Yandex Music provider: stub implementation of the subshim provider ABC.

No Yandex API logic yet. Every method raises NotImplementedError so the
provider skeleton can be registered and discovered without calling upstream.
"""

from __future__ import annotations

from typing import Any, ClassVar

from subshim.core.models import Album, Artist, Quality, StreamHandle, Track
from subshim.core.provider import MusicProvider, ProviderFeature


class YandexProvider(MusicProvider):
    """Yandex Music provider stub.

    Subclasses :class:`MusicProvider` and declares the capabilities it
    intends to implement. All methods raise :exc:`NotImplementedError`
    until the Yandex API client is wired in (item 112).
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
        }
    )

    def __init__(self, config: dict[str, Any]) -> None:
        self._config = config

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        raise NotImplementedError

    async def get_track(self, track_id: str) -> Track | None:
        raise NotImplementedError

    async def get_album(self, album_id: str) -> Album | None:
        raise NotImplementedError

    async def get_artist(self, artist_id: str) -> Artist | None:
        raise NotImplementedError

    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        raise NotImplementedError

    async def get_cover(self, cover_id: str) -> bytes:
        raise NotImplementedError
