"""Провайдер Yandex Music: поиск, трек, стрим, обложка."""

from __future__ import annotations

import base64
import binascii
import logging
import os
import re
from collections import OrderedDict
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
from .api import YandexAPI, YandexAPIError

__all__ = ["PreviewStreamError", "YandexProvider"]

DEFAULT_QUALITY = "MP3_320"
logger = logging.getLogger(__name__)

# Лимит артистов для getIndexes (одна страница search_tracks).
_ALL_ARTISTS_LIMIT = 10_000
# Глубина поиска для резолва одного артиста по имени.
_ARTIST_LOOKUP_LIMIT = 50
# Page size used when loading an artist's direct albums.
_ARTIST_ALBUMS_PAGE_SIZE = 100
_DEFAULT_TRACK_CODEC = "mp3"
_DEFAULT_TRACK_BITRATE_BPS = 320_000
_DEFAULT_AAC_BITRATE_BPS = 192_000
_DEFAULT_LOSSLESS_BITRATE_BPS = 1_411_000
_KBPS_TO_BPS = 1000
# Yandex reports kbps (320, 1411); generic bitrate/bitRate values this large
# are already bits per second (for example 320000).
_BPS_BITRATE_THRESHOLD = 10_000
_STREAM_QUALITY_CACHE_MAX_ENTRIES = 512
_STREAM_SIZE_CACHE_MAX_ENTRIES = 512
_UNKNOWN_ARTIST = "Unknown Artist"
_CODEC_ALIASES: dict[str, str] = {"mpeg": "mp3"}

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


class PreviewStreamError(ValueError):
    """Raised when Yandex only serves a short preview for a track.

    A limited account without full access/Plus receives a single preview
    download-info entry. The provider refuses to silently serve it as a full
    track; the message is also exposed to the Subsonic error envelope.
    """

    code = 0

    def __init__(self, track_id: str) -> None:
        self.message = (
            f"Preview-only stream for track {track_id}: "
            "Yandex Music Plus subscription or full access required"
        )
        super().__init__(self.message)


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


def _canonical_codec(codec: Any) -> str:
    """Return the canonical provider codec name (``mpeg`` -> ``mp3``)."""
    normalized = _normalize_codec(codec)
    return _CODEC_ALIASES.get(normalized, normalized)


def _is_lossless_codec(codec: str) -> bool:
    """True for FLAC variants (``flac``/``flac-mp4``)."""
    return codec in _LOSSLESS_CODECS or codec.startswith("flac")


def _bitrate_bps(info: dict[str, Any]) -> int:
    """Bitrate in bits per second from a Yandex info dict (0 when missing).

    ``bitrateInKbps`` (and download-info entries) are kbps; generic
    ``bitrate``/``bitRate`` keys are treated as kbps unless already in bps.
    """
    for key in ("bitrateInKbps", "bitrate", "bitRate"):
        value = _positive_int(info.get(key))
        if value is None:
            continue
        if key == "bitrateInKbps" or value < _BPS_BITRATE_THRESHOLD:
            return value * _KBPS_TO_BPS
        return value
    return 0


def _bitrate_kbps(info: dict[str, Any]) -> int:
    """Bitrate from a download-info entry in kbps (0 when missing/invalid)."""
    bps = _bitrate_bps(info)
    return bps // _KBPS_TO_BPS if bps else 0


def _positive_int(value: Any) -> int | None:
    """Return a positive int from an API number/numeric string, else None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text.isdigit():
            return None
        number = int(text)
    elif isinstance(value, int | float):
        if isinstance(value, float) and not value.is_integer():
            return None
        number = int(value)
    else:
        return None
    return number if number > 0 else None


def _non_negative_int(value: Any) -> int | None:
    """Return a non-negative int from an API number, else None."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if isinstance(value, float) and not value.is_integer():
        return None
    number = int(value)
    return number if number >= 0 else None


def _non_empty_str(value: Any) -> str | None:
    """Return a trimmed string from an API value, or None when blank."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


def _default_bitrate_bps_for_codec(codec: str) -> int:
    """Fallback bitrate in bits/sec when the track API omits it."""
    if _is_lossless_codec(codec):
        return _DEFAULT_LOSSLESS_BITRATE_BPS
    if codec in ("aac", "aac-mp4", "he-aac", "he-aac-mp4"):
        return _DEFAULT_AAC_BITRATE_BPS
    return _DEFAULT_TRACK_BITRATE_BPS


def _is_preview_info(info: dict[str, Any]) -> bool:
    """True when a download-info entry is flagged as preview-only."""
    return info.get("preview") is True


def _is_preview_response(response: httpx.Response) -> bool:
    """True when the final stream URL (or redirect) points at a preview."""
    urls = [str(response.url)]
    urls.extend(str(item.headers.get("location", "")) for item in response.history)
    for url in urls:
        lowered = url.lower()
        if "/preview" in lowered or "preview.mp3" in lowered:
            return True
    return False


def _content_range_span(value: str | None) -> tuple[int, int] | None:
    """Start/end offsets from a ``Content-Range: bytes A-B/N`` header."""
    if not value:
        return None
    match = re.match(r"^\s*bytes\s+(\d+)-(\d+)/(?:\d+|\*)\s*$", value, re.IGNORECASE)
    if match is None:
        return None
    start, end = int(match.group(1)), int(match.group(2))
    if end < start:
        return None
    return start, end


def _content_range_total(value: str | None) -> int | None:
    """Total stream length from ``Content-Range: bytes A-B/N`` or ``bytes */N``."""
    if not value:
        return None
    match = re.match(r"^\s*bytes\s+(?:\d+-\d+|\*)/(\d+)\s*$", value, re.IGNORECASE)
    if match is None:
        return None
    total = int(match.group(1))
    return total if total > 0 else None


async def _empty_iterator() -> AsyncIterator[bytes]:
    """Async iterator that yields no bytes (used for 416 handles)."""
    for _ in ():
        yield b""


def _content_type_for_codec(codec: str) -> str:
    """Media type for ``StreamHandle.content_type`` from a Yandex codec."""
    if codec == "flac-mp4":
        return "audio/mp4"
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


def _file_info_request(
    preference: _QualityPreference,
) -> tuple[str, list[str]]:
    """Качество и кодексы для подписанного запроса /get-file-info.

    Always requests lossless/flac+mp3. On a free token (hasPlus: false) Yandex
    only serves the full stream when asked for lossless and upgrades it to mp3
    320; MP3_320/MP3_192 would yield a 30-second preview. Paid tokens also get
    the full-quality request — same path is fine for both.
    """
    return "lossless", ["flac", "mp3"]


def _file_info_satisfies_preference(
    variant: dict[str, Any], preference: _QualityPreference
) -> bool:
    """True when a /get-file-info variant honors the resolved quality preference.

    LOSSLESS is a request, not a mandate (ADR-0020): the full-track file-info
    response is accepted for lossless (flac when available, otherwise the
    upstream lossy upgrade). For lossy targets the variant must be a lossy codec
    at the target bitrate; otherwise the caller falls back to the
    preference-aware download-info selection.
    """
    if preference.lossless:
        return True
    codec = _canonical_codec(variant.get("codec"))
    if not codec or _is_lossless_codec(codec):
        return False
    target = preference.target_bitrate_kbps
    if target is None:
        return False
    return _bitrate_kbps(variant) == target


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


def _decryptor_for(info: dict[str, Any], *, offset: int = 0) -> Any | None:
    """Build an AES-CTR decryptor for an encrypted download-info entry.

    ``offset`` is the ciphertext byte offset of the response body start
    (Range request). Advance the 128-bit counter by whole blocks and discard
    the leading keystream bytes for the intra-block remainder.
    """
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
    block_offset, skip = divmod(offset, 16)
    if block_offset:
        counter = (int.from_bytes(iv, "big") + block_offset) % (1 << 128)
        iv = counter.to_bytes(16, "big")
    decryptor = Cipher(algorithms.AES(key), modes.CTR(iv)).decryptor()
    if skip:
        decryptor.update(bytes(skip))
    return decryptor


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
            ProviderFeature.SIMILAR_SONGS,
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
        self._stream_quality: OrderedDict[str, tuple[str, int]] = OrderedDict()
        self._stream_sizes: OrderedDict[str, int] = OrderedDict()

    def _remember_stream_quality(self, track_id: str, info: dict[str, Any]) -> None:
        """Remember the actually selected stream codec/bitrate (bounded cache)."""
        codec = _canonical_codec(info.get("codec"))
        bitrate = _bitrate_bps(info)
        if not codec and not bitrate:
            return
        self._stream_quality[track_id] = (codec, bitrate)
        self._stream_quality.move_to_end(track_id)
        while len(self._stream_quality) > _STREAM_QUALITY_CACHE_MAX_ENTRIES:
            self._stream_quality.popitem(last=False)

    def _remember_stream_size(self, track_id: str, size: int | None) -> None:
        """Remember the actual stream byte length (bounded cache)."""
        if not track_id or size is None or size <= 0:
            return
        self._stream_sizes[track_id] = size
        self._stream_sizes.move_to_end(track_id)
        while len(self._stream_sizes) > _STREAM_SIZE_CACHE_MAX_ENTRIES:
            self._stream_sizes.popitem(last=False)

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

    @classmethod
    def _artist_names(cls, artists: Any) -> str:
        """Join non-empty artist names from a raw Yandex artist list."""
        if not isinstance(artists, list):
            return ""
        names: list[str] = []
        for artist in artists:
            if not isinstance(artist, dict):
                continue
            name = artist.get("name")
            if isinstance(name, str) and name.strip():
                names.append(name.strip())
        return ", ".join(names)

    def _artist_id_from_list(self, artists: Any) -> str | None:
        """First valid numeric Yandex artist ID in a raw artist list."""
        if not isinstance(artists, list):
            return None
        for artist in artists:
            if isinstance(artist, dict):
                artist_id = self._artist_id(artist)
                if artist_id is not None:
                    return artist_id
        return None

    @staticmethod
    def _label_name(raw: dict[str, Any]) -> str | None:
        """First non-empty label name from a raw Yandex album dict."""
        labels = raw.get("labels")
        if not isinstance(labels, list) or not labels:
            return None
        first = labels[0]
        name = first.get("name") if isinstance(first, dict) else first
        if isinstance(name, str) and name.strip():
            return name.strip()
        return None

    @staticmethod
    def _isrc_from_raw(raw: dict[str, Any]) -> str | None:
        """Trimmed ISRC from a raw Yandex track dict; None when absent/blank."""
        value = raw.get("isrc")
        if not isinstance(value, str):
            return None
        isrc = value.strip()
        return isrc or None

    @staticmethod
    def _meta_data(raw: dict[str, Any]) -> dict[str, Any]:
        """Track ``metaData`` object (camelCase/snake_case), {} when absent.

        Yandex user-uploaded tracks omit ``albums`` and carry album title,
        position, year, and genre in ``metaData`` (``yandex_music.MetaData``).
        """
        for key in ("metaData", "meta_data"):
            value = raw.get(key)
            if isinstance(value, dict):
                return value
        return {}

    @staticmethod
    def _fallback_artist_label(*candidates: Any) -> str:
        """Deterministic non-empty artist label for artist-less items."""
        for candidate in candidates:
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
        return _UNKNOWN_ARTIST

    def _artist_fields_from_raw(
        self,
        raw_artists: Any,
        album_artists: Any,
        album: dict[str, Any],
        *,
        ugc_artist_name: str | None = None,
        fallback_album_title: Any = None,
    ) -> tuple[str, str | None]:
        """Resolve non-empty artist name and optional numeric ID.

        Yandex audiocourse/podcast tracks carry ``artists: []`` and sometimes
        album ``artists: []`` too; album authors sit on album ``artists`` when
        present. User-uploaded tracks may expose the performer only in the
        free-form ``ugcArtistName`` field. When no artist entity exists at
        all, fall back to the album title (stable course/book name), then
        label name, then ``Unknown Artist``. Artist ID stays None when no
        numeric ID exists; album ``labels[].id`` is a label entity, not an
        artist ID, so it is never used as ``artist_id``.
        """
        name = self._artist_names(raw_artists)
        if name:
            return name, self._artist_id_from_list(raw_artists)
        album_artist_name = self._artist_names(album_artists)
        if album_artist_name:
            return album_artist_name, self._artist_id_from_list(album_artists)
        if ugc_artist_name:
            return ugc_artist_name, None
        return self._fallback_artist_label(
            fallback_album_title
            if fallback_album_title is not None
            else album.get("title"),
            self._label_name(album),
        ), None

    def _first_artist(self, raw: dict[str, Any]) -> Artist | None:
        """Первый артист трека как Artist с реальным Yandex ID (None если нет)."""
        artists_raw = raw.get("artists", [])
        if not isinstance(artists_raw, list) or not artists_raw:
            return None
        first = artists_raw[0]
        if not isinstance(first, dict):
            return None
        return self._artist_from_raw(first)

    @staticmethod
    def _cover_uri_from_raw(raw: dict[str, Any]) -> str | None:
        """Extract a Yandex cover uri from string/dict cover fields."""
        if not isinstance(raw, dict):
            return None
        for key in ("coverUri", "cover"):
            value = raw.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
            if isinstance(value, dict):
                uri = value.get("uri")
                if isinstance(uri, str) and uri.strip():
                    return uri.strip()
                items = value.get("itemsUri")
                if isinstance(items, list):
                    for item in items:
                        if isinstance(item, str) and item.strip():
                            return item.strip()
        for key in ("opImage", "ogImage"):
            value = raw.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None

    def _cover_ref(self, uri: str | None) -> str | None:
        """Build the internal ``yandex:cover:<uri>`` reference."""
        if not uri:
            return None
        return f"{self.id}:cover:{uri}"

    @staticmethod
    def _artist_counts(raw: dict[str, Any]) -> tuple[int, int]:
        """Return ``(album_count, track_count)`` from artist ``counts``.

        ``album_count`` is ``directAlbums + alsoAlbums`` and ``track_count`` is
        ``tracks`` (the same fields the Yandex API exposes for the artist).
        """
        counts = raw.get("counts")
        if not isinstance(counts, dict):
            return 0, 0
        direct = _non_negative_int(counts.get("directAlbums")) or 0
        also = _non_negative_int(counts.get("alsoAlbums")) or 0
        tracks = _non_negative_int(counts.get("tracks")) or 0
        return direct + also, tracks

    def _artist_from_raw(self, raw: dict[str, Any]) -> Artist | None:
        """Convert a raw Yandex artist dict to :class:`Artist`.

        Cover may be a real API dict (``{"type", "uri", "prefix"}``) or a
        legacy ``coverUri`` string; counts fill albumCount/trackCount.
        """
        artist_id = self._artist_id(raw)
        name = raw.get("name")
        if not isinstance(name, str) or not name or artist_id is None:
            return None
        album_count, track_count = self._artist_counts(raw)
        genres_raw = raw.get("genres")
        genres = (
            [g for g in genres_raw if isinstance(g, str) and g]
            if isinstance(genres_raw, list)
            else []
        )
        return Artist(
            id=f"{self.id}:{artist_id}",
            provider=self.id,
            name=name,
            genres=genres or None,
            cover_url=self._cover_ref(self._cover_uri_from_raw(raw)),
            album_count=album_count,
            track_count=track_count,
        )

    def _to_track(self, raw: dict[str, Any]) -> Track:
        """Convert a raw API track dict to :class:`Track` with stream metadata.

        ``Track.bitrate`` is in bits per second (core ``TrackQuality``
        semantics). Explicit API metadata and the actually selected stream
        variant take precedence over nominal fallbacks; the track API omits
        codec/bitrate and often reports ``fileSize: 0``, so fill sensible
        defaults (mp3/320000 bps) so Subsonic ``contentType``/``suffix``/
        ``bitRate`` are never null. ``file_size`` is only populated from
        actual size sources (cached stream size or nested download-info
        metadata), never from the nominal API field or a duration estimate.
        """
        artists = raw.get("artists", [])
        if not isinstance(artists, list):
            artists = []

        albums = raw.get("albums", [])
        if not isinstance(albums, list):
            albums = []
        album = next((item for item in albums if isinstance(item, dict)), {})
        meta_data = self._meta_data(raw)
        # Album fields come only from the linked album entity or track
        # metaData. Some catalog tracks (e.g. 50940521) have albums: [] and no
        # metaData/ugcArtistName; album/album_id/track_number stay None rather
        # than being guessed from artist albums or search results.
        raw_album_title = album.get("title")
        album_title = (
            raw_album_title
            if isinstance(raw_album_title, str) and raw_album_title.strip()
            else _non_empty_str(meta_data.get("album"))
        )
        cover_uri = self._cover_uri_from_raw(album) or self._cover_uri_from_raw(raw)

        pos = album.get("trackPosition") or {}
        if not isinstance(pos, dict):
            pos = {}
        track_number = _positive_int(pos.get("index"))
        if track_number is None:
            track_number = _positive_int(meta_data.get("number"))
        disc_number = _positive_int(pos.get("volume"))
        if disc_number is None:
            disc_number = _positive_int(meta_data.get("volume"))
        total_tracks = album.get("trackCount")

        album_artists = album.get("artists") or []
        ugc_artist_name = _non_empty_str(raw.get("ugcArtistName")) or _non_empty_str(
            raw.get("ugc_artist_name")
        )
        artist_name, artist_id = self._artist_fields_from_raw(
            artists,
            album_artists,
            album,
            ugc_artist_name=ugc_artist_name,
            fallback_album_title=album_title,
        )
        album_artist = self._artist_names(album_artists) or artist_name
        year = album.get("year")
        if year is None:
            year = _positive_int(meta_data.get("year"))
        genre = album.get("genre")
        if not isinstance(genre, str) or not genre.strip():
            genre = _non_empty_str(meta_data.get("genre"))

        disclaimers = raw.get("disclaimers") or []
        explicit = raw.get("explicit")
        if explicit is None:
            explicit = (
                raw.get("contentWarning") == "explicit" or "explicit" in disclaimers
            )

        r128 = raw.get("r128") or {}
        r128_i = r128.get("i") if isinstance(r128, dict) else None
        r128_tp = r128.get("tp") if isinstance(r128, dict) else None
        labels = album.get("labels") or []

        album_id_raw = album.get("id") if isinstance(album, dict) else None
        album_id = (
            str(album_id_raw)
            if isinstance(album_id_raw, (str, int))
            and not isinstance(album_id_raw, bool)
            else None
        )

        cover_url = self._cover_ref(cover_uri)
        duration_ms = _positive_int(raw.get("durationMs"))
        duration_seconds = duration_ms // 1000 if duration_ms is not None else None

        codec = _canonical_codec(raw.get("codec"))
        bitrate_bps = _bitrate_bps(raw)
        nested_file_size: int | None = None
        for nested_key in ("downloadInfo", "download_info"):
            nested = raw.get(nested_key)
            if isinstance(nested, dict):
                codec = codec or _canonical_codec(nested.get("codec"))
                bitrate_bps = bitrate_bps or _bitrate_bps(nested)
                nested_file_size = (
                    _positive_int(nested.get("fileSize"))
                    or _positive_int(nested.get("file_size"))
                    or _positive_int(nested.get("size"))
                )
                break
        raw_id = str(raw.get("id", ""))
        cached = self._stream_quality.get(raw_id)
        if cached is not None:
            cached_codec, cached_bitrate = cached
            codec = cached_codec or codec
            bitrate_bps = cached_bitrate or bitrate_bps
        codec = codec or _DEFAULT_TRACK_CODEC
        bitrate = bitrate_bps or _default_bitrate_bps_for_codec(codec)
        # Yandex's nominal track ``fileSize`` and duration-based estimates are
        # not the stream length (Range end-seeks returned 416). Report only
        # actual sizes from stream metadata/headers; unknown stays None.
        file_size = self._stream_sizes.get(raw_id) or nested_file_size

        return Track(
            id=f"yandex:{raw.get('id', '')}",
            provider=self.id,
            title=raw.get("title", ""),
            isrc=self._isrc_from_raw(raw),
            artist=artist_name,
            album=album_title,
            album_artist=album_artist,
            artist_id=artist_id,
            album_id=album_id,
            duration_seconds=duration_seconds,
            track_number=track_number,
            disc_number=disc_number,
            total_tracks=total_tracks,
            year=year,
            genre=genre,
            cover_url=cover_url,
            explicit=explicit,
            extra={
                "r128": r128_i,
                "r128_peak": r128_tp,
                "lyrics_available": raw.get("lyricsAvailable"),
                "album_type": album.get("type"),
                "release_date": album.get("releaseDate"),
                "label": (
                    labels[0].get("name")
                    if labels and isinstance(labels[0], dict)
                    else None
                ),
            },
            codec=codec,
            bitrate=bitrate,
            file_size=file_size,
            local_path="",
        )

    def _artist_from_search(self, raw: dict[str, Any]) -> Artist | None:
        """Convert an artist from /search type=artist to Artist (None if no id/name)."""
        return self._artist_from_raw(raw)

    def _album_from_search(self, raw: dict[str, Any]) -> Album:
        """Convert an album from /search type=album to Album."""
        artists = raw.get("artists", [])
        artist_name, artist_id = self._artist_fields_from_raw(artists, [], raw)
        album_id = raw.get("id")
        return Album(
            id=f"{self.id}:{album_id}"
            if album_id is not None
            else f"{self.id}:{raw.get('title', '')}",
            provider=self.id,
            title=raw.get("title", ""),
            artist=artist_name,
            artist_id=f"{self.id}:{artist_id}" if artist_id else None,
            year=raw.get("year"),
            genre=raw.get("genre"),
            cover_url=self._cover_ref(self._cover_uri_from_raw(raw)),
            track_count=_non_negative_int(raw.get("trackCount")) or 0,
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
                            artist=track.artist,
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
        """Paginated search with a per-type offset (Yandex /search).

        Yandex /search supports ``type`` + ``page`` + ``limit``, so each type
        is requested separately with its own offset and limit. Negative offsets
        and limits<=0 are normalized to 0 / an empty result.
        """
        from subshim.core.provider import SearchResult

        # Normalize offsets: Yandex page>=0; negative -> 0.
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
        """All artists for getIndexes from Yandex search trends or chart.

        Yandex ``/search`` with empty ``text`` returns ``text-is-empty`` on
        real accounts, so the empty-text search is only an opportunistic first
        source; when it yields no tracks or fails, fall back to the chart
        endpoint (``/landing3/chart``). The chart is not paginated, so the
        depth is one chart response, capped by ``_ALL_ARTISTS_LIMIT``.

        ``Artist.id`` is the real Yandex artist ID (``yandex:<numeric id>``)
        from ``raw["artists"][0]["id"]`` so :meth:`get_artist` resolves it;
        tracks without a numeric artist ID are skipped. Duplicates are
        normalized by ``casefold + strip``; unavailable tracks are filtered
        unless ``include_unavailable`` is enabled.
        """
        raw_items: list[dict[str, Any]] = []
        try:
            data = await self._api._request(
                "/search",
                params={
                    "text": "",
                    "type": "track",
                    "page": 0,
                    "nocorrect": "true",
                },
            )
            raw_items = self._api._search_items(data, "tracks", _ALL_ARTISTS_LIMIT)
        except YandexAPIError:
            logger.warning(
                "Yandex empty-text search failed; falling back to chart",
                exc_info=True,
            )
        if not raw_items:
            raw_items = await self._api.get_chart_tracks()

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

    async def get_similar_songs(self, item_id: str, *, count: int = 50) -> list[Track]:
        """Похожие треки для трека, альбома или артиста.

        ``yandex:track:ID`` (или ``yandex:ID``) — похожие к треку
        (/tracks/{id}/similar); ``yandex:album:ID`` — похожие к первому треку
        альбома; ``yandex:artist:ID`` — собственные треки артиста
        (/artists/{id}/tracks). Префикс провайдера отрезается перед вызовом API.
        Возвращает list[Track], пустой список при отсутствии данных.
        """
        raw_id = item_id.removeprefix(f"{self.id}:")
        kind, sep, rest = raw_id.rpartition(":")
        if not sep:
            kind, raw_id = "track", raw_id
        else:
            raw_id = rest
        if kind == "album":
            album = await self.get_album(raw_id)
            ids = [
                t.id.split(":", 1)[-1] for t in (album.tracks if album else []) if t.id
            ]
            if not ids:
                return []
            raw_tracks = await self._api.get_similar_tracks(ids[0])
        elif kind == "artist":
            raw_tracks = await self._api.get_artist_tracks(raw_id)
        else:
            raw_tracks = await self._api.get_similar_tracks(raw_id)
        tracks = [
            self._to_track(r) for r in raw_tracks if isinstance(r, dict) and r.get("id")
        ]
        return tracks[: max(0, count)]

    def _to_album(self, raw: dict[str, Any]) -> Album:
        """Преобразовать сырой ответ /albums/{id}/with-tracks в Album."""
        artists = raw.get("artists", [])
        artist_name, artist_id = self._artist_fields_from_raw(artists, [], raw)
        cover_url = self._cover_ref(self._cover_uri_from_raw(raw))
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
                    raw_track_albums = raw_track.get("albums")
                    embedded_album = (
                        raw_track_albums[0]
                        if isinstance(raw_track_albums, list)
                        and raw_track_albums
                        and isinstance(raw_track_albums[0], dict)
                        else {}
                    )
                    track_has_artist = bool(
                        self._artist_names(raw_track.get("artists"))
                        or self._artist_names(embedded_album.get("artists"))
                    )
                    if not track_has_artist:
                        update["artist"] = artist_name
                        update["album_artist"] = artist_name
                        if track.artist_id is None:
                            update["artist_id"] = artist_id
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
            artist=artist_name,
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
        """Get an artist by numeric Yandex ID (or by legacy name format).

        Numeric IDs use ``/artists/{id}`` (``result.artist``) for metadata and
        counts, plus ``/artists/{id}/direct-albums?page=&page-size=`` for the
        album list. A 404 returns None and no ``/albums`` fallback is tried.
        Legacy non-numeric names keep resolving through ``search_tracks``.
        """
        raw_id = artist_id.removeprefix(f"{self.id}:")
        if not raw_id:
            return None

        if raw_id.isdigit():
            raw_artist = await self._api.get_artist(raw_id)
            if raw_artist is None:
                return None
            artist = self._artist_from_raw(raw_artist)
            if artist is None:
                return None
            raw_albums = await self._api.get_artist_direct_albums(
                raw_id, page=0, page_size=_ARTIST_ALBUMS_PAGE_SIZE
            )
            albums: list[Album] = []
            seen: set[str] = set()
            for raw_album in raw_albums:
                album_id = raw_album.get("id")
                if album_id is None:
                    continue
                key = str(album_id)
                if key in seen:
                    continue
                seen.add(key)
                albums.append(self._album_from_search(raw_album))
            return artist.model_copy(update={"albums": albums})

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

    @staticmethod
    def _decrypt_flac(data: bytes, info: dict[str, Any]) -> bytes:
        """AES-CTR расшифровать поток (hex/base64 key, optional iv, zero IV).

        Без ключа в download-info данные возвращаются как есть.
        """
        decryptor = _decryptor_for(info)
        if decryptor is None:
            return data
        return decryptor.update(data) + decryptor.finalize()

    async def _file_info_variant(
        self, track_id: str, preference: _QualityPreference
    ) -> dict[str, Any] | None:
        """Вариант скачивания из подписанного /get-file-info (полный трек, без Plus).

        Возвращает download-info-подобный dict с ``directLink`` (взятым из
        ``url`` от /get-file-info), либо None — тогда вызывающий откатывается
        на легаси /tracks/{id}/download-info.
        """
        quality, codecs = _file_info_request(preference)
        try:
            info = await self._api.get_file_info(track_id, quality, codecs)
        except YandexAPIError:
            return None
        if not isinstance(info, dict) or not info.get("url"):
            return None
        if not _file_info_satisfies_preference(info, preference):
            return None
        variant = dict(info)
        variant["directLink"] = variant["url"]
        return variant

    async def open_stream(
        self,
        track_id: str,
        *,
        quality: Quality | None = None,
        range_header: str | None = None,
    ) -> StreamHandle:
        """Открыть стрим трека.

        ``quality`` — запрос, не обязательство (ADR-0020):
        LOSSLESS -> flac (fallback: лучший mp3), HIGH -> ~320 kbps,
        MEDIUM -> ~192 kbps, LOW -> ~96 kbps; None/UNKNOWN используют
        настроенное ``extra.quality``. Для lossy выбирается лучший вариант не
         выше целевого битрейта, при его отсутствии — ближайший доступный.
        Зашифрованный поток расшифровывается AES-CTR (zero IV, hex key).

        Сначала пробуем подписанный /get-file-info (полный трек на
        бесплатном токене); вариант принимается только если он соответствует
        preference (для lossy — lossy-кодек с целевым битрейтом); иначе и при
        отсутствии url — откат на легаси /tracks/{id}/download-info.

        Optional ``range_header`` forwards a single Range request to the
        upstream direct link and relays 206/416 metadata via dynamic
        ``status_code``/``content_range`` attributes; encrypted streams seek
        the AES-CTR counter to the ciphertext offset of the requested range.
        """
        raw_id = track_id.removeprefix(f"{self.id}:")
        if not raw_id:
            raise ValueError(f"No download info for track: {track_id}")
        preference = _preference_for_quality(quality, self._quality)
        chosen = await self._file_info_variant(raw_id, preference)
        if chosen is None:
            download_infos = await self._api.get_download_info(raw_id)
            if not download_infos:
                raise ValueError(f"No download info for track: {track_id}")
            playable = [info for info in download_infos if not _is_preview_info(info)]
            if not playable:
                logger.warning(
                    "Yandex stream for track %s is preview-only "
                    "(limited account or missing Plus subscription)",
                    track_id,
                )
                raise PreviewStreamError(track_id)
            chosen = _select_download_info(playable, preference)
            if chosen is None:
                raise ValueError(f"No download info for track: {track_id}")

        codec = _canonical_codec(chosen.get("codec"))
        content_type = _content_type_for_codec(codec)

        direct_link = chosen.get("directLink")
        if not isinstance(direct_link, str) or not direct_link:
            raise ValueError(f"No directLink for track: {track_id}")

        encrypted = _encryption_params(chosen) is not None
        if encrypted:
            # Validate key/IV before opening the upstream response.
            _decryptor_for(chosen)
        has_range = bool(range_header)
        headers: dict[str, str] | None = None
        if range_header:
            headers = {"Range": range_header}
        request = self._api._client.build_request("GET", direct_link, headers=headers)
        response = await self._api._client.send(
            request, stream=True, follow_redirects=True
        )
        status_code = response.status_code
        if status_code == 416 and has_range:
            content_range = response.headers.get("content-range")
            self._remember_stream_size(raw_id, _content_range_total(content_range))
            await response.aclose()
            handle = StreamHandle(_empty_iterator(), content_type, 0)
            handle.status_code = 416  # type: ignore[attr-defined]
            handle.content_range = content_range  # type: ignore[attr-defined]
            return handle
        if status_code not in (200, 206) or (status_code == 206 and not has_range):
            await response.aclose()
            raise ValueError(
                f"Direct link fetch failed {status_code} for track: {track_id}"
            )
        if _is_preview_response(response):
            await response.aclose()
            logger.warning(
                "Yandex redirected track %s to a preview-only stream "
                "(limited account or missing Plus subscription)",
                track_id,
            )
            raise PreviewStreamError(track_id)
        self._remember_stream_quality(raw_id, chosen)
        self._remember_stream_size(
            raw_id,
            _positive_int(chosen.get("fileSize"))
            or _positive_int(chosen.get("file_size"))
            or _positive_int(chosen.get("size")),
        )

        content_range = (
            response.headers.get("content-range") if status_code == 206 else None
        )
        content_length_raw = response.headers.get("content-length")
        try:
            content_length = int(content_length_raw) if content_length_raw else None
        except ValueError:
            content_length = None
        if content_length == 0:
            content_length = None
        if content_length is None and status_code == 206 and content_range:
            span = _content_range_span(content_range)
            if span is not None:
                content_length = span[1] - span[0] + 1
        actual_size = (
            _content_range_total(content_range) if status_code == 206 else None
        )
        if actual_size is None and status_code == 200 and content_length is not None:
            actual_size = content_length
        if actual_size is not None:
            self._remember_stream_size(raw_id, actual_size)

        decrypt_offset = 0
        if encrypted and status_code == 206:
            span = _content_range_span(content_range)
            if span is None:
                await response.aclose()
                raise ValueError(
                    f"Missing Content-Range start for encrypted range: {track_id}"
                )
            decrypt_offset = span[0]
        decryptor = _decryptor_for(chosen, offset=decrypt_offset)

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

        handle = StreamHandle(
            iterator=_iterator(),
            content_type=content_type,
            content_length=content_length,
        )
        if has_range:
            if status_code == 206:
                handle.status_code = 206  # type: ignore[attr-defined]
                if content_range is not None:
                    handle.content_range = content_range  # type: ignore[attr-defined]
            else:
                handle.status_code = 200  # type: ignore[attr-defined]
        return handle

    @staticmethod
    def _playlist_cover_url(raw: dict[str, Any]) -> str | None:
        """Обложка плейлиста: legacy ``coverUri`` или Yandex ``cover.uri``."""
        cover_uri = YandexProvider._cover_uri_from_raw(raw)
        if cover_uri:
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

    async def _personal_playlists(self) -> list[tuple[str, str]]:
        """Personal playlists from the landing3 ``personal-playlists`` block.

        Returns ``(playlist_id, title)`` pairs with the Yandex ``<uid>:<kind>``
        id. A landing request failure degrades to an empty list with a
        ``yandex_personal_playlists_failed`` warning.
        """
        try:
            entities = await self._landing_entities(
                "personal-playlists", "personal-playlists"
            )
        except Exception as exc:
            logger.warning("yandex_personal_playlists_failed: %s", exc)
            return []
        personal: list[tuple[str, str]] = []
        for entity in entities:
            entity_data = entity.get("data")
            payload = entity_data.get("data") if isinstance(entity_data, dict) else None
            if not isinstance(payload, dict):
                continue
            uid = payload.get("uid")
            kind = payload.get("kind")
            title = payload.get("title")
            if uid and kind and title:
                personal.append((f"{uid}:{kind}", str(title)))
        return personal

    async def get_playlists(self) -> list[Playlist]:
        """Account playlists plus landing3 personal playlists (deduplicated)."""
        playlists: list[Playlist] = []
        uid = await self._api.get_account_uid()
        if uid is not None:
            raw_list = await self._api.get_playlists(uid)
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
        known = {playlist.id for playlist in playlists}
        for personal_id, title in await self._personal_playlists():
            full_id = f"{self.id}:{personal_id}"
            if full_id in known:
                continue
            playlists.append(
                Playlist(
                    id=full_id,
                    provider=self.id,
                    name=title,
                    owner=personal_id.split(":", 1)[0],
                    public=False,
                    song_count=0,
                    duration_seconds=0,
                    entries=[],
                )
            )
            known.add(full_id)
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

    async def get_cover(self, cover_id: str) -> bytes | None:
        """Fetch cover art bytes for a cover id.

        Clients receive ids like ``yandex:cover:<uri>``; the provider and
        ``cover:`` prefixes are stripped before asking the Yandex API. Returns
        None when the cover is absent (404/400/empty id) per the core contract,
        so the Subsonic layer answers with the usual artwork-not-found error.
        """
        raw_id = cover_id.strip()
        while True:
            if raw_id.startswith(f"{self.id}:"):
                raw_id = raw_id[len(self.id) + 1 :].strip()
            elif raw_id.startswith("cover:"):
                raw_id = raw_id[len("cover:") :].strip()
            else:
                break
        if not raw_id:
            return None
        try:
            return await self._api.get_cover(raw_id)
        except YandexAPIError as exc:
            if exc.code in (400, 404):
                return None
            raise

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

    async def _landing_entities(
        self, blocks: str, block_type: str
    ) -> list[dict[str, Any]]:
        """Entities of one landing3 block type."""
        data = await self._api._request("/landing3", params={"blocks": blocks})
        result = data.get("result")
        blocks_raw = result.get("blocks") if isinstance(result, dict) else None
        entities: list[dict[str, Any]] = []
        if not isinstance(blocks_raw, list):
            return entities
        for block in blocks_raw:
            if not isinstance(block, dict) or block.get("type") != block_type:
                continue
            block_entities = block.get("entities")
            if isinstance(block_entities, list):
                entities.extend(
                    entity for entity in block_entities if isinstance(entity, dict)
                )
        return entities

    async def _rotor_station_tracks(self, station: str) -> list[Track]:
        """Tracks of a rotor station (for example ``user:onyourwave``)."""
        data = await self._api._request(
            f"/rotor/station/{station}/tracks", params={"settings2": "true"}
        )
        result = data.get("result")
        sequence = result.get("sequence") if isinstance(result, dict) else None
        tracks: list[Track] = []
        if not isinstance(sequence, list):
            return tracks
        for item in sequence:
            raw = item.get("track") if isinstance(item, dict) else None
            if isinstance(raw, dict):
                tracks.append(self._to_track(raw))
        return tracks

    async def _history_tracks(self, limit: int = 50) -> list[Track]:
        """Listening history tracks, deduplicated by track id and capped."""
        data = await self._api._request(
            "/music-history", params={"fullModelsCount": limit, "page": 0}
        )
        result = data.get("result")
        tabs = result.get("historyTabs") if isinstance(result, dict) else None
        tracks: list[Track] = []
        seen: set[str] = set()
        if not isinstance(tabs, list):
            return tracks
        for tab in tabs:
            if not isinstance(tab, dict):
                continue
            items = tab.get("items")
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                item_tracks = item.get("tracks")
                if not isinstance(item_tracks, list):
                    continue
                for entry in item_tracks:
                    if not isinstance(entry, dict):
                        continue
                    entry_data = entry.get("data")
                    raw = (
                        entry_data.get("fullModel")
                        if isinstance(entry_data, dict)
                        else None
                    )
                    if not isinstance(raw, dict):
                        continue
                    track_id = str(raw.get("id") or "")
                    if not track_id or track_id in seen:
                        continue
                    seen.add(track_id)
                    tracks.append(self._to_track(raw))
                    if len(tracks) >= limit:
                        return tracks
        return tracks

    async def get_folder(self, node_id: str) -> dict[str, Any] | None:
        """Virtual Yandex Music folder tree for core ``getMusicDirectory``.

        Returns ``{"name", "folders": [{"id", "name"}], "tracks", "albums"}``
        or None for an unknown node.
        """
        node = (node_id or "").strip()
        if node in ("", "root"):
            return {
                "name": "Yandex Music",
                "folders": [
                    {"id": "waves", "name": "Мои волны"},
                    {"id": "catalog", "name": "Каталог музыки"},
                    {"id": "collection", "name": "Коллекция"},
                    {"id": "pinned", "name": "Закреплённое"},
                    {"id": "history", "name": "История прослушиваний"},
                ],
                "tracks": [],
                "albums": [],
            }
        if node == "waves":
            folders: list[dict[str, str]] = [
                {"id": "wave:user:onyourwave", "name": "Моя волна"}
            ]
            try:
                data = await self._api._request("/rotor/stations/list")
                stations = data.get("result")
                entries = stations if isinstance(stations, list) else []
                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    station = entry.get("station")
                    if not isinstance(station, dict):
                        continue
                    station_id = station.get("id")
                    if not isinstance(station_id, dict):
                        continue
                    if station_id.get("type") != "user":
                        continue
                    tag = station_id.get("tag")
                    if not isinstance(tag, str) or not tag or tag == "onyourwave":
                        continue
                    folders.append(
                        {
                            "id": f"wave:user:{tag}",
                            "name": str(station.get("name") or tag),
                        }
                    )
            except Exception as exc:
                logger.warning("yandex_stations_list_failed: %s", exc)
            return {
                "name": "Мои волны",
                "folders": folders,
                "tracks": [],
                "albums": [],
            }
        if node.startswith("wave:"):
            return {
                "name": "Волна",
                "folders": [],
                "tracks": await self._rotor_station_tracks(node[5:]),
                "albums": [],
            }
        if node == "catalog":
            return {
                "name": "Каталог музыки",
                "folders": [
                    {"id": "catalog:new-releases", "name": "Новые релизы"},
                    {"id": "catalog:new-playlists", "name": "Популярные плейлисты"},
                    {"id": "catalog:chart", "name": "Чарт"},
                ],
                "tracks": [],
                "albums": [],
            }
        if node == "catalog:chart":
            chart_tracks: list[Track] = []
            for entity in await self._landing_entities("chart", "chart"):
                entity_data = entity.get("data")
                raw = (
                    entity_data.get("track") if isinstance(entity_data, dict) else None
                )
                if isinstance(raw, dict):
                    chart_tracks.append(self._to_track(raw))
            return {
                "name": "Чарт",
                "folders": [],
                "tracks": chart_tracks,
                "albums": [],
            }
        if node == "catalog:new-releases":
            albums: list[Album] = []
            entities = await self._landing_entities("new-releases", "new-releases")
            for entity in entities[:20]:
                entity_data = entity.get("data")
                raw_id = (
                    entity_data.get("id") if isinstance(entity_data, dict) else None
                )
                if not raw_id:
                    continue
                try:
                    raw = await self._api.get_album(str(raw_id))
                except Exception as exc:
                    logger.warning(
                        "yandex_new_release_album_failed: album=%s error=%s",
                        raw_id,
                        exc,
                    )
                    continue
                if raw:
                    albums.append(self._to_album(raw))
            return {
                "name": "Новые релизы",
                "folders": [],
                "tracks": [],
                "albums": albums,
            }
        if node == "catalog:new-playlists":
            playlist_folders: list[dict[str, str]] = []
            entities = await self._landing_entities("new-playlists", "new-playlists")
            for entity in entities:
                entity_data = entity.get("data")
                if not isinstance(entity_data, dict):
                    continue
                owner = entity_data.get("owner")
                uid = (
                    owner.get("uid") if isinstance(owner, dict) else None
                ) or entity_data.get("uid")
                kind = entity_data.get("kind")
                title = entity_data.get("title") or entity_data.get("name")
                if uid and kind and title:
                    playlist_folders.append(
                        {"id": f"pl:{uid}:{kind}", "name": str(title)}
                    )
            return {
                "name": "Популярные плейлисты",
                "folders": playlist_folders,
                "tracks": [],
                "albums": [],
            }
        if node == "collection":
            collection_folders: list[dict[str, str]] = []
            for existing in await self.get_playlists():
                pid = existing.id.removeprefix(f"{self.id}:")
                collection_folders.append({"id": f"pl:{pid}", "name": existing.name})
            return {
                "name": "Коллекция",
                "folders": collection_folders,
                "tracks": [],
                "albums": [],
            }
        if node.startswith("pl:"):
            playlist = await self.get_playlist(node[3:])
            if playlist is None:
                return None
            return {
                "name": playlist.name or "Плейлист",
                "folders": [],
                "tracks": list(playlist.entries),
                "albums": [],
            }
        if node == "pinned":
            return {
                "name": "Закреплённое",
                "folders": [],
                "tracks": list(await self.get_starred()),
                "albums": [],
            }
        if node == "history":
            return {
                "name": "История прослушиваний",
                "folders": [],
                "tracks": await self._history_tracks(),
                "albums": [],
            }
        return None
