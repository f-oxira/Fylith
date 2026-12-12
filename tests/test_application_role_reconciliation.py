from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
import pytest_asyncio

from core.database import Database
from core import applications as apps
from cogs.applications import Applications


class Role:
    def __init__(self, ident):
        self.id = ident
        self.managed = False

    def __ge__(self, other):
        return False


class Member:
    def __init__(self, roles=(), failure=None, failure_after=False):
        self.roles = list(roles)
        self.failure = failure
        self.failure_after = failure_after
        self.add_calls = 0

    async def add_roles(self, role, **kwargs):
        self.add_calls += 1
        if self.failure and not self.failure_after:
            exc, self.failure = self.failure, None
            raise exc
        self.roles.append(role)
        if self.failure:
            exc, self.failure = self.failure, None
            raise exc


@pytest_asyncio.fixture
async def db(tmp_path):
    db = Database(str(tmp_path / 'db.sqlite'))
    await db.init()
    yield db
    await db.close()


async def accepted_with_role(db):
    await apps.set_settings(db, 1, enabled=True, accepted_role_ids=['77'])
    q, _ = await apps.add_question(db, 1, 'Why?')
    aid, _ = await apps.create_draft(db, 1, 10)
    await apps.save_answers(db, 1, aid, 10, {str(q): 'hello'})
    assert (await apps.submit(db, 1, aid, 10))[0]
    assert await apps.decide(db, 1, aid, 9, 'accepted', 'welcome')
    return aid


def guild_for(member):
    role = Role(77)
    return SimpleNamespace(id=1, me=SimpleNamespace(top_role=object()), get_role=lambda ident: role if int(ident) == 77 else None, fetch_member=AsyncMock(return_value=member))


@pytest.mark.asyncio
async def test_definite_role_failure_needs_manager_retry_and_reconciles(db):
    aid = await accepted_with_role(db)
    member = Member(failure=__import__('discord').Forbidden(SimpleNamespace(status=403, reason='Forbidden'), 'no permission'))
    guild = guild_for(member)
    service = Applications(SimpleNamespace(db=db))
    assert '1 failed' in await service.apply_role_intents_for_application(guild, aid)
    row = await db.fetchone('SELECT state FROM staff_app_role_intents WHERE application_id=?', (aid,))
    assert row['state'] == 'failed'
    assert 'Explicitly request retry' in await service.resolve_role_intent(guild, aid, 77, 9)
    assert 'queued' in await service.resolve_role_intent(guild, aid, 77, 9, retry_if_missing=True)
    row = await db.fetchone('SELECT state FROM staff_app_role_intents WHERE application_id=?', (aid,))
    assert row['state'] == 'pending'
    assert '1 applied' in await service.apply_role_intents_for_application(guild, aid)
    assert member.add_calls == 2
    app = await apps.get_application(db, 1, aid)
    assert app['role_apply_state'] == 'applied'


@pytest.mark.asyncio
async def test_ambiguous_role_change_detected_without_duplicate_add(db):
    aid = await accepted_with_role(db)
    member = Member(failure=TimeoutError('connection lost after request'), failure_after=True)
    guild = guild_for(member)
    service = Applications(SimpleNamespace(db=db))
    assert '1 failed' in await service.apply_role_intents_for_application(guild, aid)
    row = await db.fetchone('SELECT state FROM staff_app_role_intents WHERE application_id=?', (aid,))
    assert row['state'] == 'uncertain'
    assert 'recorded' in await service.resolve_role_intent(guild, aid, 77, 9)
    assert member.add_calls == 1
    row = await db.fetchone('SELECT state FROM staff_app_role_intents WHERE application_id=?', (aid,))
    assert row['state'] == 'applied'
