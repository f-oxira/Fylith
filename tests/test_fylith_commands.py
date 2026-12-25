import time
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio

from core.config_store import DEFAULT_CONFIG
from core.database import Database
from cogs.fylith import FylithGroup


@pytest_asyncio.fixture
async def db(tmp_path):
    database = Database(str(tmp_path / 'bot.sqlite3'))
    await database.init()
    yield database
    await database.close()


@pytest.mark.asyncio
async def test_fylith_status_reports_gateway_database_uptime_and_setup(db):
    bot = SimpleNamespace(db=db, is_ready=lambda: True, latency=0.025, operator_start=time.monotonic() - 60)
    guild = SimpleNamespace(id=1)
    interaction = SimpleNamespace(guild=guild, response=SimpleNamespace(send_message=AsyncMock()))

    await FylithGroup(bot).get_command('status').callback(FylithGroup(bot), interaction)

    embed = interaction.response.send_message.await_args.kwargs['embed']
    fields = {field.name: field.value for field in embed.fields}
    assert fields['Gateway'] == 'Connected'
    assert fields['Database'].startswith('Online')
    assert fields['Process uptime'].endswith('seconds')
    assert fields['Server setup'].startswith('Not initialized')
    assert interaction.response.send_message.await_args.kwargs['ephemeral'] is True


@pytest.mark.asyncio
async def test_fylith_setup_is_manager_only_and_idempotent(db):
    cfg = deepcopy(DEFAULT_CONFIG)
    cfg['roles']['manager_role_ids'] = ['3']
    await db.set_config('1', cfg)

    role = SimpleNamespace(id=3, position=1)
    member = SimpleNamespace(id=5, roles=[role], guild_permissions=SimpleNamespace(administrator=False))
    guild = SimpleNamespace(
        id=1,
        owner_id=99,
        default_role=SimpleNamespace(id=1),
        get_member=lambda user_id: member if user_id == member.id else None,
        get_role=lambda role_id: role if role_id == role.id else None,
        roles=[role],
    )
    member.guild = guild
    bot = SimpleNamespace(db=db)
    group = FylithGroup(bot)

    for expected in ('initialized for this server', 'already initialized'):
        interaction = SimpleNamespace(guild=guild, user=member, response=SimpleNamespace(send_message=AsyncMock()))
        with patch('cogs.fylith.discord.Member', SimpleNamespace):
            await group.get_command('setup').callback(group, interaction)
        assert expected in interaction.response.send_message.await_args.args[0]

    row = await db.fetchone('SELECT initialized_by FROM fylith_guild_setup WHERE guild_id=?', ('1',))
    assert row['initialized_by'] == '5'
    assert (await db.fetchone('SELECT COUNT(*) AS count FROM fylith_guild_setup'))['count'] == 1

    outsider = SimpleNamespace(id=6, roles=[], guild_permissions=SimpleNamespace(administrator=False), guild=guild)
    denied = SimpleNamespace(guild=guild, user=outsider, response=SimpleNamespace(send_message=AsyncMock()))
    with patch('cogs.fylith.discord.Member', SimpleNamespace):
        await group.get_command('setup').callback(group, denied)
    assert 'Only Manager+' in denied.response.send_message.await_args.args[0]
    assert (await db.fetchone('SELECT COUNT(*) AS count FROM fylith_guild_setup'))['count'] == 1


@pytest.mark.asyncio
async def test_fylith_operator_check_only_reports_callers_own_operator_membership(db):
    group = FylithGroup(SimpleNamespace(db=db))
    interaction = SimpleNamespace(
        guild=SimpleNamespace(id=1),
        user=SimpleNamespace(id=42),
        response=SimpleNamespace(send_message=AsyncMock()),
    )
    with patch.dict('os.environ', {'BOT_OPERATOR_IDS': '42,77'}):
        await group.get_command('operator-check').callback(group, interaction)
    assert 'configured as a bot operator' in interaction.response.send_message.await_args.args[0]
    assert interaction.response.send_message.await_args.kwargs['ephemeral'] is True
