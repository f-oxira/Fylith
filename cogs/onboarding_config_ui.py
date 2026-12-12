"""Discord onboarding setup menu using the existing service and tables."""
import json
import discord
from discord import ui
from core.interaction_errors import SafeView
from cogs.private_strikes import is_manager
from cogs.staff_onboarding_commands import ResourceEditModal,PanelStyleModal


async def render(bot,guild,role_id=None):
    settings=await bot.db.fetchone('SELECT * FROM staff_onboarding_settings WHERE guild_id=?',(str(guild.id),))
    roles=await bot.db.fetchall('SELECT role_id,completion_role_ids FROM staff_onboarding_roles WHERE guild_id=? ORDER BY role_id',(str(guild.id),))
    e=discord.Embed(title='Staff Onboarding Configuration',description='Choose a configured role, then choose the independent resource to edit. Each section supports up to five 4,000-character parts. Changes save separately.',color=0x5865f2)
    e.add_field(name='Trigger roles',value=', '.join('<@&'+r['role_id']+'>' for r in roles)[:1024] or 'None — add roles with /onboarding role.',inline=False)
    e.add_field(name='Selected role',value='<@&'+str(role_id)+'>' if role_id else 'Choose a configured role below.',inline=True)
    selected=next((r for r in roles if str(r['role_id'])==str(role_id)),None)
    try:rewards=json.loads(selected['completion_role_ids'] or '[]') if selected else []
    except (TypeError,ValueError):rewards=[]
    if not isinstance(rewards,list):rewards=[]
    e.add_field(name='Completion rewards',value=', '.join('<@&'+str(x)+'>' for x in rewards) or ('None configured' if selected else 'Select a role below.'),inline=True)
    e.add_field(name='Checklist',value='Use /onboarding task-add and task-remove to configure tasks; members use /onboarding progress and task-check. Active required tasks gate completion after private notebook and resources are ready.',inline=False)
    if settings:
        e.add_field(name='Panel mode',value=settings['panel_mode'].title(),inline=True)
        e.add_field(name='Panel title',value=settings['panel_title'],inline=False)
        e.add_field(name='Panel channel',value=f"<#{settings['panel_channel_id']}>" if settings['panel_channel_id'] else 'Not configured',inline=True)
        e.add_field(name='Detection',value='Enabled' if settings['enabled'] else 'Disabled',inline=True)
    else:e.add_field(name='Setup',value='Configure channels first with /onboarding configure.',inline=False)
    e.set_footer(text='Shared panels are visible to the channel; notebooks and audit stay private.')
    return e


class RolePicker(ui.RoleSelect):
    def __init__(self,bot):self.bot=bot;super().__init__(placeholder='Select configured trigger role',min_values=1,max_values=1,row=0)
    async def callback(self,i):
        role=self.values[0]
        row=await self.bot.db.fetchone('SELECT 1 FROM staff_onboarding_roles WHERE guild_id=? AND role_id=?',(str(i.guild.id),str(role.id)))
        if not row:return await i.response.send_message('Configure this role first with /onboarding role.',ephemeral=True)
        await i.response.edit_message(embed=await render(self.bot,i.guild,role.id),view=ConfigView(self.bot,role.id),allowed_mentions=discord.AllowedMentions.none())


class SectionPicker(ui.Select):
    def __init__(self,bot,role_id):
        self.bot,self.role_id=bot,role_id
        super().__init__(placeholder='Choose a resource to edit',row=1,options=[discord.SelectOption(label=label,value=key) for key,label in [('welcome','Welcome'),('guide','Staff guide'),('rules','Staff rules'),('training','Training'),('responsibilities','Responsibilities'),('support','Help and support')]])
    async def callback(self,i):
        if not self.role_id:return await i.response.send_message('Select a configured role first.',ephemeral=True)
        row=await self.bot.db.fetchone('SELECT * FROM staff_onboarding_roles WHERE guild_id=? AND role_id=?',(str(i.guild.id),str(self.role_id)))
        if not row:return await i.response.send_message('That role is no longer configured.',ephemeral=True)
        try:modal=ResourceEditModal(self.bot,i.guild.id,self.role_id,self.values[0],row[self.values[0]])
        except ValueError as exc:return await i.response.send_message(str(exc),ephemeral=True)
        await i.response.send_modal(modal)


class PanelStyle(ui.Button):
    def __init__(self,bot):super().__init__(label='Edit panel message',style=discord.ButtonStyle.primary,row=2);self.bot=bot
    async def callback(self,i):
        row=await self.bot.db.fetchone('SELECT * FROM staff_onboarding_settings WHERE guild_id=?',(str(i.guild.id),))
        if not row:return await i.response.send_message('Configure the onboarding channels first.',ephemeral=True)
        await i.response.send_modal(PanelStyleModal(self.bot,i.guild.id,row))


class SetupHelp(ui.Button):
    def __init__(self):super().__init__(label='Setup help',style=discord.ButtonStyle.secondary,row=2)
    async def callback(self,i):
        await i.response.send_message('Use `/onboarding configure` to choose channels and shared or private panels; `/onboarding role` adds each trigger role and its private notebook category. Edit the resources here, then enable detection with `/onboarding enable`. `/onboarding status` lists delivery issues.',ephemeral=True)


class EmojiPicker(ui.Select):
    def __init__(self,bot,role_id):
        self.bot,self.role_id=bot,role_id
        super().__init__(placeholder='Add an emoji to the panel title',row=3,options=[discord.SelectOption(label=name,value=emoji,emoji=emoji) for name,emoji in [('Wave','👋'),('Celebrate','🎉'),('Check','✅'),('Shield','🛡️'),('Star','⭐'),('Book','📘')]])
    async def callback(self,i):
        from core.onboarding_resources import utf16_length
        from core.database import now_epoch
        gid=str(i.guild.id);emoji=self.values[0];changed=False
        async with self.bot.db._lock:
            c=self.bot.db._conn
            try:
                c.execute('BEGIN IMMEDIATE')
                row=c.execute('SELECT panel_title FROM staff_onboarding_settings WHERE guild_id=?',(gid,)).fetchone()
                if row and utf16_length(row['panel_title']+' '+emoji)<=256:
                    c.execute('UPDATE staff_onboarding_settings SET panel_title=? WHERE guild_id=?',(row['panel_title']+' '+emoji,gid))
                    c.execute("INSERT INTO staff_onboarding_events(guild_id,actor_id,kind,created_at) VALUES(?,?,'panel_style_configured',?)",(gid,str(i.user.id),now_epoch()))
                    changed=True
                c.commit()
            except Exception:c.rollback();raise
        if not changed:return await i.response.send_message('Configure channels first or shorten the panel title before adding an emoji.',ephemeral=True)
        await i.response.edit_message(embed=await render(self.bot,i.guild,self.role_id),view=ConfigView(self.bot,self.role_id),allowed_mentions=discord.AllowedMentions.none())


class Back(ui.Button):
    def __init__(self,bot):super().__init__(label='Back to Config',style=discord.ButtonStyle.secondary,row=2);self.bot=bot
    async def callback(self,i):
        cog=self.bot.get_cog('ConfigDashboard')
        if not cog:return await i.response.send_message('Configuration is unavailable.',ephemeral=True)
        await cog.open_dashboard(i)


class ConfigView(SafeView):
    def __init__(self,bot,role_id=None):
        super().__init__(timeout=900);self.bot=bot
        for item in (RolePicker(bot),SectionPicker(bot,role_id),PanelStyle(bot),SetupHelp(),Back(bot),EmojiPicker(bot,role_id)):self.add_item(item)
    async def interaction_check(self,i):
        if not await super().interaction_check(i):return False
        if not await is_manager(i,self.bot.db):await i.response.send_message('Only Manager+ can configure onboarding.',ephemeral=True);return False
        return True


async def open_menu(bot,i):
    if not await is_manager(i,bot.db):return await i.response.send_message('Only Manager+ can configure onboarding.',ephemeral=True)
    await i.response.send_message(embed=await render(bot,i.guild),view=ConfigView(bot),ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
