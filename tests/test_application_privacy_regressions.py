"""Privacy and fail-closed readiness regression checks for applications."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from cogs.applications import Applications


def test_config_readiness_requires_manage_roles_for_acceptance():
    class Role:
        managed=False
        name='Staff'
        def is_default(self):return False
        def __ge__(self,other):return False
    member=SimpleNamespace(guild_permissions=SimpleNamespace(manage_roles=False),top_role=Role())
    guild=SimpleNamespace(get_channel=lambda _:None,get_role=lambda _:Role(),me=member)
    service=Applications(SimpleNamespace(db=object()))
    issues=service._config_issues(guild,{'panel_channel_id':None,'review_channel_id':None,'accepted_role_ids':['123'],'reviewer_role_ids':['456']})
    assert any('Manage Roles' in issue for issue in issues)


def test_config_readiness_flags_deleted_reviewer_role():
    service=Applications(SimpleNamespace(db=object()))
    guild=SimpleNamespace(get_channel=lambda _:None,get_role=lambda _:None,me=None)
    issues=service._config_issues(guild,{'panel_channel_id':None,'review_channel_id':None,'accepted_role_ids':[],'reviewer_role_ids':['123']})
    assert any('reviewer role' in issue.lower() and 'no longer exists' in issue.lower() for issue in issues)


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



@pytest.mark.asyncio
async def test_channel_select_resolves_partial_selection_with_guild_fetch():
    """ChannelSelect values are resolved against the current guild before saving."""
    from cogs.applications import ApplicationConfigChannelSelect

    class TextChannel:
        def __init__(self, guild):
            self.id = 99
            self.guild = guild
            self.mention = '<#99>'

        def permissions_for(self, _member):
            return SimpleNamespace(view_channel=True, send_messages=True, embed_links=True)

    guild = SimpleNamespace(id=1, me=object(), get_channel=lambda _channel_id: None)
    channel = TextChannel(guild)
    guild.fetch_channel = AsyncMock(return_value=channel)
    settings = {'enabled': False, 'panel_channel_id': None}
    bot = SimpleNamespace(db=object())
    select = SimpleNamespace(
        bot=bot,
        field='panel_channel_id',
        values=[SimpleNamespace(id=99)],  # partial component value, not TextChannel
    )
    interaction = SimpleNamespace(
        guild=guild,
        response=SimpleNamespace(send_message=AsyncMock()),
    )

    with patch('cogs.applications.discord.TextChannel', TextChannel), \\
         patch('cogs.applications.is_manager', new=AsyncMock(return_value=True)), \\
         patch('cogs.applications.apps.ensure_settings', new=AsyncMock(return_value=settings)), \\
         patch('cogs.applications.apps.set_settings', new=AsyncMock()) as save:
        await ApplicationConfigChannelSelect.callback(select, interaction)

    guild.fetch_channel.assert_awaited_once_with(99)
    save.assert_awaited_once_with(bot.db, 1, panel_channel_id='99', panel_message_id=None)
    interaction.response.send_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_channel_select_rejects_non_text_channel_returned_by_guild_fetch():
    from cogs.applications import ApplicationConfigChannelSelect

    class TextChannel:
        pass

    guild = SimpleNamespace(id=1, get_channel=lambda _channel_id: None)
    guild.fetch_channel = AsyncMock(return_value=SimpleNamespace(id=99, guild=guild))
    select = SimpleNamespace(
        bot=SimpleNamespace(db=object()),
        field='panel_channel_id',
        values=[SimpleNamespace(id=99)],
    )
    interaction = SimpleNamespace(
        guild=guild,
        response=SimpleNamespace(send_message=AsyncMock()),
    )

    with patch('cogs.applications.discord.TextChannel', TextChannel), \\
         patch('cogs.applications.is_manager', new=AsyncMock(return_value=True)), \\
         patch('cogs.applications.apps.ensure_settings', new=AsyncMock(return_value={'enabled': False})), \\
         patch('cogs.applications.apps.set_settings', new=AsyncMock()) as save:
        await ApplicationConfigChannelSelect.callback(select, interaction)

    save.assert_not_awaited()
    assert 'Choose a text channel' in interaction.response.send_message.await_args.args[0]
