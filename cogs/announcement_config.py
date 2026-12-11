"""Per-server opt-in mention policy and interactive controls."""
import json
import discord
from discord import ui
from core.checks import can_manage_exact_config
from core.interaction_errors import SafeView


async def policy(db, guild_id):
    row=await db.fetchone('SELECT * FROM announcement_mentions WHERE guild_id=?',(str(guild_id),))
    if not row:return {'enabled':False,'broadcast':'none','roles':[],'users':[]}
    try:
        roles=json.loads(row['roles']);users=json.loads(row['users'])
        if not isinstance(roles,list) or not isinstance(users,list) or any(not str(x).isdigit() for x in roles+users) or len(roles)>25 or len(users)>25:raise ValueError()
        broadcast=row['broadcast']
        if broadcast not in ('none','everyone','here'):raise ValueError()
    except (ValueError,TypeError):
        # Never accidentally enable a malformed policy.
        return {'enabled':False,'broadcast':'none','roles':[],'users':[]}
    return {'enabled':bool(row['enabled']),'broadcast':broadcast,'roles':[str(x) for x in roles],'users':[str(x) for x in users]}


async def update(db,guild_id,key,value):
    if key not in ('enabled','broadcast','roles','users'):raise ValueError('Invalid policy field')
    if key in ('roles','users'):value=json.dumps(value)
    async with db._lock:
        c=db._conn
        try:
            c.execute('BEGIN IMMEDIATE')
            c.execute('INSERT OR IGNORE INTO announcement_mentions(guild_id) VALUES(?)',(str(guild_id),))
            c.execute(f'UPDATE announcement_mentions SET {key}=? WHERE guild_id=?',(value,str(guild_id)))
            c.commit()
        except Exception:c.rollback();raise


def embed_for(p):
    e=discord.Embed(title='Announcement mention settings',description='Mentions never send by default. Turn this policy on, then opt in for each announcement. Selections replace the previous list; choose nothing to clear.',color=0x5865f2)
    e.add_field(name='Policy',value='Enabled' if p['enabled'] else 'Disabled',inline=True)
    e.add_field(name='Broadcast',value='@'+p['broadcast'] if p['broadcast']!='none' else 'None',inline=True)
    e.add_field(name='Roles',value=', '.join('<@&'+r+'>' for r in p['roles']) or 'None',inline=False)
    e.add_field(name='Users',value=', '.join('<@'+r+'>' for r in p['users']) or 'None',inline=False)
    e.set_footer(text='Permissions are rechecked in the destination before each send.')
    return e


class PolicyMode(ui.Select):
    def __init__(self,bot):
        self.bot=bot
        super().__init__(placeholder='Enable, disable, or choose broadcast',options=[discord.SelectOption(label=x,value=y) for x,y in [('Enable mentions','enable'),('Disable mentions','disable'),('No broadcast','none'),('Use @everyone','everyone'),('Use @here','here')]],row=0)
    async def callback(self,i):
        v=self.values[0]
        await update(self.bot.db,i.guild.id,'enabled' if v in ('enable','disable') else 'broadcast',int(v=='enable') if v in ('enable','disable') else v)
        await refresh(self.bot,i)


class Roles(ui.RoleSelect):
    def __init__(self,bot):self.bot=bot;super().__init__(placeholder='Set allowed roles (clear selection for none)',min_values=0,max_values=25,row=1)
    async def callback(self,i):
        if any(r.is_default() or r.guild.id!=i.guild.id for r in self.values):return await i.response.send_message('Choose server roles other than @everyone.',ephemeral=True)
        await update(self.bot.db,i.guild.id,'roles',[str(r.id) for r in self.values]);await refresh(self.bot,i)


class Users(ui.UserSelect):
    def __init__(self,bot):self.bot=bot;super().__init__(placeholder='Set allowed users (clear selection for none)',min_values=0,max_values=25,row=2)
    async def callback(self,i):
        await update(self.bot.db,i.guild.id,'users',[str(u.id) for u in self.values]);await refresh(self.bot,i)


class Back(ui.Button):
    def __init__(self,bot):super().__init__(label='Back to Config',style=discord.ButtonStyle.secondary,row=3);self.bot=bot
    async def callback(self,i):
        cog=self.bot.get_cog('ConfigDashboard')
        if not cog:return await i.response.send_message('Configuration is unavailable.',ephemeral=True)
        await cog.open_dashboard(i)


class AnnouncementView(SafeView):
    def __init__(self,bot):
        super().__init__(timeout=900);self.bot=bot
        for item in (PolicyMode(bot),Roles(bot),Users(bot),Back(bot)):self.add_item(item)
    async def interaction_check(self,i):
        if not await super().interaction_check(i):return False
        if not await can_manage_exact_config(self.bot,i):
            await i.response.send_message('Only authorised configuration managers can change this.',ephemeral=True);return False
        return True


async def refresh(bot,i):
    await i.response.edit_message(embed=embed_for(await policy(bot.db,i.guild.id)),view=AnnouncementView(bot),allowed_mentions=discord.AllowedMentions.none())


async def open_config(bot,i):
    if not await can_manage_exact_config(bot,i):return await i.response.send_message('Only authorised configuration managers can change this.',ephemeral=True)
    await i.response.send_message(embed=embed_for(await policy(bot.db,i.guild.id)),view=AnnouncementView(bot),ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
