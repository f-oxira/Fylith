import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
import pytest_asyncio

from core.database import Database
from core import applications as apps
from core import application_delivery as delivery
from cogs.applications import Applications, ApplicationCommandReviewView, application_embed, application_question_embed, _elapsed_text


def test_application_question_embed_prompts_one_question_and_limits_answer():
    app = {'id': 17, 'questions': [{'id': 12, 'label': 'Why apply?', 'required': True, 'max_length': 5000}]}
    embed = application_question_embed(app, 1, 10, 0)
    assert embed.title.endswith('Question 1/1')
    assert 'Why apply?' in embed.description
    assert 'normal DM message' in embed.description
    assert 'do not need to reply' in embed.description
    assert '2000 characters' in embed.description
    assert embed.footer.text == 'staff-app-question:1:17:10:0'


@pytest_asyncio.fixture
async def db(tmp_path):
    db = Database(str(tmp_path / 'db.sqlite'))
    await db.init()
    yield db
    await db.close()


async def pending(db):
    await apps.set_settings(db, 1, enabled=True, review_channel_id='22', accepted_channel_id='23', denied_channel_id='24')
    q, _ = await apps.add_question(db, 1, 'Why?')
    aid, _ = await apps.create_draft(db, 1, 10)
    await apps.save_answers(db, 1, aid, 10, {str(q): 'hello'})
    assert (await apps.submit(db, 1, aid, 10))[0]
    return aid


def test_application_review_command_controls_and_elapsed_content():
    assert _elapsed_text(0, now=93_780) == 'unknown'
    assert _elapsed_text(100, now=93_880) == '1d 2h 3m'
    view = ApplicationCommandReviewView(SimpleNamespace(), 1, 42)
    assert [button.label for button in view.children] == ['Accept', 'Deny']
    embed = application_embed({
        'id': 42,
        'user_id': '10',
        'status': 'pending',
        'submitted_at': 100,
        'questions': [{'id': 1, 'label': 'Why?'}],
        'answers': {'1': 'I would like to help.'},
    })
    fields = {field.name: field.value for field in embed.fields}
    assert '10' in fields['Applicant']
    assert fields['Elapsed']
    assert fields['Q1: Why?'] == 'I would like to help.'


@pytest.mark.asyncio
async def test_persistent_review_controls_restore_for_information_requested_after_restart(db):
    await apps.ensure_settings(db,1)
    await apps.set_settings(db,1,panel_message_id='100')
    for status,message_id in (('pending','201'),('information_requested','202')):
        await db.execute('INSERT INTO staff_applications(guild_id,user_id,status,questions,answers,created_at,updated_at,review_message_id,review_channel_id) VALUES(?,?,?,?,?,?,?,?,?)',
                         ('1',message_id,status,'[]','{}',1,1,message_id,'22'))
    await db.execute('INSERT INTO staff_applications(guild_id,user_id,status,questions,answers,created_at,updated_at) VALUES(?,?,?,?,?,?,?)',
                     ('1','203','draft','[]','{}',1,1))
    bot=SimpleNamespace(db=db,user=SimpleNamespace(id=55),add_view=Mock(),wait_until_ready=AsyncMock(),is_closed=Mock(return_value=True))
    service=Applications(bot)
    await service.cog_load()
    await service._role_task
    review_views=[call.args[0] for call in bot.add_view.call_args_list if call.args and call.args[0].children and str(call.args[0].children[0].custom_id).startswith('staff-app:review:')]
    assert len(review_views)==2
    assert {view.application_id for view in review_views}=={1,2}
    restored_ids=[str(call.args[0].children[0].custom_id) for call in bot.add_view.call_args_list if call.args and call.args[0].children]
    assert any(value.startswith('staff-app:dmcontinue:1:3:203') for value in restored_ids)
    assert any(value.startswith('staff-app:dminfo:1:2:202') for value in restored_ids)


@pytest.mark.asyncio
async def test_review_concurrent_reservation_and_record(db):
    aid = await pending(db)
    calls = await asyncio.gather(*(delivery.reserve_application_message(db, 1, aid, 'review', 22, 9) for _ in range(12)))
    assert len([x for x in calls if x]) == 1
    intent = next(x for x in calls if x)
    assert not await delivery.record_application_message(db, 2, intent['id'], 22, 50)
    assert await delivery.record_application_message(db, 1, intent['id'], 22, 50)
    app = await apps.get_application(db, 1, aid)
    assert (app['review_channel_id'], app['review_message_id']) == ('22', '50')
    assert not await delivery.reserve_application_message(db, 1, aid, 'review', 22, 9)


@pytest.mark.asyncio
async def test_review_conflict_preserves_sent_id_and_never_retries(db):
    aid = await pending(db)
    intent = await delivery.reserve_application_message(db, 1, aid, 'review', 22, 9)
    await apps.set_settings(db, 1, review_channel_id='33')
    assert not await delivery.record_application_message(db, 1, intent['id'], 22, 50)
    row = await db.fetchone('SELECT * FROM staff_app_message_intents WHERE id=?', (intent['id'],))
    assert (row['state'], row['message_id']) == ('uncertain', '50')
    assert not await delivery.confirm_application_message_missing(db, 1, intent['id'], 9)
    assert not await delivery.reserve_application_message(db, 1, aid, 'review', 33, 9)


@pytest.mark.asyncio
async def test_archive_requires_decision_and_correct_destination(db):
    aid = await pending(db)
    assert not await delivery.reserve_application_message(db, 1, aid, 'archive', 23, 9)
    assert await apps.decide(db, 1, aid, 9, 'denied', 'reason')
    assert not await delivery.reserve_application_message(db, 1, aid, 'archive', 23, 9)
    intent = await delivery.reserve_application_message(db, 1, aid, 'archive', 24, 9)
    assert await delivery.mark_uncertain(db, 1, intent['id'])
    assert await delivery.confirm_application_message_missing(db, 1, intent['id'], 9)
    retry = await delivery.reserve_application_message(db, 1, aid, 'archive', 24, 9)
    assert retry and retry['marker'] != intent['marker']
    assert await delivery.record_application_message(db, 1, retry['id'], 24, 77, resolver_id=9)
    assert (await apps.get_application(db, 1, aid))['archive_message_id'] == '77'


@pytest.mark.asyncio
async def test_unconfirmed_review_is_not_repeated_and_can_be_resolved(db):
    aid = await pending(db)
    app = await apps.get_application(db, 1, aid)
    settings = await apps.get_settings(db, 1)
    bot = SimpleNamespace(db=db, user=SimpleNamespace(id=55), add_view=Mock())
    service = Applications(bot)
    channel = SimpleNamespace(id=22, send=AsyncMock(side_effect=TimeoutError()), fetch_message=AsyncMock())
    guild = SimpleNamespace(id=1, fetch_channel=AsyncMock(return_value=channel))
    service._safe_review_channel = AsyncMock(return_value=(channel, None))
    with patch('cogs.applications.safe_review_channel', new=AsyncMock(return_value=True)), patch('cogs.applications.load_config', new=AsyncMock(return_value={})):
        assert not (await service._post_application_message(guild, app, settings, 'review', 9))[0]
        assert not (await service._post_application_message(guild, app, settings, 'review', 9))[0]
        assert channel.send.await_count == 1
        row = await db.fetchone('SELECT * FROM staff_app_message_intents WHERE guild_id=? AND kind=?', ('1', 'review'))
        channel.fetch_message.return_value = SimpleNamespace(id=50, author=bot.user, embeds=[SimpleNamespace(footer=SimpleNamespace(text=row['marker']))])
        result = await service.resolve_application_message(guild, aid, 'review', 9, message_id='50')
        assert 'recorded' in result
    assert (await apps.get_application(db, 1, aid))['review_message_id'] == '50'
