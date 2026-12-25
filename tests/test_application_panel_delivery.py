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


def test_applications_config_command_has_interactive_controls():
    from types import SimpleNamespace
    from cogs.applications import ApplicationConfigView

    view = ApplicationConfigView(SimpleNamespace())
    assert len([item for item in view.children if isinstance(item, __import__('discord').ui.ChannelSelect)]) == 4
    assert any(getattr(item, 'label', '') == 'More settings and next steps' for item in view.children)
    assert all(item.row in (None, 4) for item in view.children)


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
    panel.fetch_message.assert_not_awaited()
    service._archive_channel.assert_awaited()


@pytest.mark.asyncio
async def test_previously_posted_panel_in_another_channel_remains_usable_after_repost(db):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from cogs.applications import Applications, ApplicationApplyView

    class Member:
        id = 4
    await applications.ensure_settings(db, 1)
    await applications.set_settings(db, 1, enabled=True, panel_channel_id='23', panel_message_id='100')
    await db.execute("""INSERT INTO staff_app_message_intents
        (guild_id,kind,subject_id,destination_id,marker,state,message_id,created_at,updated_at,actor_id)
        VALUES('1','panel','panel','22','old-panel-marker','sent','99',1,1,'3')""")
    bot = SimpleNamespace(db=db, user=SimpleNamespace(id=55))
    service = Applications(bot)
    service.start_or_resume = AsyncMock()
    bot.get_cog = lambda _: service
    interaction = SimpleNamespace(
        guild=SimpleNamespace(id=1),
        user=Member(),
        channel_id=22,
        message=SimpleNamespace(id=99, author=bot.user),
        response=SimpleNamespace(send_message=AsyncMock()),
    )
    view = ApplicationApplyView(bot, 1)
    with pytest.MonkeyPatch.context() as patcher:
        patcher.setattr('cogs.applications.discord.Member', Member)
        await view._apply(interaction)
    service.start_or_resume.assert_awaited_once_with(interaction)
    interaction.response.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_apply_sends_one_question_embed_at_a_time_and_waits_for_each_answer(db):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch
    from cogs.applications import Applications

    class Member:
        id = 4
        bot = False
        send = AsyncMock(side_effect=[SimpleNamespace(id=800)] + [SimpleNamespace(id=900 + n) for n in range(7)])

    class DMChannel:
        send = AsyncMock()
        fetch_message = AsyncMock()

    await applications.ensure_settings(db, 1)
    await applications.set_settings(db, 1, enabled=True)
    for idx in range(7):
        await applications.add_question(db, 1, f'Full application question {idx + 1}?')
    member = Member()
    guild = SimpleNamespace(id=1, get_member=lambda uid: member)
    bot = SimpleNamespace(db=db, user=SimpleNamespace(id=55), get_guild=lambda gid: guild)
    service = Applications(bot)
    bot.get_cog = lambda _: service
    service._post_application_message = AsyncMock(return_value=(True, None))
    service._deliver_application_dms = AsyncMock()
    interaction = SimpleNamespace(
        guild=guild, user=member,
        response=SimpleNamespace(defer=AsyncMock(),send_message=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()),
    )

    with (
        patch('cogs.applications.discord.Member', Member),
        patch('cogs.applications.discord.DMChannel', DMChannel),
    ):
        await service.start_or_resume(interaction)
        intro = member.send.await_args.kwargs
        assert intro['embed'].title == 'Application #1 ready'
        assert intro['view'].children[0].label == 'Continue to questions'
        session = await db.fetchone("SELECT * FROM staff_app_dm_sessions WHERE user_id='4'")
        assert (session['state'],session['question_index'],session['prompt_message_id'])==('paused',0,None)
        assert member.send.await_count == 1

        continue_interaction=SimpleNamespace(
            guild=None,user=member,
            response=SimpleNamespace(send_message=AsyncMock()),
        )
        await intro['view']._open(continue_interaction)
        first_prompt = member.send.await_args.kwargs['embed']
        assert first_prompt.title.endswith('Question 1/7')
        assert 'Full application question 1?' in first_prompt.description
        assert 'normal DM message' in first_prompt.description
        assert member.send.await_count == 2

        for idx in range(7):
            answer = SimpleNamespace(
                guild=None, id=500 + idx, content=f'Answer {idx + 1}', author=member,
                channel=DMChannel(),
            )
            await service.on_message(answer)
            if idx < 6:
                assert member.send.await_count == idx + 3
                next_prompt = member.send.await_args.kwargs['embed']
                assert next_prompt.title.endswith(f'Question {idx + 2}/7')
                assert f'Full application question {idx + 2}?' in next_prompt.description

    submitted = await applications.get_application(db, 1, 1)
    assert submitted['status'] == 'pending'
    assert submitted['answers'] == {str(i + 1): f'Answer {i + 1}' for i in range(7)}
    service._post_application_message.assert_awaited_once()
    service._deliver_application_dms.assert_awaited_once_with(guild, 1)


@pytest.mark.asyncio
async def test_final_dm_page_submits_against_the_original_guild(db):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from cogs.applications import Applications

    await applications.ensure_settings(db, 1)
    await applications.set_settings(db, 1, enabled=True)
    question_id, _ = await applications.add_question(db, 1, 'Why apply?')
    draft_id, _ = await applications.create_draft(db, 1, 4)
    await applications.save_answers(db, 1, draft_id, 4, {str(question_id): 'Because I can help.'})
    member = SimpleNamespace(id=4)
    guild = SimpleNamespace(id=1, get_member=lambda uid: member)
    bot = SimpleNamespace(db=db, get_guild=lambda gid: guild)
    service = Applications(bot)
    service._post_application_message = AsyncMock(return_value=(True, None))
    service._deliver_application_dms = AsyncMock()

    result = await service.submit_draft_for_member(1, 4, {'id': draft_id})

    submitted = await applications.get_application(db, 1, draft_id)
    assert submitted['status'] == 'pending'
    assert 'submitted' in result.lower()
    service._post_application_message.assert_awaited_once()
    service._deliver_application_dms.assert_awaited_once_with(guild, draft_id)


@pytest.mark.asyncio
async def test_resuming_saved_draft_sends_first_unanswered_question(db):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from cogs.applications import Applications

    await applications.ensure_settings(db, 1)
    await applications.set_settings(db, 1, enabled=True)
    question_ids=[]
    for i in range(3):
        qid,_=await applications.add_question(db,1,f'Question {i+1}?')
        question_ids.append(str(qid))
    draft_id,_=await applications.create_draft(db,1,4)
    await applications.save_answers(db,1,draft_id,4,{question_ids[0]:'Saved answer'})
    await db.execute("INSERT INTO staff_app_dm_sessions(guild_id,application_id,user_id,question_index,state,created_at,updated_at) VALUES('1',?, '4', 0, 'paused', 1, 1)",(draft_id,))

    member=SimpleNamespace(id=4,send=AsyncMock(return_value=SimpleNamespace(id=901)))
    guild=SimpleNamespace(id=1)
    service=Applications(SimpleNamespace(db=db,user=SimpleNamespace(id=55)))
    sent,message=await service.start_dm_conversation(guild,member,await applications.get_draft(db,1,draft_id,4))

    assert sent
    assert 'Question 2/3' in message
    embed=member.send.await_args.kwargs['embed']
    assert embed.title.endswith('Question 2/3')
    assert 'Question 2?' in embed.description
    session=await db.fetchone("SELECT * FROM staff_app_dm_sessions WHERE guild_id='1' AND application_id=?",(draft_id,))
    assert (session['state'],session['question_index'],session['prompt_message_id'])==('active',1,'901')


@pytest.mark.asyncio
async def test_applications_history_is_private_filtered_guild_scoped_and_excludes_answers(db):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    import discord
    from cogs.applications import ApplicationsGroup

    for guild_id, user_id, status, stamp, answers in (
        ('1', '7001', 'accepted', 100, '{"1":"PRIVATE ANSWER"}'),
        ('1', '7002', 'denied', 200, '{"1":"ANOTHER SECRET"}'),
        ('1', '7003', 'pending', 300, '{}'),
        ('2', '8001', 'accepted', 400, '{}'),
    ):
        await db.execute(
            'INSERT INTO staff_applications(guild_id,user_id,status,questions,answers,created_at,submitted_at,updated_at) VALUES(?,?,?,?,?,?,?,?)',
            (guild_id, user_id, status, '[]', answers, stamp, stamp, stamp),
        )

    metadata=await applications.list_application_history(db,1)
    assert metadata and set(metadata[0])=={'id','user_id','status','submitted_at','updated_at'}
    group = ApplicationsGroup(SimpleNamespace(db=db))
    group._reviewer_or_manager = AsyncMock(return_value=True)
    response = SimpleNamespace(send_message=AsyncMock())
    interaction = SimpleNamespace(guild=SimpleNamespace(id=1), response=response)
    await group.get_command('history').callback(group, interaction)

    kwargs = response.send_message.await_args.kwargs
    assert kwargs['ephemeral'] is True
    mentions = kwargs['allowed_mentions']
    assert not mentions.everyone and not mentions.users and not mentions.roles and not mentions.replied_user
    embed = kwargs['embed']
    assert len(embed.fields) == 2
    rendered = '\n'.join((field.name + '\n' + field.value) for field in embed.fields)
    assert '7001' in rendered and '7002' in rendered
    assert '8001' not in rendered and '7003' not in rendered
    assert 'PRIVATE ANSWER' not in rendered and 'ANOTHER SECRET' not in rendered


@pytest.mark.asyncio
async def test_applications_history_status_filter_and_reviewer_gate(db):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from discord import app_commands
    from cogs.applications import ApplicationsGroup

    for status, uid in (('accepted', '10'), ('denied', '11')):
        await db.execute(
            'INSERT INTO staff_applications(guild_id,user_id,status,questions,answers,created_at,updated_at) VALUES(?,?,?,?,?,?,?)',
            ('1', uid, status, '[]', '{}', 1, 1),
        )
    group = ApplicationsGroup(SimpleNamespace(db=db))
    group._reviewer_or_manager = AsyncMock(return_value=True)
    response = SimpleNamespace(send_message=AsyncMock())
    interaction = SimpleNamespace(guild=SimpleNamespace(id=1), response=response)
    await group.get_command('history').callback(
        group, interaction, app_commands.Choice(name='Denied', value='denied'),
    )
    fields = response.send_message.await_args.kwargs['embed'].fields
    assert len(fields) == 1 and 'denied' in fields[0].name and '11' in fields[0].value

    denied = ApplicationsGroup(SimpleNamespace(db=db))
    denied_response = SimpleNamespace(send_message=AsyncMock())
    denied_interaction = SimpleNamespace(
        guild=SimpleNamespace(id=1), user=SimpleNamespace(id=12), response=denied_response,
    )
    await denied.get_command('history').callback(denied, denied_interaction)
    denied_response.send_message.assert_awaited_once()
    assert denied_response.send_message.await_args.kwargs['ephemeral'] is True


@pytest.mark.asyncio
async def test_open_command_does_not_block_on_readiness_report(db):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch
    from cogs.applications import ApplicationsGroup

    group = ApplicationsGroup(SimpleNamespace(db=db))
    group._manager_only = AsyncMock(return_value=True)
    interaction = SimpleNamespace(
        guild=SimpleNamespace(id=1),
        response=SimpleNamespace(send_message=AsyncMock()),
    )
    with patch('cogs.applications.apps.set_settings', new=AsyncMock()) as save_settings:
        await group.get_command('open').callback(group, interaction)
    save_settings.assert_awaited_once_with(db, 1, enabled=True)
    assert 'open' in interaction.response.send_message.await_args.args[0].lower()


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
    second = await delivery.reserve_panel(db, 1, 22, 5)
    assert second and second['id'] != intent['id']
    assert await delivery.record_panel(db, 1, second['id'], 22, 100)
    settings = await applications.get_settings(db, 1)
    assert settings['panel_message_id'] == '100'
    assert (await db.fetchone("SELECT COUNT(*) AS n FROM staff_app_message_intents WHERE guild_id='1' AND kind='panel' AND state='sent'"))['n'] == 2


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
async def test_panel_can_be_posted_to_a_different_channel_without_setup_conflict(db):
    await applications.ensure_settings(db, 1)
    await applications.set_settings(db, 1, panel_channel_id='23')
    intent = await delivery.reserve_panel(db, 1, 22, 4)
    assert intent
    assert await delivery.record_panel(db, 1, intent['id'], 22, 99)
    settings = await applications.get_settings(db, 1)
    assert (settings['panel_channel_id'], settings['panel_message_id']) == ('22', '99')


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
        sent_embed = channel.send.await_args.kwargs['embed']
        assert sent_embed.footer.text == 'Example'
        row = await db.fetchone('SELECT * FROM staff_app_message_intents WHERE guild_id=?', ('1',))
        assert row['state'] == 'uncertain'
        assert not (await service.post_panel(guild, channel, 3))[0]
        assert channel.send.await_count == 1
        message = SimpleNamespace(id=99, author=bot.user,
                                  embeds=[SimpleNamespace(title='Staff applications')],
                                  components=[SimpleNamespace(children=[SimpleNamespace(custom_id='staff-app:apply:1')])])
        channel.fetch_message.return_value = message
        result = await service.resolve_panel(guild, 3, message_id='99')
        assert 'recorded' in result
        assert (await applications.get_settings(db, 1))['panel_message_id'] == '99'
        assert bot.add_view.call_count == 1


@pytest.mark.asyncio
async def test_manager_can_post_panel_in_command_channel_without_setup_or_opening_apps(db):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from cogs.applications import ApplicationsGroup

    class FakeTextChannel:
        pass

    await applications.ensure_settings(db, 1)
    guild = SimpleNamespace(id=1, get_channel=lambda _: None, fetch_channel=AsyncMock())
    channel = FakeTextChannel()
    channel.id = 22
    channel.guild = guild
    service = SimpleNamespace(post_panel=AsyncMock(return_value=(True, 'posted')))
    group = ApplicationsGroup(SimpleNamespace(db=db, get_cog=lambda _: service))
    group._manager_only = AsyncMock(return_value=True)
    interaction = SimpleNamespace(
        guild=guild,
        channel=channel,
        user=SimpleNamespace(id=4),
        response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()),
    )
    with pytest.MonkeyPatch.context() as patcher:
        patcher.setattr('cogs.applications.discord.TextChannel', FakeTextChannel)
        await group.get_command('panel').callback(group, interaction, None)

    service.post_panel.assert_awaited_once_with(guild, channel, 4)
    interaction.followup.send.assert_awaited_once_with('posted', ephemeral=True)
    # Sending a panel does not implicitly open applications.
    assert not (await applications.get_settings(db, 1))['enabled']
