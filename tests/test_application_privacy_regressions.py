"""Privacy checks for the experimental, currently unregistered application cog."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from cogs.applications import Applications


@pytest.mark.asyncio
async def test_archive_fails_closed_when_privacy_cannot_be_verified():
    service = Applications(SimpleNamespace(db=object()))
    channel = SimpleNamespace(guild=SimpleNamespace(id=1))
    guild = SimpleNamespace(id=1, get_channel=lambda _: channel)
    with patch('cogs.applications.discord.TextChannel', type(channel)), \
         patch('cogs.applications.load_config', new=AsyncMock(return_value={})), \
         patch('cogs.applications.safe_review_channel', new=AsyncMock(return_value=False)):
        result, error = await service._archive_channel(guild, '23', {})
    assert result is None
    assert 'privacy' in error


@pytest.mark.asyncio
async def test_review_edit_does_not_send_answers_when_channel_now_unsafe():
    service = Applications(SimpleNamespace(db=object()))
    channel = SimpleNamespace(fetch_message=AsyncMock())
    guild = SimpleNamespace(id=1, get_channel=lambda _: channel)
    app = {'review_channel_id': '12', 'review_message_id': '13'}
    with patch('cogs.applications.apps.ensure_settings', new=AsyncMock(return_value={})), \
         patch('cogs.applications.load_config', new=AsyncMock(return_value={})), \
         patch('cogs.applications.safe_review_channel', new=AsyncMock(return_value=False)):
        assert not await service._refresh_review_message(guild, app)
    channel.fetch_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_panel_post_does_not_delete_or_send_without_delivery_recovery():
    service = Applications(SimpleNamespace(db=object()))
    permissions = SimpleNamespace(view_channel=True, send_messages=True, embed_links=True)
    channel = SimpleNamespace(id=22, guild=SimpleNamespace(id=1), permissions_for=lambda _: permissions,
                              send=AsyncMock())
    guild = SimpleNamespace(id=1, me=object())
    with patch('cogs.applications.discord.TextChannel', type(channel)), \
         patch('cogs.applications.apps.ensure_settings', new=AsyncMock(return_value={'panel_message_id': '42'})), \
         patch('core.application_delivery.reserve_panel', new=AsyncMock(return_value=None)):
        ok, message = await service.post_panel(guild, channel, 5)
    assert not ok
    assert 'already configured' in message
    channel.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_review_controls_reject_stale_message_and_wrong_channel():
    service = Applications(SimpleNamespace(db=object()))
    member = SimpleNamespace(guild_permissions=SimpleNamespace(administrator=True))
    channel = SimpleNamespace(id=25)
    interaction = SimpleNamespace(guild=SimpleNamespace(id=1), user=member,
                                  channel=channel, message=SimpleNamespace(id=71))
    with patch('cogs.applications.discord.Member', type(member)), \
         patch('cogs.applications.apps.ensure_settings', new=AsyncMock(return_value={'review_channel_id': '25'})), \
         patch('cogs.applications.apps.get_application', new=AsyncMock(return_value={'review_message_id': '72'})), \
         patch('cogs.applications.safe_review_channel', new=AsyncMock(return_value=True)) as check:
        assert not await service._can_review_interaction(interaction, 5)
        check.assert_not_awaited()
    interaction.message = None
    interaction.channel = SimpleNamespace(id=26)
    with patch('cogs.applications.discord.Member', type(member)), \
         patch('cogs.applications.apps.ensure_settings', new=AsyncMock(return_value={'review_channel_id': '25'})), \
         patch('cogs.applications.apps.get_application', new=AsyncMock(return_value={'review_message_id': '72'})), \
         patch('cogs.applications.safe_review_channel', new=AsyncMock(return_value=True)) as check:
        assert not await service._can_review_interaction(interaction, 5)
        check.assert_not_awaited()
