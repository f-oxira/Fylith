from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio

from core.database import Database
from core import applications as apps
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
    lines=await additional_feature_inventory(make_cog(db),SimpleNamespace(id=1,get_channel=lambda _:None),{})
    assert any(line.startswith('Applications: CLOSED') for line in lines)
    assert 'Onboarding: NOT CONFIGURED' in lines
    assert 'Private strike appeals: NOT CONFIGURED' in lines


@pytest.mark.asyncio
async def test_readiness_inventory_surfaces_application_blockers(db):
    await apps.ensure_settings(db,1)
    await apps.set_settings(db,1,enabled=True)
    service=SimpleNamespace(_application_open_blockers=AsyncMock(return_value=['No panel','No private review']))
    lines=await additional_feature_inventory(make_cog(db,service),SimpleNamespace(id=1,get_channel=lambda _:None),{})
    assert any(line.startswith('Applications: NEEDS ATTENTION') and 'No panel' in line for line in lines)
