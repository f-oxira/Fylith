import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
import discord
from discord import app_commands
from discord.ext import commands
from core.database import Database
from core.config_store import load_config,save_config
from cogs.moderation import Moderation,ModerationConfig,duration_seconds

class Role:
    def __init__(self,id,position,guild=None):self.id=id;self.position=position;self.guild=guild
    def __gt__(self,other):return self.position>other.position
    def is_default(self):return self.guild and self.id==self.guild.id
class Member:
    def __init__(self,id,guild,role,admin=False):
        self.id=id;self.guild=guild;self.roles=[role];self.top_role=role
        self.guild_permissions=SimpleNamespace(administrator=admin)
        self.timeout=AsyncMock();self.kick=AsyncMock();self.send=AsyncMock()
    def __str__(self):return f'user-{self.id}'
class TextChannel:
    def __init__(self,guild,id):
        self.guild=guild;self.id=id
        self.thread=SimpleNamespace(id=444)
        self.message=SimpleNamespace(id=333,create_thread=AsyncMock(return_value=self.thread))
        self.send=AsyncMock(return_value=self.message)
    def permissions_for(self,member):return SimpleNamespace(view_channel=True,send_messages=True,embed_links=True,create_public_threads=True,send_messages_in_threads=True)

class ModerationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        self.guild=SimpleNamespace(id=1,owner_id=99,name='Example',ban=AsyncMock())
        self.staff=Member(10,self.guild,Role(10,5,self.guild));self.high=Member(11,self.guild,Role(11,10,self.guild));self.manager=Member(12,self.guild,Role(12,15,self.guild))
        self.target=Member(20,self.guild,Role(20,2,self.guild));self.equal=Member(21,self.guild,Role(21,5,self.guild));self.admin=Member(22,self.guild,Role(22,3,self.guild),True)
        self.guild.me=SimpleNamespace(id=999,top_role=Role(99,20),guild_permissions=SimpleNamespace(moderate_members=True,kick_members=True,ban_members=True))
        members={x.id:x for x in [self.staff,self.high,self.manager,self.target,self.equal,self.admin]}
        self.guild.fetch_member=AsyncMock(side_effect=lambda id:members[id])
        self.log=TextChannel(self.guild,60);self.guild.get_channel=lambda id:self.log if id==60 else None
        cfg=await load_config(self.db,'1');cfg['roles']['staff_team_role_ids']=['10'];cfg['roles']['high_staff_role_ids']=['11'];cfg['roles']['manager_role_ids']=['12'];await save_config(self.db,'1',cfg)
        self.cog=Moderation(SimpleNamespace(db=self.db));self.patches=[patch('cogs.moderation.discord.Member',Member),patch('cogs.moderation.discord.TextChannel',TextChannel)]
        for p in self.patches:p.start()
        self.channel=SimpleNamespace(id=50,permissions_for=lambda _:SimpleNamespace(manage_messages=True,read_message_history=True),purge=AsyncMock(return_value=[1,2]))
        await self.db.execute("INSERT INTO moderation_settings(guild_id,log_channel_id) VALUES('1','60')")
    async def asyncTearDown(self):
        for p in reversed(self.patches):p.stop()
        await self.db.close();self.tmp.cleanup()
    def ctx(self,member):return SimpleNamespace(guild=self.guild,author=member,channel=self.channel,interaction=None,send=AsyncMock(),command=None)
    async def grant(self,action,role):await self.db.execute('INSERT INTO moderation_permissions(guild_id,action,role_id) VALUES(?,?,?)',('1',action,str(role)))
    async def test_duration_parser(self):
        self.assertEqual(duration_seconds('1h'),3600);self.assertEqual(duration_seconds('4w'),2419200)
        for x in ('0s','29d','abc','-1h','2 h'):self.assertIsNone(duration_seconds(x))
    async def test_no_implicit_staff_privileges_and_independent_roles(self):
        ctx=self.ctx(self.staff);await self.cog.perform(ctx,'mute',self.target,3600,'reason')
        self.target.timeout.assert_not_awaited();self.assertIn('authorised role',ctx.send.await_args.kwargs['content'])
        await self.grant('mute',10)
        await self.cog.perform(ctx,'mute',self.target,3600,'reason');self.target.timeout.assert_awaited_once()
        await self.cog.perform(ctx,'warn',self.target,reason='reason');self.target.send.assert_not_awaited()
        self.assertEqual((await self.db.fetchone('SELECT state FROM moderation_cases'))['state'],'complete')
    async def test_command_permissions_do_not_share(self):
        for action in ('mute','unmute','warn','kick','ban','purge'):await self.grant(action,10 if action=='mute' else 11 if action in ('warn','kick','ban') else 12)
        await self.cog.perform(self.ctx(self.staff),'ban',self.target,reason='reason');self.guild.ban.assert_not_awaited()
        await self.cog.perform(self.ctx(self.high),'ban',self.target,reason='reason');self.guild.ban.assert_awaited_once()
        await self.cog.perform(self.ctx(self.high),'purge',reason='cleanup',count=2);self.channel.purge.assert_not_awaited()
        await self.cog.perform(self.ctx(self.manager),'purge',reason='cleanup',count=2);self.channel.purge.assert_awaited_once()
        self.assertEqual(self.log.send.await_count,2);self.assertEqual(self.log.message.create_thread.await_count,2)
    async def test_admin_warn_allowed_but_timeout_explicitly_impossible(self):
        await self.grant('mute',10);await self.grant('warn',10)
        ctx=self.ctx(self.staff);await self.cog.perform(ctx,'mute',self.admin,60,'reason')
        self.admin.timeout.assert_not_awaited();self.assertIn('Discord does not permit',ctx.send.await_args.kwargs['content'])
        await self.cog.perform(ctx,'warn',self.admin,reason='reason');self.admin.send.assert_awaited_once()
        self.assertEqual((await self.db.fetchone('SELECT action FROM moderation_cases'))['action'],'warn')
    async def test_equal_or_higher_role_and_self_protected(self):
        await self.grant('mute',10)
        for target in (self.staff,self.equal):
            await self.cog.perform(self.ctx(self.staff),'mute',target,60,'reason');target.timeout.assert_not_awaited()
        self.assertEqual(await self.db.fetchall('SELECT * FROM moderation_cases'),[])
    async def test_lower_staff_is_allowed_but_bot_hierarchy_required(self):
        await self.grant('mute',11)
        await self.cog.perform(self.ctx(self.high),'mute',self.staff,60,'reason');self.staff.timeout.assert_awaited_once()
        self.guild.me.top_role=Role(99,2)
        await self.cog.perform(self.ctx(self.high),'mute',self.target,60,'reason');self.target.timeout.assert_not_awaited()
    async def test_ambiguous_discord_action_is_audited_and_logged_not_retried(self):
        await self.grant('mute',10);self.target.timeout.side_effect=asyncio.TimeoutError()
        ctx=self.ctx(self.staff);await self.cog.perform(ctx,'mute',self.target,60,'reason')
        self.target.timeout.assert_awaited_once();self.assertIn('UNCONFIRMED',ctx.send.await_args.kwargs['embed'].description)
        self.assertEqual((await self.db.fetchone('SELECT state FROM moderation_cases'))['state'],'uncertain')
        self.log.send.assert_awaited_once();self.log.message.create_thread.assert_awaited_once()
    async def test_warn_records_case_even_when_dm_fails(self):
        await self.grant('warn',10);self.target.send.side_effect=RuntimeError('blocked')
        ctx=self.ctx(self.staff);await self.cog.perform(ctx,'warn',self.target,reason='warning')
        row=await self.db.fetchone('SELECT * FROM moderation_cases')
        self.assertEqual((row['action'],row['state'],row['reason']),('warn','complete','warning'))
        self.assertIn('could not be confirmed',ctx.send.await_args.kwargs['embed'].fields[2].value)
    async def test_response_and_log_embed_and_proof_thread(self):
        await self.grant('mute',10);ctx=self.ctx(self.staff);await self.cog.perform(ctx,'mute',self.target,3600,'No spam')
        embed=ctx.send.await_args.kwargs['embed'];self.assertEqual(embed.title,'user-20 · 20')
        self.assertEqual(embed.description,'Muted · 1h');self.assertEqual(embed.fields[0].value,'No spam');self.assertEqual(embed.fields[1].value,'#1')
        log_embed=self.log.send.await_args.kwargs['embed']
        self.assertEqual(log_embed.title,embed.title);self.assertEqual(log_embed.description,embed.description)
        self.assertEqual(log_embed.fields[2].name,'Moderator');self.assertEqual(log_embed.fields[3].value,'<#50>')
        self.assertFalse(self.log.send.await_args.kwargs['allowed_mentions'].users)
        self.assertEqual(self.log.message.create_thread.await_args.kwargs['name'],'Proof · case 1')
        delivery=await self.db.fetchone('SELECT * FROM moderation_log_deliveries')
        self.assertEqual((delivery['log_state'],delivery['log_message_id'],delivery['thread_state'],delivery['thread_id']),('sent','333','created','444'))
    async def test_missing_log_configuration_blocks_action(self):
        await self.grant('mute',10);await self.db.execute('DELETE FROM moderation_settings')
        ctx=self.ctx(self.staff);await self.cog.perform(ctx,'mute',self.target,60,'reason')
        self.target.timeout.assert_not_awaited();self.assertIn('No moderation action was taken',ctx.send.await_args.kwargs['content'])
        self.assertEqual(await self.db.fetchall('SELECT * FROM moderation_cases'),[])
    async def test_uncertain_log_and_thread_are_recorded_without_retry(self):
        await self.grant('warn',10);self.log.send.side_effect=TimeoutError()
        ctx=self.ctx(self.staff);await self.cog.perform(ctx,'warn',self.target,reason='warning')
        self.assertEqual((await self.db.fetchone('SELECT log_state FROM moderation_log_deliveries'))['log_state'],'uncertain')
        self.assertEqual(self.log.send.await_count,1);self.log.message.create_thread.assert_not_awaited()
        self.log.send.side_effect=None;self.log.message.create_thread.side_effect=TimeoutError()
        await self.cog.perform(ctx,'warn',self.target,reason='warning')
        row=await self.db.fetchone('SELECT * FROM moderation_log_deliveries WHERE case_id=2')
        self.assertEqual((row['log_state'],row['thread_state']),('sent','uncertain'))
        self.assertEqual(self.log.message.create_thread.await_count,1)
        group=ModerationConfig(SimpleNamespace(db=self.db));i=SimpleNamespace(guild=self.guild,user=self.manager,response=SimpleNamespace(send_message=AsyncMock()))
        await group.get_command('pending').callback(group,i)
        self.assertIn('Case #1',i.response.send_message.await_args.args[0]);self.assertIn('Case #2',i.response.send_message.await_args.args[0])
    async def test_ban_help_is_ban_not_mute(self):
        ctx=self.ctx(self.staff);ctx.command=SimpleNamespace(name='ban')
        await self.cog.cog_command_error(ctx,commands.BadArgument('bad'))
        self.assertIn('.ban @user reason',ctx.send.await_args.kwargs['content']);self.assertNotIn('.mute',ctx.send.await_args.kwargs['content'])
        await self.grant('ban',10)
        await self.cog.ban.callback(self.cog,ctx,self.target,reason='test ban')
        self.guild.ban.assert_awaited_once();self.target.timeout.assert_not_awaited()
    async def test_modcase_role_revocation_and_manager_audit(self):
        await self.grant('warn',10);await self.cog.perform(self.ctx(self.staff),'warn',self.target,reason='private')
        def interaction(user):return SimpleNamespace(guild=self.guild,user=user,response=SimpleNamespace(send_message=AsyncMock()))
        own=interaction(self.staff);await self.cog.modcase.callback(self.cog,own,1)
        self.assertIn('private',own.response.send_message.await_args.args[0])
        high=interaction(self.high);await self.cog.modcase.callback(self.cog,high,1)
        self.assertIn('not authorised',high.response.send_message.await_args.args[0])
        manager=interaction(self.manager);await self.cog.modcase.callback(self.cog,manager,1)
        self.assertIn('thread: created',manager.response.send_message.await_args.args[0])
        await self.db.execute("DELETE FROM moderation_permissions WHERE action='warn'")
        await self.cog.modcase.callback(self.cog,own,1)
        self.assertIn('not authorised',own.response.send_message.await_args.args[0])
    async def test_restart_quarantines_interrupted_case_and_deliveries(self):
        await self.db.execute("INSERT INTO moderation_cases(guild_id,actor_id,action,reason,state,created_at) VALUES('1','10','ban','x','inflight',1)")
        await self.db.execute("INSERT INTO moderation_log_deliveries(case_id,guild_id,log_channel_id,log_state,thread_state) VALUES(1,'1','60','sending','creating')")
        await self.cog.cog_load()
        self.assertEqual((await self.db.fetchone('SELECT state FROM moderation_cases'))['state'],'uncertain')
        row=await self.db.fetchone('SELECT * FROM moderation_log_deliveries');self.assertEqual((row['log_state'],row['thread_state']),('uncertain','uncertain'))
    async def test_config_role_separate_and_manager_only(self):
        group=ModerationConfig(SimpleNamespace(db=self.db));role=Role(55,4,self.guild)
        def interaction(user):return SimpleNamespace(guild=self.guild,user=user,response=SimpleNamespace(send_message=AsyncMock()))
        choice=app_commands.Choice(name='Ban',value='ban');i=interaction(self.staff)
        await group.get_command('role').callback(group,i,choice,role,True)
        self.assertEqual(await self.db.fetchall('SELECT * FROM moderation_permissions'),[])
        i=interaction(self.manager);await group.get_command('role').callback(group,i,choice,role,True)
        self.assertEqual((await self.db.fetchone('SELECT * FROM moderation_permissions'))['action'],'ban')
        await group.get_command('role').callback(group,i,choice,role,False)
        self.assertEqual(await self.db.fetchall('SELECT * FROM moderation_permissions'),[])
        self.assertEqual(len(await self.db.fetchall('SELECT * FROM moderation_config_audit')),2)
    async def test_configuration_history_is_private_guild_scoped_and_manager_only(self):
        await self.db.execute(
            "INSERT INTO moderation_config_audit(guild_id,actor_id,action,target,created_at) VALUES(?,?,?,?,?)",
            ('1','12','role_add','ban:55',1767225600),
        )
        await self.db.execute(
            "INSERT INTO moderation_config_audit(guild_id,actor_id,action,target,created_at) VALUES(?,?,?,?,?)",
            ('2','77','log_channel','88',1767225601),
        )
        group=ModerationConfig(SimpleNamespace(db=self.db))
        interaction=SimpleNamespace(guild=self.guild,user=self.manager,response=SimpleNamespace(send_message=AsyncMock()))
        await group.get_command('history').callback(group,interaction)
        kwargs=interaction.response.send_message.await_args.kwargs
        self.assertTrue(kwargs['ephemeral'])
        self.assertIn('role add',kwargs['embed'].description)
        self.assertIn('ban:55',kwargs['embed'].description)
        self.assertNotIn('88',kwargs['embed'].description)
        self.assertFalse(kwargs['allowed_mentions'].users)
        self.assertFalse(kwargs['allowed_mentions'].roles)

        denied=SimpleNamespace(guild=self.guild,user=self.staff,response=SimpleNamespace(send_message=AsyncMock()))
        await group.get_command('history').callback(group,denied)
        self.assertIn('configured Manager role',denied.response.send_message.await_args.args[0])

        for index in range(30):
            await self.db.execute(
                "INSERT INTO moderation_config_audit(guild_id,actor_id,action,target,created_at) VALUES(?,?,?,?,?)",
                ('1','12','a'*60,f'role:{index}:'+'x'*140,1767225600+index),
            )
        long_history=SimpleNamespace(guild=self.guild,user=self.manager,response=SimpleNamespace(send_message=AsyncMock()))
        await group.get_command('history').callback(group,long_history)
        description=long_history.response.send_message.await_args.kwargs['embed'].description
        self.assertLessEqual(len(description),4096)
        self.assertIn('older entries omitted',description)

    async def test_config_log_channel_and_status(self):
        group=ModerationConfig(SimpleNamespace(db=self.db));i=SimpleNamespace(guild=self.guild,user=self.manager,response=SimpleNamespace(send_message=AsyncMock()))
        await group.get_command('log-channel').callback(group,i,self.log)
        self.assertIn('inherit',i.response.send_message.await_args.args[0])
        await group.get_command('status').callback(group,i)
        self.assertIn('No roles configured',i.response.send_message.await_args.args[0])
