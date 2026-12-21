"""Smoke tests: package imports and entry point is declared in built metadata."""

from __future__ import annotations

import importlib.metadata

import pytest


def test_package_imports() -> None:
    """The provider package can be imported."""
    import subshim_provider_yandex  # noqa: F401

    assert subshim_provider_yandex.__version__ == "0.4.1"


def test_entry_point_declared() -> None:
    """The subshim.providers entry point is declared in package metadata."""
    dist = importlib.metadata.distribution("subshim-provider-yandex")
    yandex_eps = [
        ep
        for ep in dist.entry_points
        if ep.group == "subshim.providers" and ep.name == "yandex"
    ]
    assert yandex_eps, f"yandex entry point missing in {dist.metadata['Name']}"
    assert yandex_eps[0].value == "subshim_provider_yandex.provider:YandexProvider"


@pytest.mark.parametrize("attr", ["id", "name", "capabilities"])
def test_provider_class_attributes(attr: str) -> None:
    """The provider class declares the required ClassVar attributes."""
    from subshim_provider_yandex.provider import YandexProvider

    assert hasattr(YandexProvider, attr)
    value = getattr(YandexProvider, attr)
    assert value is not None
