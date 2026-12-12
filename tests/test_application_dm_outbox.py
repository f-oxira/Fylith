import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import pytest
import pytest_asyncio
from core.database import Database
from core import applications as apps
from core import application_dm_delivery as dm
from cogs.applications import Applications


@pytest_asyncio.fixture
async def db(tmp_path):
    db = Database(str(tmp_path / 'db.sqlite'))
    await db.init()
    yield db
    await db.close()


async def submitted(db):
    await apps.set_settings(db, 1, enabled=True)
    q, _ = await apps.add_question(db, 1, 'Why?')
    aid, _ = await apps.create_draft(db, 1, 10)
    await apps.save_answers(db, 1, aid, 10, {str(q): 'hello'})
    assert (await apps.submit(db, 1, aid, 10))[0]
    return aid


@pytest.mark.asyncio
async def test_outbox_transaction_claim_once_and_manual_retry(db):
    aid = await submitted(db)
    item = await db.fetchone('SELECT * FROM staff_app_dm_outbox WHERE application_id=?', (aid,))
    claims = await asyncio.gather(*(dm.claim(db, 1, item['id']) for _ in range(10)))
    assert sum(x is not None for x in claims) == 1
    assert not await dm.resolve(db, 1, item['id'], 9, 'retry_failed')
    assert await dm.finish(db, 1, item['id'], 'failed')
    assert not await dm.resolve(db, 2, item['id'], 9, 'retry_failed')
    assert await dm.resolve(db, 1, item['id'], 9, 'retry_failed')
    assert await dm.claim(db, 1, item['id'])
    assert await dm.finish(db, 1, item['id'], 'uncertain')
    assert not await dm.resolve(db, 1, item['id'], 9, 'retry_failed')
    assert await dm.resolve(db, 1, item['id'], 9, 'mark_resolved')


@pytest.mark.asyncio
async def test_outdated_information_request_is_not_sent(db):
    aid = await submitted(db)
    assert await apps.request_information(db, 1, aid, 9, 'Details?')
    assert await apps.answer_information(db, 1, aid, 10, 'Sure')
    row = await db.fetchone("SELECT * FROM staff_app_dm_outbox WHERE kind='information_requested'")
    assert not await dm.claim(db, 1, row['id'])
    row = await db.fetchone('SELECT * FROM staff_app_dm_outbox WHERE id=?', (row['id'],))
    assert (row['state'], row['resolution']) == ('resolved', 'superseded')
    assert await apps.request_information(db, 1, aid, 9, 'Details?')
    rows = await db.fetchall("SELECT * FROM staff_app_dm_outbox WHERE kind='information_requested' ORDER BY id")
    assert len(rows) == 2
    assert rows[0]['state'] == 'resolved'
    assert await dm.claim(db, 1, rows[0]['id']) is None
    assert await dm.claim(db, 1, rows[1]['id'])


@pytest.mark.asyncio
async def test_older_outbox_completion_does_not_overwrite_latest_dm_summary(db):
    aid = await submitted(db)
    submitted_row = await db.fetchone("SELECT * FROM staff_app_dm_outbox WHERE kind='submitted'")
    assert await apps.request_information(db, 1, aid, 9, 'More detail')
    info_row = await db.fetchone("SELECT * FROM staff_app_dm_outbox WHERE kind='information_requested'")
    assert await dm.claim(db, 1, submitted_row['id'])
    assert (await apps.get_application(db, 1, aid))['applicant_dm_state'] == 'pending'
    assert await dm.claim(db, 1, info_row['id'])
    assert await dm.finish(db, 1, submitted_row['id'], 'sent')
    assert (await apps.get_application(db, 1, aid))['applicant_dm_state'] == 'sending'
    assert await dm.finish(db, 1, info_row['id'], 'sent')
    assert (await apps.get_application(db, 1, aid))['applicant_dm_state'] == 'sent'


@pytest.mark.asyncio
async def test_timeout_stays_uncertain_no_automatic_duplicate(db):
    aid = await submitted(db)
    user = SimpleNamespace(send=AsyncMock(side_effect=TimeoutError()))
    bot = SimpleNamespace(db=db, get_user=Mock(return_value=user), fetch_user=AsyncMock())
    service = Applications(bot)
    guild = SimpleNamespace(id=1, name='Example')
    await service._deliver_application_dms(guild, aid)
    await service._deliver_application_dms(guild, aid)
    assert user.send.await_count == 1
    row = await db.fetchone('SELECT * FROM staff_app_dm_outbox WHERE application_id=?', (aid,))
    assert row['state'] == 'uncertain'
    assert (await apps.get_application(db, 1, aid))['applicant_dm_state'] == 'uncertain'


@pytest.mark.asyncio
async def test_decision_and_outbox_are_atomic_and_single(db):
    aid = await submitted(db)
    results = await asyncio.gather(apps.decide(db, 1, aid, 9, 'accepted', 'yes'), apps.decide(db, 1, aid, 8, 'denied', 'no'))
    assert sum(results) == 1
    rows = await db.fetchall("SELECT kind FROM staff_app_dm_outbox WHERE application_id=? AND kind IN ('accepted','denied')", (aid,))
    assert len(rows) == 1
