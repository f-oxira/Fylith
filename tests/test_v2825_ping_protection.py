import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
import discord
from core.database import Database
from cogs.ping_protection import PingProtectionGroup, NOTICE, keywords


class PingProtectionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        self.bot=SimpleNamespace(db=self.db,user=SimpleNamespace(id=111111111111111111))
        self.group=PingProtectionGroup(self.bot)
        self.rules=[]
        async def create(**kw):
            rule=SimpleNamespace(id=999,name=kw['name'],creator_id=self.bot.user.id,event_type=kw['event_type'],trigger=kw['trigger'],actions=kw['actions'],enabled=kw['enabled'],exempt_role_ids=set(),exempt_channel_ids=set())
            async def edit(**changes):
                for k in ('trigger','enabled','actions'):
                    if k in changes:setattr(rule,k,changes[k])
                return rule
            rule.edit=AsyncMock(side_effect=edit);self.rules.append(rule);return rule
        self.guild=SimpleNamespace(id=1,create_automod_rule=AsyncMock(side_effect=create),fetch_automod_rules=AsyncMock(side_effect=lambda:self.rules),fetch_automod_rule=AsyncMock(side_effect=lambda n:next(r for r in self.rules if r.id==n)))
        await self.group.settings('1')
    async def asyncTearDown(self):await self.db.close();self.tmp.cleanup()
    async def desire(self,users,state='pending'):
        import json
        await self.db.execute('UPDATE ping_protection_rules SET desired_users=?,state=? WHERE guild_id=?',(json.dumps(users),state,'1'))
    async def test_create_edit_and_disable_only_owned_rule(self):
        uid='123456789012345678';other='234567890123456789'
        await self.desire([uid]);self.assertIn('created',await self.group.reconcile(self.guild))
        rule=self.rules[0]
        self.assertEqual(rule.trigger.keyword_filter,keywords([uid]));self.assertEqual(rule.actions[0].custom_message,NOTICE)
        await self.desire([uid,other]);self.assertIn('updated',await self.group.reconcile(self.guild))
        self.assertEqual(rule.trigger.keyword_filter,keywords([uid,other]))
        await self.desire([]);self.assertIn('updated',await self.group.reconcile(self.guild))
        self.assertFalse(rule.enabled)
        self.assertEqual(rule.trigger.keyword_filter,keywords([uid,other]))
        self.guild.create_automod_rule.assert_awaited_once()
    async def test_external_changes_are_not_overwritten(self):
        uid='123456789012345678';await self.desire([uid]);await self.group.reconcile(self.guild)
        rule=self.rules[0];rule.exempt_role_ids.add(42)
        await self.desire([]);result=await self.group.reconcile(self.guild)
        self.assertIn('differs',result);rule.edit.assert_not_awaited()
    async def test_uncertain_create_recovers_existing_without_duplicate(self):
        uid='123456789012345678';await self.desire([uid])
        underlying=self.guild.create_automod_rule.side_effect
        async def lost(**kw):await underlying(**kw);raise RuntimeError('response lost')
        self.guild.create_automod_rule.side_effect=lost
        self.assertIn('not confirmed',await self.group.reconcile(self.guild))
        self.assertIn('recovered',await self.group.reconcile(self.guild))
        self.guild.create_automod_rule.assert_awaited_once()
        row=await self.db.fetchone('SELECT * FROM ping_protection_rules');self.assertEqual(row['state'],'ready')
    async def test_uncertain_create_absent_needs_confirmation(self):
        await self.desire(['123456789012345678'])
        self.guild.create_automod_rule.side_effect=RuntimeError('lost')
        await self.group.reconcile(self.guild)
        result=await self.group.reconcile(self.guild)
        self.assertIn('confirm_missing',result)
        self.guild.create_automod_rule.assert_awaited_once()
    async def test_edits_reconcile_if_response_lost(self):
        a='123456789012345678';b='234567890123456789';await self.desire([a]);await self.group.reconcile(self.guild)
        rule=self.rules[0];apply=rule.edit.side_effect
        async def lost(**kw):await apply(**kw);raise RuntimeError('response lost')
        rule.edit.side_effect=lost;await self.desire([a,b]);self.assertIn('not confirmed',await self.group.reconcile(self.guild))
        self.assertIn('verified',await self.group.reconcile(self.guild));rule.edit.assert_awaited_once()

    async def test_legacy_rule_notice_is_upgraded_without_recreating_rule(self):
        uid='123456789012345678'
        await self.desire([uid])
        await self.group.reconcile(self.guild)
        rule=self.rules[0]
        from cogs.ping_protection import LEGACY_NOTICE
        rule.actions=[discord.AutoModRuleAction(type=discord.AutoModRuleActionType.block_message,custom_message=LEGACY_NOTICE)]
        await self.db.execute("UPDATE ping_protection_rules SET applied_keywords=?,applied_enabled=1,state='ready' WHERE guild_id=?",( __import__('json').dumps(keywords([uid])), '1'))
        await self.desire([uid,'234567890123456789'])
        result=await self.group.reconcile(self.guild)
        self.assertIn('updated',result)
        self.assertEqual(rule.actions[0].custom_message,NOTICE)
        self.guild.create_automod_rule.assert_awaited_once()

    def test_keyword_capacity(self):
        with self.assertRaises(ValueError):keywords(['123'])
        with self.assertRaises(ValueError):keywords([str(100000000000000000+x) for x in range(501)])
