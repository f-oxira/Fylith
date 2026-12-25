from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
import pytest_asyncio
from core.database import Database, now_epoch
from core.onboarding_completion import mark_complete,set_completion_roles
from cogs.staff_onboarding import StaffOnboarding


class Role:
    def __init__(self,ident):self.id=ident;self.managed=False
    def __ge__(self,other):return False

class Member:
    def __init__(self,roles=(),failure=None,after=False):self.roles=list(roles);self.failure=failure;self.after=after;self.calls=0
    async def add_roles(self,role,**kwargs):
        self.calls+=1
        if self.failure and not self.after:
            exc,self.failure=self.failure,None
            raise exc
        self.roles.append(role)
        if self.failure:
            exc,self.failure=self.failure,None
            raise exc

@pytest_asyncio.fixture
async def db(tmp_path):
    database=Database(str(tmp_path/'db.sqlite'));await database.init()
    await database.execute("INSERT INTO staff_onboarding_roles(guild_id,role_id,notebook_category_id) VALUES('1','4','9')")
    await database.execute("INSERT INTO staff_onboarding_members(guild_id,user_id,role_id,status,notebook_id,notebook_state,resources_state,updated_at) VALUES('1','10','4','accepted','50','ready','sent',?)",(now_epoch(),))
    yield database
    await database.close()

def make_guild(member):
    roles={70:Role(70)}
    return SimpleNamespace(id=1,me=SimpleNamespace(top_role=object(),guild_permissions=SimpleNamespace(manage_roles=True)),fetch_member=AsyncMock(return_value=member),get_role=lambda ident:roles.get(int(ident)))

@pytest.mark.asyncio
async def test_successful_completion_assigns_once_and_restart_is_idempotent(db):
    await set_completion_roles(db,1,4,[70])
    assert await mark_complete(db,1,10)
    m=Member([Role(4)]);guild=make_guild(m);service=StaffOnboarding(SimpleNamespace(db=db))
    await service.process_completion_roles(guild)
    await service.process_completion_roles(guild)
    row=await db.fetchone("SELECT state FROM staff_onboarding_completion_role_intents WHERE guild_id='1'")
    assert row['state']=='applied' and m.calls==1

@pytest.mark.asyncio
async def test_uncertain_assignment_is_not_retried_and_requires_role_inspection(db):
    await set_completion_roles(db,1,4,[70]);assert await mark_complete(db,1,10)
    m=Member([Role(4)],failure=TimeoutError('response lost after mutation'),after=True)
    guild=make_guild(m);service=StaffOnboarding(SimpleNamespace(db=db))
    await service.process_completion_roles(guild)
    await service.process_completion_roles(guild)
    row=await db.fetchone("SELECT state FROM staff_onboarding_completion_role_intents WHERE guild_id='1'")
    assert row['state']=='uncertain' and m.calls==1
    from core.onboarding_completion import resolve_intent
    assert await resolve_intent(db,1,10,4,70,9,'mark_applied')
    assert (await db.fetchone("SELECT state FROM staff_onboarding_completion_role_intents WHERE guild_id='1'"))['state']=='applied'

@pytest.mark.asyncio
async def test_definite_failure_is_attention_state_until_explicit_retry(db):
    import discord
    await set_completion_roles(db,1,4,[70]);assert await mark_complete(db,1,10)
    error=discord.Forbidden(SimpleNamespace(status=403,reason='Forbidden'),'no permission')
    m=Member([Role(4)],failure=error);guild=make_guild(m);service=StaffOnboarding(SimpleNamespace(db=db))
    await service.process_completion_roles(guild)
    await service.process_completion_roles(guild)
    row=await db.fetchone("SELECT state FROM staff_onboarding_completion_role_intents WHERE guild_id='1'")
    assert row['state']=='failed' and m.calls==1
    from core.onboarding_completion import resolve_intent
    assert await resolve_intent(db,1,10,4,70,9,'retry_failed')
    await service.process_completion_roles(guild)
    row=await db.fetchone("SELECT state FROM staff_onboarding_completion_role_intents WHERE guild_id='1'")
    assert row['state']=='applied' and m.calls==2
