import asyncio,datetime,sqlite3,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
import discord
from core.database import Database,now_iso
from cogs.loa import LOAGroup,LOAResetConfirm
from cogs.loa_effects import LOAEffects
from tests.test_loa_effects import FakeMember

class ResetTests(unittest.IsolatedAsyncioTestCase):
 async def asyncSetUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name)/'db.sqlite3';self.db=Database(str(self.path));await self.db.init()
  self.normal=SimpleNamespace(id=50);self.pending=SimpleNamespace(id=51);self.member=FakeMember();self.guild=SimpleNamespace(id=1,get_member=lambda uid:self.member,fetch_member=AsyncMock(return_value=self.member),get_role=lambda n:{50:self.normal,51:self.pending}.get(n))
  self.bot=SimpleNamespace(db=self.db,get_guild=lambda n:self.guild if n==1 else None,runtime=SimpleNamespace(emergency=False));self.group=LOAGroup(self.bot);self.fx=LOAEffects(self.bot);self.bot.tree=SimpleNamespace(get_command=lambda n:self.group);self.bot.get_cog=lambda n:self.fx if n=='LOAEffects' else None
  await self.db.execute("INSERT INTO loa_role_config VALUES('1','50','hash')");await self.db.execute("INSERT INTO loa_pending_role_config VALUES('1','51')")
  self.today=datetime.datetime.now(datetime.timezone.utc).date()
 async def asyncTearDown(self):await self.db.close();self.tmp.cleanup()
 def inter(self,uid=99,gid=1):
  return SimpleNamespace(guild=self.guild if gid==1 else SimpleNamespace(id=gid),user=SimpleNamespace(id=uid),response=SimpleNamespace(send_message=AsyncMock(),edit_message=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
 async def app(self,gid='1',uid='10',status='approved'):
  return await self.db.execute('INSERT INTO loa_applications(guild_id,user_id,start_date,end_date,reason,status,created_at,reviewed_at) VALUES(?,?,?,?,?,?,?,?)',(gid,uid,self.today.isoformat(),(self.today+datetime.timedelta(days=2)).isoformat(),'private',status,now_iso(),now_iso() if status!='pending' else None))
 async def open(self,user=None):
  i=self.inter()
  with patch('cogs.loa.manager',AsyncMock(return_value=True)):
   if user is None:await self.group.get_command('reset').get_command('all').callback(self.group.get_command('reset'),i)
   else:await self.group.get_command('user').get_command('reset').callback(self.group.get_command('user'),i,SimpleNamespace(id=user))
  return i,i.response.send_message.await_args.kwargs['view']
 async def confirm(self,view,i=None):
  i=i or self.inter()
  with patch('cogs.loa.manager',AsyncMock(return_value=True)),patch('cogs.loa_effects.loa_role_policy',return_value=False):await view.confirm.callback(i)
  return i
 async def test_commands_are_registered_and_private_confirmation(self):
  i,v=await self.open(10);self.assertTrue(i.response.send_message.await_args.kwargs['ephemeral']);self.assertIn('10',i.response.send_message.await_args.args[0]);self.assertEqual(v.user_id,10)
  self.assertEqual(self.group.get_command('user').get_command('reset')._params['member'].display_name,'user')
 async def test_no_permission_no_confirmation_and_lost_permission_cannot_confirm(self):
  i=self.inter()
  with patch('cogs.loa.manager',AsyncMock(return_value=False)):await self.group.get_command('reset').get_command('all').callback(self.group.get_command('reset'),i)
  self.assertNotIn('view',i.response.send_message.await_args.kwargs)
  await self.app();_,v=await self.open();i=self.inter()
  with patch('cogs.loa.manager',AsyncMock(return_value=False)):await v.confirm.callback(i)
  self.assertIsNotNone(await self.db.fetchone("SELECT * FROM loa_applications WHERE user_id='10'"));i.response.edit_message.assert_not_awaited()
 async def test_other_user_and_wrong_server_cannot_confirm_and_cancel(self):
  await self.app();_,v=await self.open();i=self.inter(100);await v.confirm.callback(i);self.assertIn('Only the manager',i.response.send_message.await_args.args[0]);j=self.inter(gid=2);await v.confirm.callback(j);self.assertIn('Only the manager',j.response.send_message.await_args.args[0])
  i=self.inter()
  with patch('cogs.loa.manager',AsyncMock(return_value=True)):await v.cancel.callback(i)
  self.assertIn('cancelled',i.response.edit_message.await_args.kwargs['content']);self.assertIsNotNone(await self.db.fetchone('SELECT * FROM loa_applications'))
 async def test_one_person_reset_deletes_history_and_queues_only_in_guild(self):
  target=await self.app();history=await self.app(status='ended');other=await self.app(uid='11',status='pending');otherguild=await self.app(gid='2')
  await self.db.execute("INSERT INTO loa_reminders VALUES(?,?,?,?,?)",(target,'2027-01-01',1,'member','sent'))
  await self.db.execute("INSERT INTO loa_decision_outbox(application_id,guild_id,user_id,start_date,end_date,status) VALUES(?,?,?,?,?,?)",(target,'1','10','a','b','approved'))
  await self.db.execute("INSERT INTO loa_decision_outbox(application_id,guild_id,user_id,start_date,end_date,status) VALUES(?,?,?,?,?,?)",(otherguild,'2','10','a','b','approved'))
  await self.db.execute("INSERT INTO configs(guild_id,data,updated_at) VALUES('1','{}','x')")
  self.member.roles=[self.normal];self.member.nick='Alex [LOA]'
  _,v=await self.open(10);i=await self.confirm(v)
  self.assertEqual([r['id'] for r in await self.db.fetchall('SELECT id FROM loa_applications ORDER BY id')],[other,otherguild]);self.assertIsNone(await self.db.fetchone('SELECT * FROM loa_reminders'));self.assertEqual((await self.db.fetchone('SELECT guild_id FROM loa_decision_outbox'))['guild_id'],'2')
  self.assertEqual(self.member.nick,'Alex');self.assertNotIn(self.normal,self.member.roles);self.assertIsNotNone(await self.db.fetchone('SELECT * FROM loa_role_config'));self.assertIsNotNone(await self.db.fetchone('SELECT * FROM configs'))
  backup=list((self.path.parent/'backups').glob('bot-before-loa-reset-*.sqlite3'));self.assertEqual(len(backup),1)
  c=sqlite3.connect(backup[0]);self.assertEqual(c.execute('select count(*) from loa_applications').fetchone()[0],4);self.assertEqual(c.execute('pragma integrity_check').fetchone()[0],'ok');c.close()
  self.assertIn('deleted 2 LOA',i.followup.send.await_args.args[0]);self.assertIn('other servers were not reset',i.followup.send.await_args.args[0])
 async def test_all_removes_only_one_guild_and_does_not_touch_other_data(self):
  await self.app();await self.app(uid='11',status='pending');other=await self.app(gid='2');await self.db.execute("INSERT INTO configs(guild_id,data,updated_at) VALUES('1','{}','x')")
  _,v=await self.open();i=await self.confirm(v)
  self.assertEqual([x['id'] for x in await self.db.fetchall('SELECT id FROM loa_applications')],[other]);self.assertIsNotNone(await self.db.fetchone('SELECT * FROM configs'));self.assertIn('deleted 2 LOA',i.followup.send.await_args.args[0])
 async def test_existing_pending_extension_cleanup_and_retry(self):
  await self.app(status='extension_requested');self.member.roles=[self.normal,self.pending];self.member.nick='Alex [PENDING]'
  # Existing markers that automation identified as external are still cleaned.
  await self.db.execute("INSERT INTO loa_effects(guild_id,user_id,role_id,role_state,nick_state) VALUES('1','10','50','external','external')")
  await self.db.execute("INSERT INTO loa_pending_effects(guild_id,user_id,role_id,role_state) VALUES('1','10','51','owned')")
  res=SimpleNamespace(status=403,reason='Forbidden',headers={});self.member.remove_roles.side_effect=discord.Forbidden(res,'blocked')
  _,v=await self.open(10);i=await self.confirm(v);self.assertIn('tracked item',i.followup.send.await_args.args[0]);self.assertIsNotNone(await self.db.fetchone('SELECT * FROM loa_effects'));self.assertIsNotNone(await self.db.fetchone('SELECT * FROM loa_pending_effects'))
  self.member.remove_roles.side_effect=self.member._remove
  with patch('cogs.loa_effects.loa_role_policy',return_value=False):await self.fx.reconcile()
  self.assertEqual(self.member.roles,[]);self.assertEqual(self.member.nick,'Alex');self.assertIsNone(await self.db.fetchone('SELECT * FROM loa_effects'));self.assertIsNone(await self.db.fetchone('SELECT * FROM loa_pending_effects'))
 async def test_backup_failure_does_not_delete_and_reports_failure(self):
  await self.app();_,v=await self.open(10)
  with patch.object(self.db,'_backup_before_loa_reset',side_effect=OSError('disk full')):i=await self.confirm(v)
  self.assertIsNotNone(await self.db.fetchone('SELECT * FROM loa_applications'));self.assertIn('No deletion was committed',i.followup.send.await_args.args[0])
 async def test_transaction_failure_rolls_back_all_changes(self):
  rid=await self.app();await self.db.execute("INSERT INTO loa_reminders VALUES(?,?,?,?,?)",(rid,'a',1,'member','sent'))
  await self.db.execute("CREATE TRIGGER fail_loa_reset BEFORE DELETE ON loa_applications BEGIN SELECT RAISE(ABORT,'blocked'); END")
  with self.assertRaises(sqlite3.IntegrityError):await self.db.reset_loa_data('1','10')
  self.assertIsNotNone(await self.db.fetchone('SELECT * FROM loa_applications'));self.assertIsNotNone(await self.db.fetchone('SELECT * FROM loa_reminders'));self.assertIsNone(await self.db.fetchone('SELECT * FROM loa_effects'))
 async def test_cannot_confirm_twice(self):
  await self.app();_,v=await self.open(10);await self.confirm(v);i=await self.confirm(v)
  self.assertIn('already been used',i.response.send_message.await_args.args[0]);self.assertEqual(len(list((self.path.parent/'backups').glob('bot-before-loa-reset-*.sqlite3'))),1)
 async def test_guild_reset_never_runs_automation_for_another_server(self):
  await self.app();other=await self.app(gid='2')
  await self.db.execute("UPDATE loa_applications SET end_date='2000-01-01',start_date='1999-12-31' WHERE id=?",(other,))
  _,view=await self.open();await self.confirm(view)
  row=await self.db.fetchone('SELECT status FROM loa_applications WHERE id=?',(other,));self.assertEqual(row['status'],'approved')
 async def test_scheduled_record_can_be_reset_and_new_application_submitted(self):
  future=await self.app();await self.db.execute("UPDATE loa_applications SET start_date='2999-11-11',end_date='2999-11-15' WHERE id=?",(future,))
  _,view=await self.open(10);await self.confirm(view)
  self.assertIsNone(await self.db.fetchone('SELECT * FROM loa_applications WHERE id=?',(future,)))
  rid=await self.db.insert_loa_if_available('1','10','2999-11-11','2999-11-15','new');self.assertIsNotNone(rid)
 async def test_reset_reconciles_tracked_public_list(self):
  await self.app();message=SimpleNamespace(id=555,channel=SimpleNamespace(id=7),edit=AsyncMock());channel=SimpleNamespace(fetch_message=AsyncMock(return_value=message));self.guild.get_channel=lambda _:channel
  i=self.inter();i.original_response=AsyncMock(return_value=message)
  with patch('cogs.loa.manager',AsyncMock(return_value=True)):await self.group.get_command('list').callback(self.group,i)
  _,view=await self.open(10);await self.confirm(view)
  message.edit.assert_awaited_once();self.assertIn('no active',message.edit.await_args.kwargs['embed'].description.lower())
 async def test_unavailable_automation_keeps_cleanup_tracking_for_restart(self):
  await self.app();self.bot.get_cog=lambda _:None;_,view=await self.open(10);i=await self.confirm(view)
  self.assertIn('not verified',i.followup.send.await_args.args[0]);self.assertIsNotNone(await self.db.fetchone("SELECT * FROM loa_effects WHERE guild_id='1' AND user_id='10'"))
  self.member.roles=[self.normal];self.member.nick='Alex [LOA]';self.bot.get_cog=lambda _:self.fx
  with patch('cogs.loa_effects.loa_role_policy',return_value=False):await self.fx.reconcile()
  self.assertEqual(self.member.roles,[]);self.assertEqual(self.member.nick,'Alex')
 async def test_reset_backup_includes_committed_wal_before_delete(self):
  writer=sqlite3.connect(self.path);writer.execute('PRAGMA journal_mode=WAL');writer.execute('PRAGMA wal_autocheckpoint=0')
  writer.execute("INSERT INTO loa_applications(guild_id,user_id,start_date,end_date,reason,status,created_at) VALUES('1','900','2026-01-01','2026-01-02','wal test','pending','now')");writer.commit()
  try:
   result=await self.db.reset_loa_data('1','900');self.assertEqual(result['applications'],1)
   backup=list((self.path.parent/'backups').glob('bot-before-loa-reset-*.sqlite3'))[0];c=sqlite3.connect(backup)
   self.assertEqual(c.execute("select reason from loa_applications where user_id='900'").fetchone()[0],'wal test');c.close()
  finally:writer.close()
