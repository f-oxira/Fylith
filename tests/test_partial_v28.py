import os, unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from cogs.operator_view import OperatorDismiss
from cogs.giveaways import Giveaways

class PartialTests(unittest.IsolatedAsyncioTestCase):
    async def test_dismiss_requires_owner_and_current_operator(self):
        with patch.dict(os.environ, {'BOT_OPERATOR_IDS':'42,43'}):
            view=OperatorDismiss(42)
            interaction=SimpleNamespace(user=SimpleNamespace(id=43),response=SimpleNamespace(send_message=AsyncMock()))
            self.assertFalse(await view.interaction_check(interaction))
            interaction.user.id=42
            self.assertTrue(await view.interaction_check(interaction))
            with patch.dict(os.environ, {'BOT_OPERATOR_IDS':'43'}):
                self.assertFalse(await view.interaction_check(interaction))
