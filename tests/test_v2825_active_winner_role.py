import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from core.database import Database, now_iso
from cogs.active_winner_role import ActiveWinnerRole, ActiveWinnerRoleGroup


class Role:
    def __init__(self,id,position=1,permissions=0):
        self.id=id;self.position=position;self.permissions=SimpleNamespace(value=permissions)
        self.managed=False;self.mentionable=True;self.mention=f'<@&{id}>'
    def __lt__(self,other):return self.position<other.position
    def __ge__(self,other):return self.position>=other.position


class Member:
    def __init__(self,id,roles=None):
        self.id=id;self.roles=roles or []
        self.add_roles=AsyncMock(side_effect=self._add)
        self.remove_roles=AsyncMock(side_effect=self._remove)
    async def _add(self,role,**kwargs):
        if not any(x.id==role.id for x in self.roles):self.roles.append(role)
    async def _remove(self,role,**kwargs):
        self.roles=[x for x in self.roles if x.id!=role.id]


class ActiveWinnerRoleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        self.role=Role(30);self.other=Role(31);self.top=Role(99,99);self.default=Role(1,0)
        self.member=Member(10)
        self.guild=SimpleNamespace(id=1,default_role=self.default,channels=[],me=SimpleNamespace(top_role=self.top,guild_permissions=SimpleNamespace(manage_roles=True)))
        self.guild.get_role=lambda n:{30:self.role,31:self.other}.get(n)
        self.guild.fetch_member=AsyncMock(return_value=self.member)
        self.bot=SimpleNamespace(db=self.db,get_guild=lambda _:self.guild)
        self.service=ActiveWinnerRole(self.bot)
        self.gid=0

    async def asyncTearDown(self):
        await self.db.close();self.tmp.cleanup()

    async def new_winner(self,channel):
        gid=await self.db.execute("INSERT INTO giveaways(guild_id,prize,host_id,duration,winner_count,created_at) VALUES('1','gift','20',60,1,?)",(now_iso(),))
        gw=dict(await self.db.get_giveaway_by_id(gid));await self.db.reserve_winner_job(gid,'10')
        await self.db.register_winner_channel(gw,'10',str(channel),None)
        return (await self.db.fetchone('SELECT id FROM tickets WHERE channel_id=?',(str(channel),)))['id']

    async def close(self,tid):
        return await self.db.close_ticket_record(tid,'1',100,('closed',now_iso(),'20',None,None,None,'ok','20'))

    async def row(self,rid=30):
        return await self.db.fetchone('SELECT * FROM active_winner_role_grants WHERE guild_id=\'1\' AND user_id=\'10\' AND role_id=?',(str(rid),))

    async def enable(self,role=None):
        return await self.service.configure(self.guild,role or self.role,20)

    async def test_multiple_open_real_winners_and_last_close(self):
        first=await self.new_winner(60);second=await self.new_winner(61)
        await self.enable();await self.service.reconcile_guild(self.guild)
        self.member.add_roles.assert_awaited_once();self.assertEqual((await self.row())['state'],'owned')
        await self.close(first);await self.service.reconcile_guild(self.guild)
        self.member.remove_roles.assert_not_awaited()
        await self.close(second);await self.service.reconcile_guild(self.guild)
        self.member.remove_roles.assert_awaited_once();self.assertEqual((await self.row())['state'],'released')
        self.assertEqual(self.member.roles,[])
        actions=[r['action'] for r in await self.db.fetchall('SELECT action FROM active_winner_role_audit ORDER BY id')]
        self.assertIn('configure',actions);self.assertIn('state:owned',actions);self.assertIn('state:released',actions)

    async def test_configuration_audit_failure_rolls_back_new_or_replacement_role(self):
        await self.db.execute("CREATE TRIGGER fail_config_audit BEFORE INSERT ON active_winner_role_audit WHEN NEW.action='configure' BEGIN SELECT RAISE(ABORT,'injected'); END")
        with self.assertRaises(Exception):await self.enable()
        self.assertIsNone(await self.db.fetchone('SELECT * FROM active_winner_role_settings'))
        await self.db.execute('DROP TRIGGER fail_config_audit')
        await self.enable()
        await self.db.execute("CREATE TRIGGER fail_config_audit BEFORE INSERT ON active_winner_role_audit WHEN NEW.action='configure' BEGIN SELECT RAISE(ABORT,'injected'); END")
        with self.assertRaises(Exception):await self.enable(self.other)
        row=await self.db.fetchone('SELECT * FROM active_winner_role_settings')
        self.assertEqual((row['role_id'],row['enabled']),('30',1))

    async def test_disable_audit_failure_leaves_setting_enabled(self):
        await self.enable()
        await self.db.execute("CREATE TRIGGER fail_disable_audit BEFORE INSERT ON active_winner_role_audit WHEN NEW.action='disable' BEGIN SELECT RAISE(ABORT,'injected'); END")
        with self.assertRaises(Exception):await self.service.disable(self.guild,20)
        self.assertEqual((await self.db.fetchone('SELECT enabled FROM active_winner_role_settings'))['enabled'],1)
        self.assertIsNone(await self.db.fetchone("SELECT 1 FROM active_winner_role_audit WHERE action='disable'"))

    async def test_manual_resolution_audit_failure_does_not_adopt_role(self):
        await self.service.state(1,10,30,'uncertain_add','lost response')
        self.member.roles=[self.role]
        await self.db.execute("CREATE TRIGGER fail_resolve_audit BEFORE INSERT ON active_winner_role_audit WHEN NEW.action='resolve:adopt' BEGIN SELECT RAISE(ABORT,'injected'); END")
        with self.assertRaises(Exception):await self.service.resolve(self.guild,self.member,self.role,'adopt',20)
        row=await self.row()
        self.assertEqual((row['state'],row['last_error']),('uncertain_add','lost response'))
        self.assertIsNone(await self.db.fetchone("SELECT 1 FROM active_winner_role_audit WHERE action='state:owned'"))
        self.member.remove_roles.assert_not_awaited()

    async def test_preexisting_role_is_not_removed_on_close_or_disable(self):
        tid=await self.new_winner(60);self.member.roles=[self.role]
        await self.enable();await self.service.reconcile_guild(self.guild)
        self.assertEqual((await self.row())['state'],'external');self.member.add_roles.assert_not_awaited()
        await self.close(tid);await self.service.disable(self.guild,20);await self.service.reconcile_guild(self.guild)
        self.member.remove_roles.assert_not_awaited();self.assertIn(self.role,self.member.roles)

    async def test_excludes_tests_manager_only_and_unverified_winners(self):
        tid=await self.new_winner(60);await self.enable()
        for column in ('is_test','reopened_manager_only'):
            await self.db.execute(f'UPDATE tickets SET {column}=1 WHERE id=?',(tid,))
            await self.service.reconcile_guild(self.guild)
            self.member.add_roles.assert_not_awaited()
            await self.db.execute(f'UPDATE tickets SET {column}=0 WHERE id=?',(tid,))
        await self.db.execute("UPDATE winner_ticket_jobs SET state='creating'")
        await self.service.reconcile_guild(self.guild);self.member.add_roles.assert_not_awaited()
        await self.db.execute("UPDATE winner_ticket_jobs SET state='created'")
        await self.db.execute("UPDATE giveaways SET guild_id='2'")
        await self.service.reconcile_guild(self.guild);self.member.add_roles.assert_not_awaited()

    async def test_unsafe_roles_fail_closed_and_role_gaining_access_is_removed(self):
        await self.new_winner(60)
        self.role.permissions.value=8
        self.assertIn('dedicated role',await self.enable())
        self.assertIsNone(await self.db.fetchone('SELECT * FROM active_winner_role_settings'))
        self.role.permissions.value=0;await self.enable();await self.service.reconcile_guild(self.guild)
        self.assertIn(self.role,self.member.roles)
        self.guild.channels=[SimpleNamespace(overwrites_for=lambda _:discord.PermissionOverwrite(view_channel=True))]
        await self.service.reconcile_guild(self.guild)
        self.assertNotIn(self.role,self.member.roles)
        await self.service.reconcile_guild(self.guild)
        self.assertIn('unsafe',(await self.row())['last_error'])

    async def test_denied_channel_overwrite_also_makes_role_unsafe(self):
        await self.new_winner(60)
        self.guild.channels=[SimpleNamespace(overwrites_for=lambda _:discord.PermissionOverwrite(view_channel=False))]
        self.assertIn('dedicated role',await self.enable())
        await self.service.reconcile_guild(self.guild)
        self.member.add_roles.assert_not_awaited()

    async def test_ambiguous_grant_never_removed_without_manager_decision(self):
        tid=await self.new_winner(60);await self.enable()
        async def fail_after_add(role,**kwargs):
            self.member.roles.append(role);raise RuntimeError('response lost')
        self.member.add_roles.side_effect=fail_after_add
        await self.service.reconcile_guild(self.guild)
        self.assertEqual((await self.row())['state'],'uncertain_add')
        await self.close(tid);await self.service.reconcile_guild(self.guild)
        self.member.remove_roles.assert_not_awaited()
        answer=await self.service.resolve(self.guild,self.member,self.role,'external',20)
        self.assertIn('will not remove',answer)
        await self.service.reconcile_guild(self.guild);self.member.remove_roles.assert_not_awaited()

    async def test_adopt_uncertain_requires_real_current_membership(self):
        tid=await self.new_winner(60);await self.enable()
        self.member.add_roles.side_effect=RuntimeError('unknown')
        await self.service.reconcile_guild(self.guild);await self.close(tid)
        self.assertIn('does not currently',await self.service.resolve(self.guild,self.member,self.role,'adopt',20))
        self.member.roles=[self.role]
        self.assertIn('may remove',await self.service.resolve(self.guild,self.member,self.role,'adopt',20))
        await self.service.reconcile_guild(self.guild);self.member.remove_roles.assert_awaited_once()

    async def test_ambiguous_removal_is_quarantined_until_manager_verifies_absence(self):
        tid=await self.new_winner(60);await self.enable();await self.service.reconcile_guild(self.guild);await self.close(tid)
        async def removed_but_lost(role,**kwargs):
            await self.member._remove(role,**kwargs);raise RuntimeError('response lost')
        self.member.remove_roles.side_effect=removed_but_lost
        await self.service.reconcile_guild(self.guild)
        self.assertEqual((await self.row())['state'],'uncertain_remove')
        await self.service.reconcile_guild(self.guild)
        self.member.remove_roles.assert_awaited_once()
        self.assertIn('reset uncertainty',await self.service.resolve(self.guild,self.member,self.role,'reset-absent',20))
        self.assertEqual((await self.row())['state'],'released')
        actions=[r['action'] for r in await self.db.fetchall('SELECT action FROM active_winner_role_audit ORDER BY id')]
        self.assertIn('resolve:reset-absent',actions)

    async def test_departed_member_is_released_and_rejoin_preexisting_role_is_external(self):
        await self.new_winner(60);await self.enable();await self.service.reconcile_guild(self.guild)
        self.guild.fetch_member.side_effect=discord.NotFound(SimpleNamespace(status=404,reason='Not Found',headers={}), 'member departed')
        await self.service.reconcile_guild(self.guild)
        self.assertEqual((await self.row())['state'],'released')
        self.guild.fetch_member.side_effect=None
        self.member.roles=[self.role]
        await self.service.reconcile_guild(self.guild)
        self.assertEqual((await self.row())['state'],'external')
        self.member.remove_roles.assert_not_awaited()

    async def test_manual_disappearance_while_desired_requires_review(self):
        await self.new_winner(60);await self.enable();await self.service.reconcile_guild(self.guild)
        self.member.roles=[];await self.service.reconcile_guild(self.guild)
        self.assertEqual((await self.row())['state'],'uncertain_manual')
        self.assertIn('reset uncertainty',await self.service.resolve(self.guild,self.member,self.role,'reset-absent',20))
        await self.service.reconcile_guild(self.guild)
        self.assertEqual(self.member.add_roles.await_count,2)

    async def test_disable_removes_only_confirmed_owned_assignments(self):
        await self.new_winner(60);await self.enable();await self.service.reconcile_guild(self.guild)
        await self.service.disable(self.guild,20);await self.service.reconcile_guild(self.guild)
        self.assertEqual((await self.row())['state'],'released');self.assertNotIn(self.role,self.member.roles)
        await self.service.reconcile_guild(self.guild)
        self.member.add_roles.assert_awaited_once()

    async def test_an_interrupted_in_process_role_operation_becomes_uncertain(self):
        await self.new_winner(60);await self.enable()
        await self.service.state(1,10,30,'adding')
        await self.service.reconcile_guild(self.guild)
        self.assertEqual((await self.row())['state'],'uncertain_add')
        self.member.add_roles.assert_not_awaited()

    async def test_role_replacement_cleans_only_old_bot_owned_assignments(self):
        await self.new_winner(60);await self.enable();await self.service.reconcile_guild(self.guild)
        await self.enable(self.other);await self.service.reconcile_guild(self.guild)
        self.assertNotIn(self.role,self.member.roles);self.assertIn(self.other,self.member.roles)
        self.assertEqual((await self.row(30))['state'],'released');self.assertEqual((await self.row(31))['state'],'owned')

    async def test_ticket_registration_waits_for_inflight_role_removal(self):
        tid=await self.new_winner(60);await self.enable();await self.service.reconcile_guild(self.guild);await self.close(tid)
        entered=asyncio.Event();release=asyncio.Event()
        async def delayed_remove(role,**kwargs):
            entered.set();await release.wait();await self.member._remove(role,**kwargs)
        self.member.remove_roles.side_effect=delayed_remove
        removing=asyncio.create_task(self.service.reconcile_guild(self.guild));await entered.wait()
        creating=asyncio.create_task(self.new_winner(61));await asyncio.sleep(0.05)
        self.assertFalse(creating.done())
        release.set();await asyncio.gather(removing,creating)
        await self.service.reconcile_guild(self.guild)
        self.assertIn(self.role,self.member.roles);self.assertEqual((await self.row())['state'],'owned')

    async def test_interrupted_changes_marked_uncertain_on_restart(self):
        await self.service.state(1,10,30,'adding')
        self.bot.wait_until_ready=AsyncMock(side_effect=asyncio.Event().wait)
        await self.service.cog_load()
        try:self.assertEqual((await self.row())['state'],'uncertain_add')
        finally:await self.service.cog_unload()

    async def test_reminder_audit_failure_reports_posted_without_prompting_duplicate(self):
        await self.enable();self.bot.get_cog=lambda _:self.service
        await self.db.execute("CREATE TRIGGER fail_reminder_audit BEFORE INSERT ON active_winner_role_audit WHEN NEW.action='reminder' BEGIN SELECT RAISE(ABORT,'injected'); END")
        perms=SimpleNamespace(view_channel=True,send_messages=True,mention_everyone=True)
        channel=SimpleNamespace(id=90,guild=self.guild,permissions_for=lambda _:perms,send=AsyncMock())
        interaction=SimpleNamespace(guild=self.guild,user=SimpleNamespace(id=20),response=SimpleNamespace(defer=AsyncMock(),send_message=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
        group=ActiveWinnerRoleGroup(self.bot)
        with patch('cogs.active_winner_role.is_manager',AsyncMock(return_value=True)):
            await group.get_command('remind').callback(group,interaction,channel,'hello')
        channel.send.assert_awaited_once()
        self.assertIn('was posted',interaction.followup.send.await_args.args[0])
        self.assertIn('Do not repost',interaction.followup.send.await_args.args[0])

    async def test_reminder_timeout_reports_unconfirmed_without_retry(self):
        await self.enable();self.bot.get_cog=lambda _:self.service
        perms=SimpleNamespace(view_channel=True,send_messages=True,mention_everyone=True)
        channel=SimpleNamespace(id=90,guild=self.guild,permissions_for=lambda _:perms,send=AsyncMock(side_effect=asyncio.TimeoutError()))
        interaction=SimpleNamespace(guild=self.guild,user=SimpleNamespace(id=20),response=SimpleNamespace(defer=AsyncMock(),send_message=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
        group=ActiveWinnerRoleGroup(self.bot)
        with patch('cogs.active_winner_role.is_manager',AsyncMock(return_value=True)):
            await group.get_command('remind').callback(group,interaction,channel,'hello')
        channel.send.assert_awaited_once()
        self.assertIn('unconfirmed',interaction.followup.send.await_args.args[0])
        self.assertIsNone(await self.db.fetchone("SELECT 1 FROM active_winner_role_audit WHERE action='reminder'"))

    async def test_reminder_only_pings_configured_role_and_starts_no_deadlines(self):
        await self.enable();self.bot.get_cog=lambda _:self.service
        perms=SimpleNamespace(view_channel=True,send_messages=True,mention_everyone=True)
        channel=SimpleNamespace(id=90,guild=self.guild,permissions_for=lambda _:perms,send=AsyncMock())
        interaction=SimpleNamespace(guild=self.guild,user=SimpleNamespace(id=20),response=SimpleNamespace(defer=AsyncMock(),send_message=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
        group=ActiveWinnerRoleGroup(self.bot)
        with patch('cogs.active_winner_role.is_manager',AsyncMock(return_value=True)):
            await group.get_command('remind').callback(group,interaction,channel,'@everyone hello <@55>')
        args=channel.send.await_args
        self.assertIn('does not start a deadline',args.args[0])
        allowed=args.kwargs['allowed_mentions']
        self.assertFalse(allowed.everyone);self.assertFalse(allowed.users);self.assertEqual(allowed.roles,[self.role])
        self.assertEqual(await self.db.fetchall('SELECT * FROM winner_ticket_deadlines'),[])
