import asyncio, datetime, os, sqlite3, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
from core.database import Database,now_iso
from core.checks import can_manage_exact_config
from cogs.loa import LOAGroup,ActiveLOAListView

class RepairAudit(unittest.IsolatedAsyncioTestCase):
 async def asyncSetUp(self):
  self.tmp=tempfile.TemporaryDirectory(); self.path=str(Path(self.tmp.name)/'bot.sqlite3');self.db=Database(self.path);await self.db.init();self.group=LOAGroup(SimpleNamespace(db=self.db));self.today=datetime.datetime.now(datetime.timezone.utc).date()
 async def asyncTearDown(self):await self.db.close();self.tmp.cleanup()
 async def add(self,uid,status='approved',start=0,end=1,guild='1',review=True,reason='PRIVATE SECRET'):
  return await self.db.execute('INSERT INTO loa_applications(guild_id,user_id,start_date,end_date,reason,status,created_at,reviewed_at) VALUES(?,?,?,?,?,?,?,?)',(guild,str(uid),(self.today+datetime.timedelta(days=start)).isoformat(),(self.today+datetime.timedelta(days=end)).isoformat(),reason,status,now_iso(),now_iso() if review else None))
 def inter(self):return SimpleNamespace(guild=SimpleNamespace(id=1),user=SimpleNamespace(id=42),response=SimpleNamespace(send_message=AsyncMock(),edit_message=AsyncMock(),defer=AsyncMock()),original_response=AsyncMock(return_value=SimpleNamespace(id=555,channel=SimpleNamespace(id=7))),followup=SimpleNamespace(send=AsyncMock()))
 async def test_public_active_list_excludes_nonactive_and_private(self):
  await self.add(1);await self.add(2,start=1);await self.add(3,status='pending');await self.add(4,status='denied');await self.add(5,end=-1,start=-2);await self.add(6,guild='2');await self.add(7,review=False);await self.add(8,status='extension_requested',start=-2,end=-1)
  i=self.inter()
  with patch('cogs.loa.manager',AsyncMock(return_value=True)):await self.group.get_command('list').callback(self.group,i)
  kw=i.response.send_message.await_args.kwargs;self.assertFalse(kw['ephemeral']);e=kw['embed'];self.assertEqual(e.title,'Active Leaves of Absence');text=e.description;self.assertIn('<@1>',text)
  for num in range(2,9):self.assertNotIn(f'<@{num}>',text)
  self.assertNotIn('SECRET',str(e.to_dict()));self.assertIn((self.today+datetime.timedelta(days=2)).isoformat(),text)
 async def test_list_empty_and_pagination_refresh(self):
  e,p,t=await self.group.active_list_embed(1);self.assertIn('no active',e.description.lower());self.assertEqual(t,1)
  for n in range(20):await self.add(n+10)
  e,p,t=await self.group.active_list_embed(1,1);self.assertEqual(t,2);self.assertIn('<@20>',e.description)
  view=ActiveLOAListView(self.group,1,1);await self.db.execute("UPDATE loa_applications SET status='ended' WHERE guild_id='1' AND user_id='20'")
  i=self.inter()
  with patch('cogs.loa.manager',AsyncMock(return_value=True)):await view.show(i,0)
  self.assertNotIn('<@20>',i.response.edit_message.await_args.kwargs['embed'].description)
 async def test_list_rejects_unauthorized_and_navigation_wrong_guild(self):
  i=self.inter()
  with patch('cogs.loa.manager',AsyncMock(return_value=False)):await self.group.get_command('list').callback(self.group,i)
  self.assertTrue(i.response.send_message.await_args.kwargs['ephemeral'])
  view=ActiveLOAListView(self.group,2);await view.show(i,1);i.response.edit_message.assert_not_awaited()
 async def test_records_and_end_user_option_registered(self):
  self.assertTrue(self.group.get_command('list'));self.assertTrue(self.group.get_command('records'))
  self.assertEqual(self.group.get_command('end')._params['member'].display_name,'user')
 async def test_end_overdue_extension_and_other_guild_isolation(self):
  rid=await self.add(10,'extension_requested',-5,-1);other=await self.add(10,'approved',-1,1,guild='2');self.group.bot.get_cog=lambda _:None;self.group.notify=AsyncMock(return_value=True);i=self.inter()
  with patch('cogs.loa.manager',AsyncMock(return_value=True)):await self.group.get_command('end').callback(self.group,i,SimpleNamespace(id=10),'note')
  row=await self.db.fetchone('SELECT * FROM loa_applications WHERE id=?',(rid,));self.assertEqual(row['status'],'ended');self.assertEqual(row['end_comment'],'note');self.assertIn('not verified',i.followup.send.await_args.args[0]);self.assertEqual((await self.db.fetchone('SELECT status FROM loa_applications WHERE id=?',(other,)))['status'],'approved')
 async def test_exact_config_role_admin_owner_and_operator(self):
  role=SimpleNamespace(id=3);above=SimpleNamespace(id=4);guild=SimpleNamespace(id=1,owner_id=99);cfg={'roles':{'manager_role_ids':['3']}};bot=SimpleNamespace(db=None)
  for uid,roles,admin,expected in [(11,[role],False,True),(11,[above],False,False),(11,[],True,True),(99,[],False,True),(42,[],False,False),(42,[role],False,True)]:
   user=SimpleNamespace(id=uid,roles=roles,guild_permissions=SimpleNamespace(administrator=admin));i=SimpleNamespace(guild=guild,user=user)
   with patch('core.checks.discord.Member',SimpleNamespace),patch('core.config_store.load_config',AsyncMock(return_value=cfg)),patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42'}):self.assertEqual(await can_manage_exact_config(bot,i),expected)
 async def test_two_database_connections_one_open(self):
  d2=Database(self.path);await d2.init()
  try:
   result=await asyncio.gather(*(d.insert_loa_if_available(1,999,'2026-01-01','2026-01-02','x') for d in [self.db,d2]*5));self.assertEqual(sum(r is not None for r in result),1)
  finally:await d2.close()
 async def test_backup_and_legacy_duplicates_on_restart(self):
  await self.db.execute('DROP INDEX idx_loa_one_open');await self.db.execute("DELETE FROM schema_migrations WHERE name='loa_repair_v1'")
  first=await self.add(55);last=await self.add(55,status='pending');await self.db.close();d=Database(self.path);await d.init();self.db=d
  self.assertEqual((await d.fetchone('SELECT status FROM loa_applications WHERE id=?',(first,)))['status'],'ended');self.assertEqual((await d.fetchone('SELECT status FROM loa_applications WHERE id=?',(last,)))['status'],'pending')
  backups=list((Path(self.tmp.name)/'backups').glob('*.sqlite3'));self.assertEqual(len(backups),1)
  b=sqlite3.connect(backups[0]);self.assertEqual(b.execute("select count(*) from loa_applications where user_id='55' and status in ('approved','pending')").fetchone()[0],2);self.assertEqual(b.execute('pragma integrity_check').fetchone()[0],'ok');b.close()
  await d.close();await d.init();self.assertEqual(len(list((Path(self.tmp.name)/'backups').glob('*.sqlite3'))),1)
 async def test_backup_failure_aborts_before_any_schema_changes(self):
  await self.db.execute("DELETE FROM schema_migrations WHERE name='loa_repair_v1'");await self.db.close()
  with sqlite3.connect(self.path) as conn:before=conn.execute('select count(*) from loa_applications').fetchone()
  conn.close()
  d=Database(self.path)
  with patch.object(d,'_backup_before_loa_migration',side_effect=OSError('no space')):
   with self.assertRaises(OSError):await d.init()
  with sqlite3.connect(self.path) as conn:self.assertEqual(conn.execute('select count(*) from loa_applications').fetchone(),before)
  conn.close()
 async def test_expired_regular_loa_is_ended_before_new_application(self):
  old=await self.add(20,'approved',-5,-1)
  new=await self.db.insert_loa_if_available(1,20,self.today.isoformat(),self.today.isoformat(),'new')
  self.assertIsNotNone(new);row=await self.db.fetchone('SELECT status,end_cause FROM loa_applications WHERE id=?',(old,));self.assertEqual((row['status'],row['end_cause']),('ended','duration'))
  await self.add(21,'extension_requested',-5,-1);self.assertIsNone(await self.db.insert_loa_if_available(1,21,self.today.isoformat(),self.today.isoformat(),'new'))
 async def test_end_retains_reviewer_and_warns_if_reconcile_crashes(self):
  rid=await self.add(30);await self.db.execute("UPDATE loa_applications SET reviewer_id='77',review_comment='old comment' WHERE id=?",(rid,))
  fx=SimpleNamespace(_lock=asyncio.Lock(),reconcile=AsyncMock(side_effect=RuntimeError('mock failure')));self.group.bot.get_cog=lambda _:fx;self.group.notify=AsyncMock(return_value=True);i=self.inter()
  with patch('cogs.loa.manager',AsyncMock(return_value=True)):await self.group.get_command('end').callback(self.group,i,SimpleNamespace(id=30),'new note')
  row=await self.db.fetchone('SELECT * FROM loa_applications WHERE id=?',(rid,));self.assertEqual((row['reviewer_id'],row['review_comment'],row['ended_by'],row['end_comment']),('77','old comment','42','new note'));self.assertIn('not verified',i.followup.send.await_args.args[0])
 async def test_online_backup_includes_uncheckpointed_wal(self):
  await self.db.execute('DROP INDEX idx_loa_one_open');await self.db.execute("DELETE FROM schema_migrations WHERE name='loa_repair_v1'");await self.db.close()
  writer=sqlite3.connect(self.path);writer.execute('pragma journal_mode=WAL');writer.execute('pragma wal_autocheckpoint=0');writer.execute("INSERT INTO loa_applications(guild_id,user_id,start_date,end_date,reason,status,created_at) VALUES('1','101','2026-01-01','2026-01-02','wal fixture','pending','x')");writer.commit()
  d=Database(self.path)
  try:
   await d.init();self.db=d;backups=list((Path(self.tmp.name)/'backups').glob('*.sqlite3'));self.assertEqual(len(backups),1)
   b=sqlite3.connect(backups[0]);self.assertEqual(b.execute("SELECT reason FROM loa_applications WHERE user_id='101'").fetchone()[0],'wal fixture');b.close()
  finally:writer.close()
 async def test_posted_list_is_refreshed_after_end_and_restored(self):
  rid=await self.add(90);i=self.inter();message=SimpleNamespace(id=555,channel=SimpleNamespace(id=7),edit=AsyncMock());i.original_response=AsyncMock(return_value=message)
  channel=SimpleNamespace(fetch_message=AsyncMock(return_value=message));guild=SimpleNamespace(id=1,get_channel=lambda _:channel)
  self.group.bot.get_guild=lambda _:guild;self.group.bot.get_cog=lambda _:None;self.group.notify=AsyncMock(return_value=True)
  with patch('cogs.loa.manager',AsyncMock(return_value=True)):
   await self.group.get_command('list').callback(self.group,i)
   j=self.inter();await self.group.get_command('end').callback(self.group,j,SimpleNamespace(id=90),'')
  message.edit.assert_awaited_once();self.assertNotIn('<@90>',message.edit.await_args.kwargs['embed'].description)
  self.assertEqual((await self.db.fetchone('SELECT status FROM loa_applications WHERE id=?',(rid,)))['status'],'ended')
  # A subsequent forced recovery re-edits the tracked message after restart.
  await self.group.refresh_public_lists(force=True);self.assertEqual(message.edit.await_count,2)
 async def test_list_refresh_failure_is_reported_and_tracking_retained(self):
  await self.add(91);i=self.inter();message=SimpleNamespace(id=555,channel=SimpleNamespace(id=7));i.original_response=AsyncMock(return_value=message)
  response=SimpleNamespace(status=403,reason='Forbidden',headers={});channel=SimpleNamespace(fetch_message=AsyncMock(side_effect=__import__('discord').Forbidden(response,'blocked')))
  guild=SimpleNamespace(id=1,get_channel=lambda _:channel);self.group.bot.get_guild=lambda _:guild;self.group.bot.get_cog=lambda _:None;self.group.notify=AsyncMock(return_value=True)
  with patch('cogs.loa.manager',AsyncMock(return_value=True)):
   await self.group.get_command('list').callback(self.group,i);j=self.inter();await self.group.get_command('end').callback(self.group,j,SimpleNamespace(id=91),'')
  self.assertIn('could not be refreshed',j.followup.send.await_args.args[0]);self.assertIsNotNone(await self.db.fetchone('SELECT * FROM loa_public_lists WHERE message_id=?',('555',)))
 async def test_persistent_pagination_view_recreated_after_restart(self):
  for n in range(11):await self.add(200+n)
  await self.db.execute("INSERT INTO loa_public_lists(guild_id,channel_id,message_id,page) VALUES('1','7','555',1)")
  add=__import__('unittest.mock',fromlist=['Mock']).Mock();self.group.bot.add_view=add
  await self.group.restore_public_list_views();view=add.call_args.args[0]
  self.assertTrue(view.is_persistent());self.assertEqual(view.page,1);self.assertEqual(add.call_args.kwargs['message_id'],555)
 async def test_date_overflow_is_safe(self):
  await self.db.execute("INSERT INTO loa_applications(guild_id,user_id,start_date,end_date,reason,status,created_at,reviewed_at) VALUES('1','303','0001-01-01','9999-12-31','private','approved','x','y')")
  embed,_,_=await self.group.active_list_embed(1);self.assertIn('After 9999-12-31',embed.description)
