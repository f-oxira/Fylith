import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from core.database import Database, now_epoch, now_iso
from core.config_store import load_config, save_config
from cogs.test_tickets import TestTickets as TicketTestService
from cogs.tickets import Tickets
import cogs.giveaways  # Load command annotations before Discord test doubles are patched.
import test_v2823_privacy_staff as f


class TestTicketIsolation(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        self.default=f.Role(1);self.staff=f.Role(10,1);self.high=f.Role(20,2);self.manager=f.Role(30,3)
        self.opener=f.Member(5,[self.staff]);self.me=f.Member(99,bot=True)
        self.category=f.Category(40,{self.default:discord.PermissionOverwrite(view_channel=False),self.staff:discord.PermissionOverwrite(view_channel=True,send_messages=True),self.high:discord.PermissionOverwrite(view_channel=True,send_messages=True),self.manager:discord.PermissionOverwrite(view_channel=True,send_messages=True)})
        self.category.visible={10,20,30,5}
        self.channels={40:self.category}
        self.guild=SimpleNamespace(id=1,owner_id=2,default_role=self.default,me=self.me,roles=[self.default,self.staff,self.high,self.manager],members=[self.opener,self.me],chunked=True,get_role=lambda n:{1:self.default,10:self.staff,20:self.high,30:self.manager}.get(n),get_member=lambda n:{5:self.opener,99:self.me}.get(n),get_channel=lambda n:self.channels.get(n))
        self.category.guild=self.guild;self.category.name='test-category';self.opener.guild=self.guild;self.me.guild=self.guild
        self.guild.channels=[self.category]
        async def create(**kw):
            ident=70+len([x for x in self.channels.values() if x is not self.category])
            channel=SimpleNamespace(id=ident,mention=f'<#{ident}>',send=AsyncMock(),overwrites=kw['overwrites'],name=kw['name'],topic=kw['topic'],category_id=40)
            self.channels[ident]=channel;self.guild.channels.append(channel);return channel
        self.guild.create_text_channel=AsyncMock(side_effect=create)
        self.cfg=await load_config(self.db,'1');self.cfg['roles']['staff_team_role_ids']=['10'];self.cfg['roles']['high_staff_role_ids']=['20'];self.cfg['roles']['manager_role_ids']=['30'];self.cfg['tickets']['max_tickets_per_user']=3;await save_config(self.db,'1',self.cfg)
        await self.db.execute("INSERT INTO test_ticket_settings(guild_id,panel_channel_id,category_id) VALUES('1','50','40')")
        self.bot=SimpleNamespace(db=self.db,log_event=AsyncMock(),user=self.me,get_guild=lambda _:self.guild)
        self.service=TicketTestService(self.bot)
        self.patches=[patch('discord.Member',f.Member),patch('discord.Role',f.Role),patch('discord.CategoryChannel',f.Category)]
        for p in self.patches:p.start()
    async def asyncTearDown(self):
        for p in reversed(self.patches):p.stop()
        await self.db.close();self.tmp.cleanup()
    def interaction(self):return SimpleNamespace(guild=self.guild,user=self.opener,response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
    async def test_three_real_test_workflows_and_privacy(self):
        for kind in ('general','staff_report','winner'):
            i=self.interaction();await self.service.create(i,kind,'test subject','test only')
            self.assertIn('TEST ticket created',i.followup.send.await_args.args[0])
        rows=await self.db.fetchall('SELECT * FROM tickets ORDER BY id')
        self.assertEqual([r['ticket_type'] for r in rows],['general','staff_report','winner'])
        self.assertTrue(all(r['is_test']==1 for r in rows))
        support,report,winner=[self.channels[int(r['channel_id'])] for r in rows]
        self.assertTrue(support.overwrites[self.staff].send_messages)
        self.assertNotIn(self.staff,report.overwrites)
        self.assertTrue(report.overwrites[self.manager].view_channel)
        self.assertTrue(report.overwrites[self.opener].view_channel)
        self.assertFalse(winner.overwrites[self.staff].send_messages)
        self.assertTrue(winner.overwrites[self.high].send_messages)
        self.assertIsNone(rows[2]['staff_id'])
        self.assertEqual((await self.db.fetchone('SELECT host_id FROM test_ticket_metadata WHERE ticket_id=?',(rows[2]['id'],)))['host_id'],'5')
        for ch in (support,report,winner):
            self.assertTrue(ch.name.startswith('test-'))
            self.assertIn('TEST',ch.send.await_args.kwargs['embed'].title)
        self.assertEqual(await self.db.fetchall('SELECT * FROM ticket_action_events'),[])
        self.bot.log_event.assert_not_awaited()
    async def test_test_names_mirror_live_format_with_test_label_and_uniqueness(self):
        self.cfg['tickets']['ticket_name_format']='help-{user_name}-{user_id}'
        await save_config(self.db,'1',self.cfg)
        await self.service.create(self.interaction(),'general','subject','details')
        await self.service.create(self.interaction(),'general','subject','details')
        await self.service.create(self.interaction(),'staff_report','subject','details')
        names=[self.channels[int(row['channel_id'])].name for row in await self.db.fetchall('SELECT * FROM tickets ORDER BY id')]
        self.assertEqual(names,['test-help-user5-5','test-help-user5-5-2','test-report-help-user5-5'])

    async def test_test_closes_never_count_towards_staff_totals_or_reminders(self):
        i=self.interaction();await self.service.create(i,'general','subject','details')
        row=await self.db.fetchone('SELECT * FROM tickets WHERE is_test=1')
        await self.db.execute("UPDATE tickets SET status='closed',closed_by='30' WHERE id=?",(row['id'],))
        self.assertEqual(await self.db.staff_activity('1','99'),[])
        self.assertEqual(await self.db.fetchall('SELECT * FROM ticket_action_events'),[])
        await self.db.reset_staff_weekly('1')
        self.assertEqual(await self.db.fetchall('SELECT * FROM staff_weekly_baseline'),[])
        await self.db.execute("UPDATE tickets SET status='open',last_activity_at=? WHERE id=?",(now_epoch()-90000,row['id']))
        ch=self.channels[int(row['channel_id'])];ch.send.reset_mock()
        await Tickets(self.bot).remind_inactive_tickets()
        ch.send.assert_not_awaited()
    async def test_test_panel_mirrors_live_panel_questions(self):
        from cogs.test_tickets import TestPanelButton
        self.cfg['tickets']['panel_message_general']='123'
        await save_config(self.db,'1',self.cfg)
        await self.db.execute("UPDATE test_ticket_settings SET panel_message_id='200' WHERE guild_id='1'")
        await self.db.execute("INSERT INTO ticket_panel_questions(guild_id,message_id,position,label,style,required,max_length) VALUES('1','123',1,'Describe your issue','paragraph',1,200)")
        inter=SimpleNamespace(guild=self.guild,user=self.opener,channel_id=50,message=SimpleNamespace(id=200),response=SimpleNamespace(send_message=AsyncMock(),send_modal=AsyncMock()))
        button=TestPanelButton(self.bot,'general','TEST')
        await button.callback(inter)
        modal=inter.response.send_modal.await_args.args[0]
        self.assertTrue(modal.test)
        self.assertEqual(modal.children[0].to_component_dict()['label'],'Describe your issue')
        self.assertEqual(modal.children[0].max_length,200)
        self.assertTrue(modal.children[0].required)
    async def test_blacklisted_staff_cannot_open_test_support_modal(self):
        from cogs.test_tickets import TestPanelButton
        await self.db.execute("UPDATE test_ticket_settings SET panel_message_id='200' WHERE guild_id='1'")
        await self.db.execute("INSERT INTO ticket_blacklist(guild_id,user_id,reason,staff_id,added_at) VALUES('1','5','test','30',?)",(now_iso(),))
        inter=SimpleNamespace(guild=self.guild,user=self.opener,channel_id=50,message=SimpleNamespace(id=200),response=SimpleNamespace(send_message=AsyncMock(),send_modal=AsyncMock()))
        await TestPanelButton(self.bot,'general','TEST').callback(inter)
        inter.response.send_modal.assert_not_awaited()
        self.assertIn('blacklisted',inter.response.send_message.await_args.args[0])
    async def test_staff_role_above_manager_does_not_gain_sensitive_access(self):
        from cogs.tickets import sensitive_manager, sensitive_manager_roles, can_manage_specific_ticket
        self.staff.position=10
        self.assertFalse(sensitive_manager(self.opener,self.cfg))
        self.assertNotIn(self.staff,sensitive_manager_roles(self.guild,self.cfg))
        self.assertFalse(can_manage_specific_ticket(self.opener,self.cfg,{'ticket_type':'staff_report'}))
        self.assertFalse(can_manage_specific_ticket(self.opener,self.cfg,{'ticket_type':'general','reopened_manager_only':1}))
        manager_member=f.Member(8,[self.manager]);manager_member.guild=self.guild
        self.assertTrue(sensitive_manager(manager_member,self.cfg))
    async def test_overlapping_live_category_is_rejected_before_creation(self):
        self.cfg['channels']['general_ticket_category_id']='40';await save_config(self.db,'1',self.cfg)
        i=self.interaction();await self.service.create(i,'general','subject','details')
        self.guild.create_text_channel.assert_not_awaited()
        self.assertIn('overlaps',i.followup.send.await_args.args[0])
    async def test_uncertain_create_blocks_retry(self):
        self.guild.create_text_channel.side_effect=RuntimeError('response lost')
        i=self.interaction();await self.service.create(i,'general','subject','details')
        self.assertIn('unconfirmed',i.followup.send.await_args.args[0])
        self.guild.create_text_channel.side_effect=None
        i=self.interaction();await self.service.create(i,'general','subject','details')
        self.guild.create_text_channel.assert_awaited_once()
        self.assertIn('unresolved',i.followup.send.await_args.args[0])
