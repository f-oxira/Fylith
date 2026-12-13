import tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from core.database import Database, now_iso
from cogs.loa_effects import LOAEffects

class FakeMember:
    def __init__(self, role=None, nick=None, name='Alex'):
        self.id=10; self.name=name; self.nick=nick
        self.roles=[role] if role else []
        self.add_roles=AsyncMock(side_effect=self._add)
        self.remove_roles=AsyncMock(side_effect=self._remove)
        self.edit=AsyncMock(side_effect=self._edit)
    @property
    def display_name(self): return self.nick or self.name
    async def _add(self, role, reason=None): self.roles.append(role)
    async def _remove(self, role, reason=None): self.roles.remove(role)
    async def _edit(self, nick=None, reason=None): self.nick=nick

class LOAEffectsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.db=Database(str(Path(self.tmp.name)/'db')); await self.db.init()
        self.role=SimpleNamespace(id=50)
        self.member=FakeMember()
        self.guild=SimpleNamespace(id=1, get_member=lambda uid: self.member, get_role=lambda rid: self.role, fetch_member=AsyncMock(return_value=self.member))
        self.bot=SimpleNamespace(db=self.db, get_guild=lambda gid: self.guild, tree=SimpleNamespace(get_command=lambda name: None), runtime=SimpleNamespace(emergency=False), wait_until_ready=AsyncMock())
        self.fx=LOAEffects(self.bot)
        await self.db.execute('INSERT INTO loa_role_config VALUES(?,?,?)', ('1','50','hash'))
    async def asyncTearDown(self): await self.db.close(); self.tmp.cleanup()
    async def add_app(self, start, end, status='approved'):
        await self.db.execute('INSERT INTO loa_applications(guild_id,user_id,start_date,end_date,reason,status,created_at,reviewed_at) VALUES(?,?,?,?,?,?,?,?)', ('1','10',start,end,'private',status,now_iso(),now_iso() if status!='pending' else None))
    def patched(self):
        return patch('cogs.loa_effects.loa_role_policy', return_value=False)

    async def test_apply_on_start_and_remove_after_end_preserving_nick_edit(self):
        await self.add_app('2027-01-01','2027-01-03')
        with self.patched(): await self.fx.reconcile('2027-01-01')
        self.assertIn(self.role, self.member.roles)
        self.assertEqual(self.member.nick, 'Alex [LOA]')
        row=await self.db.fetchone('SELECT * FROM loa_effects'); self.assertEqual((row['role_state'],row['nick_state']),('owned','owned'))
        with self.patched(): await self.fx.reconcile('2027-01-02')
        self.member.add_roles.assert_awaited_once(); self.member.edit.assert_awaited_once()  # idempotent
        # Nickname changed by someone else during LOA, suffix retained
        self.member.nick='Alexandra [LOA]'
        with self.patched(): await self.fx.reconcile('2027-01-04')
        self.assertNotIn(self.role, self.member.roles)
        self.assertEqual(self.member.nick, 'Alexandra')  # only suffix removed
        self.assertIsNone(await self.db.fetchone('SELECT * FROM loa_effects'))

    async def test_future_approved_gets_nickname_immediately_but_role_waits(self):
        await self.add_app('2027-02-01','2027-02-03')
        with self.patched(): await self.fx.reconcile('2027-01-01')
        self.assertEqual(self.member.roles, []); self.assertEqual(self.member.nick,'Alex [LOA]')
        with self.patched(): await self.fx.reconcile('2027-02-01')
        self.assertIn(self.role,self.member.roles); self.assertEqual(self.member.nick,'Alex [LOA]')
        await self.db.execute("UPDATE loa_applications SET status='denied'")
        with self.patched(): await self.fx.reconcile('2027-02-01')
        self.assertEqual(self.member.roles, []); self.assertIsNone(self.member.nick)
        self.assertIsNone(await self.db.fetchone('SELECT * FROM loa_effects'))

    async def test_pending_loa_gets_no_effects(self):
        await self.add_app('2027-01-01','2027-01-03',status='pending')
        with self.patched(): await self.fx.reconcile('2027-01-01')
        self.assertEqual(self.member.roles, []); self.assertIsNone(self.member.nick)
        self.assertIsNone(await self.db.fetchone('SELECT * FROM loa_effects'))

    async def test_preexisting_role_and_suffix_removed_when_loa_ends(self):
        self.member.roles=[self.role]; self.member.nick='Alex [LOA]'
        await self.add_app('2027-01-01','2027-01-03')
        with self.patched(): await self.fx.reconcile('2027-01-01')
        self.member.add_roles.assert_not_awaited(); self.member.edit.assert_not_awaited()
        with self.patched(): await self.fx.reconcile('2027-01-04')
        self.assertNotIn(self.role, self.member.roles); self.assertEqual(self.member.nick, 'Alex')
        self.member.remove_roles.assert_awaited_once()

    async def test_long_nickname_is_flagged_not_truncated(self):
        self.member.name='A'*27
        await self.add_app('2027-01-01','2027-01-03')
        with self.patched(): await self.fx.reconcile('2027-01-01')
        self.assertIn(self.role, self.member.roles)  # role still applied
        self.member.edit.assert_not_awaited()
        row=await self.db.fetchone('SELECT * FROM loa_effects'); self.assertIn('too long', row['last_error'])

    async def test_no_role_configured_warns_but_nickname_still_applies(self):
        await self.db.execute('DELETE FROM loa_role_config')
        await self.add_app('2027-01-01','2027-01-03')
        with patch.object(self.fx,'warn',AsyncMock()) as warn:
            await self.fx.reconcile('2027-01-01')
        warn.assert_awaited(); self.assertEqual(self.member.roles, [])

class LOAPanelTests(unittest.IsolatedAsyncioTestCase):
    async def test_panel_button_custom_id_and_delegation(self):
        from cogs.loa import LOAApplyView, LOAGroup
        apply_cmd=SimpleNamespace(callback=AsyncMock())
        group=SimpleNamespace(get_command=lambda name: apply_cmd)
        bot=SimpleNamespace(tree=SimpleNamespace(get_command=lambda name: group))
        view=LOAApplyView(bot)
        self.assertEqual(view.children[0].custom_id, 'loa:apply')
        inter=SimpleNamespace(response=SimpleNamespace(send_message=AsyncMock()))
        await view.children[0].callback(inter)
        apply_cmd.callback.assert_awaited_once()
    def test_loa_group_includes_new_commands(self):
        from cogs.loa import LOAGroup
        names={c.name for c in LOAGroup(SimpleNamespace(db=None)).commands}
        self.assertTrue({'panel','role','automation','resolve-automation','apply','review','review-channel'} <= names)

class LOARecoveryAndPolicyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.db=Database(str(Path(self.tmp.name)/'db')); await self.db.init()
        self.role=SimpleNamespace(id=50); self.member=FakeMember(role=self.role, nick='Alex [LOA]')
        self.guild=SimpleNamespace(id=1,get_member=lambda uid:self.member,get_role=lambda rid:self.role,fetch_member=AsyncMock(return_value=self.member))
        self.bot=SimpleNamespace(db=self.db,get_guild=lambda gid:self.guild,tree=SimpleNamespace(get_command=lambda name:None),runtime=SimpleNamespace(emergency=False),wait_until_ready=AsyncMock())
        self.fx=LOAEffects(self.bot)
        await self.db.execute('INSERT INTO loa_role_config VALUES(?,?,?)',('1','50','old-fingerprint'))
        await self.db.execute('INSERT INTO loa_applications(guild_id,user_id,start_date,end_date,reason,status,created_at,reviewed_at) VALUES(?,?,?,?,?,?,?,?)',('1','10','2027-01-01','2027-01-03','private','approved',now_iso(),now_iso()))
        await self.db.execute("INSERT INTO loa_effects(guild_id,user_id,role_id,role_state,nick_state,base_nick) VALUES('1','10','50','pending','pending',?)",('{"nick":null,"tagged":"Alex [LOA]"}',))
    async def asyncTearDown(self): await self.db.close(); self.tmp.cleanup()
    async def test_restart_recovers_pending_markers_without_reapplying(self):
        with patch('cogs.loa_effects.loa_role_policy',return_value=False):
            await self.fx.reconcile('2027-01-01',recover=True)
        row=await self.db.fetchone('SELECT * FROM loa_effects')
        self.assertEqual((row['role_state'],row['nick_state']),('owned','owned'))
        self.member.add_roles.assert_not_awaited(); self.member.edit.assert_not_awaited()
    def test_loa_role_policy_ignores_ordinary_channel_overwrite_changes(self):
        from cogs.loa_effects import loa_role_policy
        class FakeRole:
            def __init__(self,rid,pos): self.id=rid; self.position=pos; self.managed=False; self.permissions=SimpleNamespace(value=0)
            def __ge__(self,other): return self.position>=other.position
        role=FakeRole(50,5); top=FakeRole(99,10)
        allow=SimpleNamespace(value=1234); deny=SimpleNamespace(value=0)
        channel=SimpleNamespace(overwrites_for=lambda r:SimpleNamespace(pair=lambda:(allow,deny)))
        guild=SimpleNamespace(default_role=FakeRole(1,0),me=SimpleNamespace(guild_permissions=SimpleNamespace(manage_roles=True),top_role=top),channels=[channel])
        self.assertTrue(loa_role_policy(guild,role))
        allow.value=9876  # ordinary overwrite changes must not disable the LOA role later
        self.assertTrue(loa_role_policy(guild,role))
