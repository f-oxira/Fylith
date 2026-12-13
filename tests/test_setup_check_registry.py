from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio

from core.database import Database
from core import applications as apps
from core.config_store import load_config
from cogs.setup_check import additional_feature_inventory


@pytest_asyncio.fixture
async def db(tmp_path):
    database=Database(str(tmp_path/'readiness.db'))
    await database.init()
    yield database
    await database.close()


def make_cog(db,service=None):
    bot=SimpleNamespace(get_cog=Mock(return_value=service))
    return SimpleNamespace(db=db,bot=bot)


@pytest.mark.asyncio
async def test_readiness_inventory_reports_safe_closed_defaults(db):
    await apps.ensure_settings(db,1)
    guild=SimpleNamespace(id=1,get_channel=lambda _:None,get_role=lambda _:None,roles=[])
    lines=await additional_feature_inventory(make_cog(db),guild,await load_config(db,'1'))
    assert any(line.startswith('Applications: CLOSED') for line in lines)
    onboarding=next(line for line in lines if line.startswith('Onboarding: NOT CONFIGURED'))
    assert 'Onboarding channels are not configured.' in onboarding
    assert 'Private strike appeals: NOT CONFIGURED' in lines
    assert any(line.startswith('Tickets: NEEDS ATTENTION') for line in lines)
    assert any(line.startswith('Moderation: NEEDS ATTENTION') for line in lines)
    assert any(line.startswith('Events: PER-EVENT SETUP') for line in lines)


@pytest.mark.asyncio
async def test_readiness_inventory_surfaces_application_blockers(db):
    await apps.ensure_settings(db,1)
    await apps.set_settings(db,1,enabled=True)
    service=SimpleNamespace(_application_open_blockers=AsyncMock(return_value=['No panel','No private review']))
    guild=SimpleNamespace(id=1,get_channel=lambda _:None,get_role=lambda _:None,roles=[])
    lines=await additional_feature_inventory(make_cog(db,service),guild,await load_config(db,'1'))
    assert any(line.startswith('Applications: NEEDS ATTENTION') and 'No panel' in line for line in lines)
