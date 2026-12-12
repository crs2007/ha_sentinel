"""Tests for Sentinel configuration compatibility."""
from __future__ import annotations

from custom_components.ha_sentinel.models import SentinelConfig


def test_legacy_hacs_provider_option_migrates_to_marketplace():
    config = SentinelConfig.from_options(
        {"enabled_providers": ["core", "addon", "hacs"]}
    )

    assert config.enabled_providers == ["core", "addon", "marketplace"]


def test_marketplace_provider_is_the_new_default():
    config = SentinelConfig()

    assert config.enabled_providers == ["core", "addon", "marketplace"]
