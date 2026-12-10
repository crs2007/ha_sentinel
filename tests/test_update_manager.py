"""Install ordering and restart handling (issue #3)."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.ha_sentinel import update_manager as um
from custom_components.ha_sentinel.models import Decision, SentinelConfig, UpdateCandidate


def _c(provider, slug):
    return UpdateCandidate(provider=provider, slug=slug, name=slug, current_version="1", new_version="2")


def test_install_order():
    cs = [_c("core", "os"), _c("hacs", "a/b"), _c("core", "core"), _c("addon", "x"), _c("core", "supervisor")]
    order = [c.slug for c in sorted(cs, key=um.install_order)]
    assert order == ["supervisor", "x", "a/b", "core", "os"]


@pytest.mark.asyncio
async def test_one_restart_install_last_and_others_deferred():
    calls = []

    def _prov(cands):
        p = MagicMock()
        p.available = True
        p.fetch_candidates = AsyncMock(return_value=cands)
        async def inst(c):
            calls.append(c.slug)
        p.install = inst
        return p

    core = _prov([_c("core", "os"), _c("core", "core"), _c("core", "supervisor")])
    addon = _prov([_c("addon", "x")])
    with patch.object(um, "GitHubClient"), patch.object(um, "VersionTracker") as vt, \
         patch.object(um, "async_get_clientsession"), \
         patch.object(um, "Store") as store_class, \
         patch.object(um.policy_engine, "decide", return_value=Decision(action="INSTALL", reason="")) , \
         patch.object(um.notifier, "notify_summary", new=AsyncMock()), \
         patch.object(um.backup, "create_backup", new=AsyncMock()):
        vt.return_value.update = AsyncMock()
        vt.return_value.async_save = AsyncMock()
        store_class.return_value.async_save = AsyncMock()
        m = um.UpdateManager(MagicMock(), SentinelConfig(backup_before_upgrade=False))
        m._providers = [core, addon]
        await m.run_cycle(install=True)

    assert calls == ["supervisor", "x", "core"]


@pytest.mark.asyncio
async def test_backup_failure_blocks_install():
    p = MagicMock()
    p.install = AsyncMock()
    with patch.object(um, "GitHubClient"), patch.object(um, "VersionTracker"), \
         patch.object(um, "async_get_clientsession"), \
         patch.object(um.backup, "create_backup", new=AsyncMock(return_value=False)):
        m = um.UpdateManager(MagicMock(), SentinelConfig(backup_before_upgrade=True))
        c = UpdateCandidate(provider="addon", slug="x", name="x", current_version="1", new_version="2", backup_supported=True)
        assert await m._install_one(c, p) is False
    p.install.assert_not_awaited()


@pytest.mark.asyncio
async def test_addon_cycle_uses_one_combined_backup_before_installs():
    candidates = [
        UpdateCandidate(
            provider="addon", slug=slug, name=slug, current_version="1", new_version="2",
            backup_supported=True,
        )
        for slug in ("one", "two")
    ]
    calls = []
    provider = MagicMock()
    provider.name = "addon"
    provider.available = True
    provider.fetch_candidates = AsyncMock(return_value=candidates)

    async def install(candidate):
        calls.append(candidate.slug)

    provider.install = install
    with patch.object(um, "GitHubClient"), patch.object(um, "VersionTracker") as vt, \
         patch.object(um, "async_get_clientsession"), \
         patch.object(um.policy_engine, "decide", return_value=Decision("INSTALL", "")), \
         patch.object(um.notifier, "notify_summary", new=AsyncMock()), \
         patch.object(um.backup, "create_addon_backup", new=AsyncMock(return_value=True)) as combined, \
         patch.object(um.backup, "create_backup", new=AsyncMock()) as individual:
        vt.return_value.update = AsyncMock()
        vt.return_value.async_save = AsyncMock()
        manager = um.UpdateManager(MagicMock(), SentinelConfig(backup_before_upgrade=True))
        manager._providers = [provider]
        await manager.run_cycle(install=True)

    combined.assert_awaited_once_with(manager.hass, candidates)
    individual.assert_not_awaited()
    assert calls == ["one", "two"]


@pytest.mark.asyncio
async def test_install_slug_blocklisted_and_unknown_raise():
    from homeassistant.exceptions import ServiceValidationError

    with patch.object(um, "GitHubClient"), patch.object(um, "VersionTracker"), \
         patch.object(um, "async_get_clientsession"):
        m = um.UpdateManager(MagicMock(), SentinelConfig(blocklist=["bad"]))
        m._providers = []
        with pytest.raises(ServiceValidationError):
            await m.install_slug("bad")
        with pytest.raises(ServiceValidationError):
            await m.install_slug("nothing")


@pytest.mark.asyncio
async def test_concurrent_cycles_install_once():
    import asyncio

    installs = []
    cand = _c("addon", "x")
    p = MagicMock()
    p.available = True
    p.fetch_candidates = AsyncMock(return_value=[cand])

    async def inst(c):
        await asyncio.sleep(0.01)
        installs.append(c.slug)

    p.install = inst
    state = {"done": False}

    def decide(c, *_):
        # After the first install the update would no longer be pending.
        return Decision(action="SKIP" if state["done"] else "INSTALL", reason="")

    async def fetch():
        return [] if installs else [cand]

    p.fetch_candidates = fetch
    with patch.object(um, "GitHubClient"), patch.object(um, "VersionTracker") as vt, \
         patch.object(um, "async_get_clientsession"), \
         patch.object(um.policy_engine, "decide", return_value=Decision(action="INSTALL", reason="")), \
         patch.object(um.notifier, "notify_summary", new=AsyncMock()):
        vt.return_value.update = AsyncMock()
        vt.return_value.async_save = AsyncMock()
        m = um.UpdateManager(MagicMock(), SentinelConfig(backup_before_upgrade=False))
        m._providers = [p]
        await asyncio.gather(m.run_cycle(install=True), m.run_cycle(install=True))
    assert installs == ["x"]


@pytest.mark.asyncio
async def test_install_slug_uses_cached_candidate_without_refetching_providers():
    candidate = UpdateCandidate(
        provider="addon",
        slug="core_ssh",
        name="SSH",
        current_version="1.0",
        new_version="2.0",
        aliases=("addon_ssh",),
    )
    provider = MagicMock()
    provider.name = "addon"
    provider.install = AsyncMock()
    provider.fetch_candidates = AsyncMock(side_effect=AssertionError("must use cache"))
    with patch.object(um, "GitHubClient"), patch.object(um, "VersionTracker"), \
         patch.object(um, "async_get_clientsession"):
        manager = um.UpdateManager(
            MagicMock(), SentinelConfig(backup_before_upgrade=False)
        )
    manager._candidate_cache = [(candidate, provider)]

    await manager.install_slug("addon_ssh")

    provider.install.assert_awaited_once_with(candidate)
    provider.fetch_candidates.assert_not_awaited()
    assert manager._candidate_cache == []


@pytest.mark.asyncio
async def test_candidate_tracking_is_bounded_and_concurrent():
    import asyncio

    candidates = [_c("hacs", f"owner/repo-{index}") for index in range(12)]
    provider = MagicMock()
    provider.name = "hacs"
    provider.available = True
    provider.fetch_candidates = AsyncMock(return_value=candidates)
    active = 0
    maximum_active = 0

    async def track(_candidate):
        nonlocal active, maximum_active
        active += 1
        maximum_active = max(maximum_active, active)
        await asyncio.sleep(0.005)
        active -= 1

    with patch.object(um, "GitHubClient"), patch.object(um, "VersionTracker") as vt, \
         patch.object(um, "async_get_clientsession"), \
         patch.object(um.policy_engine, "decide", return_value=Decision("SKIP", "")), \
         patch.object(um.notifier, "notify_summary", new=AsyncMock()):
        vt.return_value.update = AsyncMock(side_effect=track)
        vt.return_value.async_save = AsyncMock()
        manager = um.UpdateManager(MagicMock(), SentinelConfig())
        manager._providers = [provider]
        await manager.check_now()

    assert maximum_active == um.TRACKER_UPDATE_CONCURRENCY
    assert vt.return_value.update.await_count == len(candidates)
