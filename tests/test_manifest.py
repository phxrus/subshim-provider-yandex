"""Manifest conformance check for YandexProvider (issue #20).

Uses ``subshim.testkit.plugin.check_manifest`` from ``subshim[testkit]``.
Skipped when the testkit extra is not installed, so this optional check does
not block the default gate.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from subshim_provider_yandex.provider import YandexProvider


def test_manifest_file_exists_next_to_module() -> None:
    """manifest.json ships next to the provider module so check_manifest can
    locate it (issue #20). Fails if the wheel omits package data."""
    import subshim_provider_yandex.provider as provider_module

    manifest_path = Path(provider_module.__file__).parent / "manifest.json"
    assert manifest_path.exists(), f"manifest.json missing at {manifest_path}"


def test_manifest_conformance_passes() -> None:
    """check_manifest raises nothing for YandexProvider: manifest.json is a
    valid JSON object with no ``capabilities`` key and an allowed ``stage``
    label (docs/provider-template.md section 2, ADR 0012)."""
    try:
        from subshim.testkit.plugin import check_manifest
    except ImportError:  # pragma: no cover - testkit optional in the default env
        pytest.skip("subshim[testkit] not installed, check_manifest unavailable")

    check_manifest(YandexProvider)
