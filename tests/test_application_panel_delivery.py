import asyncio

import pytest
import pytest_asyncio

from core import application_delivery as delivery
from core import applications
from core.database import Database


@pytest_asyncio.fixture
async def db(tmp_path):
    db = Database(str(tmp_path / 'bot.db'))
    await db.init()
    yield db
    await db.close()


@pytest.mark.asyncio
async def test_open_readiness_blocks_incomplete_setup(db):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from cogs.applications import Applications, ApplicationsGroup

    await applications.ensure_settings(db, 1)
    bot = SimpleNamespace(db=db, get_cog=lambda name: service, user=SimpleNamespace(id=55))
    service = Applications(bot)
    service._safe_review_channel = AsyncMock(return_value=(None, 'Review channel is not configured.'))
    group = ApplicationsGroup(bot)
    guild = SimpleNamespace(id=1, get_channel=lambda _: None, fetch_channel=AsyncMock())
    blockers = await group._application_open_blockers(guild)
    assert any('reviewer roles' in item.lower() for item in blockers)
    assert any('question' in item.lower() for item in blockers)
    assert any('panel channel' in item.lower() for item in blockers)
    assert any('accepted' in item.lower() and 'archive' in item.lower() for item in blockers)
    assert any('staff role' in item.lower() and 'acceptance' in item.lower() for item in blockers)
    assert any('denied' in item.lower() and 'archive' in item.lower() for item in blockers)


@pytest.mark.asyncio
async def test_open_readiness_passes_only_with_complete_private_setup(db):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from cogs.applications import Applications, ApplicationsGroup

    await applications.ensure_settings(db,1)
    await applications.set_settings(db,1,panel_channel_id='10',panel_message_id='11',review_channel_id='20',
                                    accepted_channel_id='21',denied_channel_id='22',reviewer_role_ids=['30'],accepted_role_ids=['40'])
    await applications.add_question(db,1,'Why?')
    class FakeTextChannel:pass
    panel=FakeTextChannel();panel.id=10;panel.guild=SimpleNamespace(id=1)
    panel.fetch_message=AsyncMock(return_value=SimpleNamespace(author=SimpleNamespace(id=55),components=[object()]))
    review=SimpleNamespace(id=20)
    archive=SimpleNamespace(id=21)
    bot=SimpleNamespace(db=db,user=SimpleNamespace(id=55),get_cog=lambda name:service)
    service=Applications(bot)
    service._config_issues=lambda guild,settings:[]
    service._safe_review_channel=AsyncMock(return_value=(review,None))
    service._archive_channel=AsyncMock(return_value=(archive,None))
    group=ApplicationsGroup(bot)
    guild=SimpleNamespace(id=1,get_channel=lambda channel_id:panel,fetch_channel=AsyncMock(return_value=panel))
    with pytest.MonkeyPatch.context() as patcher:
        patcher.setattr('cogs.applications.discord.TextChannel',FakeTextChannel)
        blockers=await group._application_open_blockers(guild)
    assert blockers==[]
    panel.fetch_message.assert_awaited_once_with(11)
    service._archive_channel.assert_awaited()


@pytest.mark.asyncio
async def test_concurrent_reservation_and_persistent_resolution(db):
    await applications.ensure_settings(db, 1)
    results = await asyncio.gather(*(delivery.reserve_panel(db, 1, 22, i) for i in range(10)))
    intent = next(x for x in results if x)
    assert sum(x is not None for x in results) == 1
    assert await delivery.mark_uncertain(db, 1, intent['id'])
    assert not await delivery.reserve_panel(db, 1, 22, 3)
    assert not await delivery.record_panel(db, 2, intent['id'], 22, 99)
    assert await delivery.record_panel(db, 1, intent['id'], 22, 99, resolver_id=5)
    settings = await applications.get_settings(db, 1)
    assert (settings['panel_channel_id'], settings['panel_message_id']) == ('22', '99')
    row = await db.fetchone('SELECT * FROM staff_app_message_intents WHERE id=?', (intent['id'],))
    assert (row['state'], row['resolved_by']) == ('sent', '5')
    assert not await delivery.reserve_panel(db, 1, 22, 5)


@pytest.mark.asyncio
async def test_confirmed_missing_preserves_history_and_allows_new_attempt(db):
    await applications.ensure_settings(db, 1)
    first = await delivery.reserve_panel(db, 1, 22, 4)
    assert await delivery.mark_uncertain(db, 1, first['id'])
    assert not await delivery.confirm_panel_missing(db, 2, first['id'], 8)
    assert await delivery.confirm_panel_missing(db, 1, first['id'], 8)
    second = await delivery.reserve_panel(db, 1, 22, 4)
    assert first['id'] != second['id'] and first['marker'] != second['marker']
    rows = await db.fetchall('SELECT state,resolved_by FROM staff_app_message_intents ORDER BY id')
    assert [(r['state'], r['resolved_by']) for r in rows] == [('missing', '8'), ('sending', None)]


@pytest.mark.asyncio
async def test_configuration_conflict_records_id_and_prevents_retry(db):
    await applications.ensure_settings(db, 1)
    intent = await delivery.reserve_panel(db, 1, 22, 4)
    await applications.set_settings(db, 1, panel_channel_id='23')
    assert not await delivery.record_panel(db, 1, intent['id'], 22, 99)
    row = await db.fetchone('SELECT * FROM staff_app_message_intents WHERE id=?', (intent['id'],))
    assert (row['state'], row['message_id']) == ('uncertain', '99')
    assert not await delivery.confirm_panel_missing(db, 1, intent['id'], 4)
    assert not await delivery.reserve_panel(db, 1, 23, 4)
    assert (await applications.get_settings(db, 1))['panel_message_id'] is None


@pytest.mark.asyncio
async def test_ambiguous_panel_send_requires_inspection_before_retry(db):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock, patch
    from cogs.applications import Applications

    await applications.ensure_settings(db, 1)
    bot = SimpleNamespace(db=db, user=SimpleNamespace(id=55), add_view=Mock())
    service = Applications(bot)
    perms = SimpleNamespace(view_channel=True, send_messages=True, embed_links=True, read_message_history=True)
    channel = SimpleNamespace(id=22, guild=SimpleNamespace(id=1), permissions_for=lambda _: perms,
                              send=AsyncMock(side_effect=TimeoutError()), fetch_message=AsyncMock())
    guild = SimpleNamespace(id=1, name='Example', me=object(), fetch_channel=AsyncMock(return_value=channel))
    with patch('cogs.applications.discord.TextChannel', type(channel)):
        ok, _ = await service.post_panel(guild, channel, 3)
        assert not ok
        row = await db.fetchone('SELECT * FROM staff_app_message_intents WHERE guild_id=?', ('1',))
        assert row['state'] == 'uncertain'
        assert not (await service.post_panel(guild, channel, 3))[0]
        assert channel.send.await_count == 1
        message = SimpleNamespace(id=99, author=bot.user, embeds=[SimpleNamespace(footer=SimpleNamespace(text=row['marker']))])
        channel.fetch_message.return_value = message
        result = await service.resolve_panel(guild, 3, message_id='99')
        assert 'recorded' in result
        assert (await applications.get_settings(db, 1))['panel_message_id'] == '99'
        assert bot.add_view.call_count == 1
