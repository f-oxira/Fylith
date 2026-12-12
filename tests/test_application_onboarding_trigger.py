from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import pytest
import pytest_asyncio
from core.database import Database
from cogs.applications import Applications

class Role:
    def __init__(self,ident,position=1):self.id=ident;self.position=position

@pytest_asyncio.fixture
async def db(tmp_path):
    database=Database(str(tmp_path/'db.sqlite'));await database.init()
    yield database
    await database.close()

@pytest.mark.asyncio
async def test_accepted_application_dispatches_to_configured_onboarding_trigger(db):
    await db.execute("INSERT INTO staff_onboarding_settings(guild_id,enabled,baseline_ready) VALUES('1',1,1)")
    await db.execute("INSERT INTO staff_onboarding_roles(guild_id,role_id,notebook_category_id) VALUES('1','4','9')")
    member=SimpleNamespace(id=10,roles=[Role(4)])
    guild=SimpleNamespace(id=1,fetch_member=AsyncMock(return_value=member))
    service=SimpleNamespace(observe=AsyncMock())
    bot=SimpleNamespace(db=db,get_cog=Mock(return_value=service))
    await Applications(bot)._maybe_trigger_onboarding(guild,10,22)
    service.observe.assert_awaited_once_with(guild,member)
    row=await db.fetchone('SELECT kind FROM staff_app_events WHERE guild_id=? AND application_id=?',( '1',22))
    assert row['kind']=='onboarding_trigger_processed'

@pytest.mark.asyncio
async def test_acceptance_persists_onboarding_intent_and_waits_for_roles(db):
    from core import applications as apps

    await apps.ensure_settings(db,1)
    await apps.set_settings(db,1,enabled=True,accepted_role_ids=['42'],trigger_onboarding=True)
    q,_=await apps.add_question(db,1,'Why?')
    aid,_=await apps.create_draft(db,1,10)
    assert await apps.save_answers(db,1,aid,10,{str(q):'I can help.'})
    assert (await apps.submit(db,1,aid,10))[0]
    assert await apps.decide(db,1,aid,20,'accepted','Good fit')
    intent=await db.fetchone('SELECT * FROM staff_app_onboarding_intents WHERE guild_id=? AND application_id=?',('1',aid))
    assert intent['state']=='pending'

    service=Applications(SimpleNamespace(db=db,get_guild=Mock(return_value=SimpleNamespace(id=1))))
    service._maybe_trigger_onboarding=AsyncMock(return_value='done')
    await service._process_onboarding_intents()
    assert not service._maybe_trigger_onboarding.await_count
    assert (await db.fetchone('SELECT state FROM staff_app_onboarding_intents WHERE application_id=?',(aid,)))['state']=='pending'

    await db.execute("UPDATE staff_app_role_intents SET state='applied' WHERE guild_id='1' AND application_id=?",(aid,))
    await service._process_onboarding_intents()
    service._maybe_trigger_onboarding.assert_awaited_once_with(service.bot.get_guild(1),10,aid)
    assert (await db.fetchone('SELECT state FROM staff_app_onboarding_intents WHERE application_id=?',(aid,)))['state']=='done'
    await service._process_onboarding_intents()
    assert service._maybe_trigger_onboarding.await_count==1

    await db.execute("UPDATE staff_app_onboarding_intents SET state='skipped' WHERE guild_id='1' AND application_id=?",(aid,))
    assert await apps.retry_onboarding_intent(db,1,aid,99)
    assert (await db.fetchone('SELECT state FROM staff_app_onboarding_intents WHERE application_id=?',(aid,)))['state']=='pending'
    assert not await apps.retry_onboarding_intent(db,1,aid,99)


@pytest.mark.asyncio
async def test_onboarding_trigger_is_deferred_when_not_enabled_or_not_matching(db):
    service=SimpleNamespace(observe=AsyncMock())
    bot=SimpleNamespace(db=db,get_cog=Mock(return_value=service))
    guild=SimpleNamespace(id=1,fetch_member=AsyncMock(return_value=SimpleNamespace(id=10,roles=[Role(5)])))
    await db.execute("INSERT INTO staff_onboarding_settings(guild_id,enabled,baseline_ready) VALUES('1',0,1)")
    await Applications(bot)._maybe_trigger_onboarding(guild,10,23)
    assert not service.observe.await_count
    row=await db.fetchone('SELECT kind FROM staff_app_events WHERE application_id=23')
    assert row['kind']=='onboarding_trigger_not_ready'
    await db.execute("UPDATE staff_onboarding_settings SET enabled=1 WHERE guild_id='1'")
    await db.execute("INSERT INTO staff_onboarding_roles(guild_id,role_id,notebook_category_id) VALUES('1','4','9')")
    await Applications(bot)._maybe_trigger_onboarding(guild,10,24)
    assert not service.observe.await_count
    row=await db.fetchone('SELECT kind FROM staff_app_events WHERE application_id=24')
    assert row['kind']=='onboarding_trigger_no_matching_role'
