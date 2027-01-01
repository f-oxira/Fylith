"""Independent reaction roles, with fail-closed permission-change detection."""
import asyncio
import hashlib
import json
import logging
import discord
from discord import app_commands
from discord.ext import commands
from core.checks import is_manager_plus
from core.config_store import load_config

log=logging.getLogger('bot.reaction_roles')
# Never make self-service roles that can hand out elevated administrative power.
DANGEROUS=('administrator','manage_guild','manage_roles','manage_channels','manage_webhooks','ban_members','kick_members','moderate_members','mention_everyone')

def role_policy(guild,role):
    if role is None or role == guild.default_role or role.managed or guild.me is None: raise ValueError('Choose an existing, unmanaged, non-default role.')
    if not guild.me.guild_permissions.manage_roles or role >= guild.me.top_role: raise ValueError('The bot needs Manage Roles and a higher role than the selected role.')
    if any(getattr(role.permissions,key,False) for key in DANGEROUS): raise ValueError('Roles with administrative, moderation or role-management powers cannot be self-assigned.')
    entries=[]
    for channel in guild.channels:
        allow,deny=channel.overwrites_for(role).pair()
        if any(getattr(allow,key,False) for key in DANGEROUS): raise ValueError('A channel overwrite grants this role sensitive management permissions.')
        if allow.value or deny.value: entries.append((channel.id,allow.value,deny.value))
    payload=[role.id,role.permissions.value,sorted(entries)]
    digest=hashlib.sha256(json.dumps(payload,separators=(',',':')).encode()).hexdigest()
    return digest,bool(role.permissions.value or any(x[1] for x in entries))

async def manager(interaction,db):
    return bool(interaction.guild and isinstance(interaction.user,discord.Member) and is_manager_plus(interaction.user,await load_config(db,str(interaction.guild.id))))

class ReactionRoles(commands.Cog):
    def __init__(self,bot):self.bot=bot;self.db=bot.db;self._locks={}
    async def react(self,payload,adding):
        if not payload.guild_id or payload.user_id==getattr(self.bot.user,'id',None): return
        if getattr(getattr(self.bot,'runtime',None),'blocked',lambda _:False)(None): return
        gid=str(payload.guild_id);uid=str(payload.user_id)
        key=str(payload.emoji.id) if payload.emoji.id else str(payload.emoji)
        row=await self.db.fetchone('SELECT * FROM reaction_roles WHERE guild_id=? AND message_id=? AND emoji_key=?',(gid,str(payload.message_id),key))
        if not row:return
        guild=self.bot.get_guild(payload.guild_id)
        if not guild:return
        role=guild.get_role(int(row['role_id']))
        if role is None:return
        fingerprint=None
        if adding:
            try: fingerprint,_=role_policy(guild,role)
            except ValueError:
                log.warning('Reaction role %s disabled by current safety policy',row['role_id']);return
            if fingerprint!=row['policy_hash']:
                log.warning('Reaction role %s changed since configuration; reconfiguration required',row['role_id']);return
        member=payload.member if adding and payload.member else guild.get_member(payload.user_id)
        if member is None:
            try: member=await guild.fetch_member(payload.user_id)
            except discord.HTTPException:return
        if member.bot:return
        lock=self._locks.setdefault((gid,str(role.id),uid),asyncio.Lock())
        async with lock:
            current=await self.db.fetchone('SELECT policy_hash FROM reaction_roles WHERE guild_id=? AND message_id=? AND emoji_key=? AND role_id=?',(gid,str(payload.message_id),key,str(role.id)))
            if not current or (adding and current['policy_hash']!=fingerprint):return
            grant=await self.db.fetchone('SELECT 1 FROM reaction_role_grants WHERE guild_id=? AND role_id=? AND user_id=?',(gid,str(role.id),uid))
            try:
                if adding and role not in member.roles and not grant:
                    await member.add_roles(role,reason='Self-service reaction role')
                    await self.db.execute('INSERT OR IGNORE INTO reaction_role_grants(guild_id,role_id,user_id) VALUES(?,?,?)',(gid,str(role.id),uid))
                elif not adding and grant:
                    await member.remove_roles(role,reason='Self-service reaction role removed')
                    await self.db.execute('DELETE FROM reaction_role_grants WHERE guild_id=? AND role_id=? AND user_id=?',(gid,str(role.id),uid))
            except discord.HTTPException: log.exception('Reaction role update failed')
    @commands.Cog.listener()
    async def on_raw_reaction_add(self,payload): await self.react(payload,True)
    @commands.Cog.listener()
    async def on_raw_reaction_remove(self,payload): await self.react(payload,False)

class ReactionRoleGroup(app_commands.Group):
    def __init__(self,bot):super().__init__(name='reactionrole',description='Configure self-service reaction roles');self.bot=bot;self.db=bot.db
    async def check_manager(self,i):
        if await manager(i,self.db):return True
        await i.response.send_message('Only Manager+ can configure reaction roles.',ephemeral=True);return False
    @app_commands.command(name='panel',description='Post a bot message or embed for reaction roles')
    async def panel(self,i:discord.Interaction,channel:discord.TextChannel,text:str,embed:bool=True):
        if not await self.check_manager(i):return
        if not text.strip() or len(text)>1800:return await i.response.send_message('Text must be 1–1800 characters.',ephemeral=True)
        await i.response.defer(ephemeral=True,thinking=True)
        try:
            message=await channel.send(embed=discord.Embed(title='Choose your roles',description=text) if embed else None,content=None if embed else text,allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:return await i.followup.send('Could not post the panel in that channel.',ephemeral=True)
        await self.bot.log_event(i.guild,'reaction_role_panel',f'<@{i.user.id}> posted a reaction-role panel in <#{channel.id}>.')
        await i.followup.send(f'Panel posted: {message.jump_url}. Add mappings using /reactionrole add.',ephemeral=True)
    @app_commands.command(name='add',description='Map a reaction on an existing message to a role')
    @app_commands.describe(message_id='ID of the existing message',emoji='Unicode emoji or custom server emoji',confirm_privileged='Confirm roles with channel or server permissions (Discord administrator required)')
    async def add(self,i:discord.Interaction,channel:discord.TextChannel,message_id:str,emoji:str,role:discord.Role,confirm_privileged:bool=False):
        if not await self.check_manager(i):return
        if not message_id.isdigit():return await i.response.send_message('Provide a numeric message ID.',ephemeral=True)
        if not i.user.guild_permissions.manage_roles and i.user.id!=i.guild.owner_id:return await i.response.send_message('You also need Discord Manage Roles.',ephemeral=True)
        if i.user.id!=i.guild.owner_id and role>=i.user.top_role:return await i.response.send_message('The selected role must be below your highest role.',ephemeral=True)
        try: fingerprint,privileged=role_policy(i.guild,role)
        except ValueError as exc:return await i.response.send_message(str(exc),ephemeral=True)
        if privileged and (not i.user.guild_permissions.administrator or not confirm_privileged):return await i.response.send_message('A Discord administrator must explicitly confirm roles that grant server or channel permissions.',ephemeral=True)
        partial=discord.PartialEmoji.from_str(emoji.strip())
        if not partial.name or len(emoji)>100:return await i.response.send_message('Provide a valid emoji.',ephemeral=True)
        key=str(partial.id) if partial.id else partial.name
        if await self.db.fetchone('SELECT 1 FROM ping_panels WHERE guild_id=? AND message_id=?',(str(i.guild.id),message_id)):
            return await i.response.send_message('This is a ticket notification panel; choose a separate message.',ephemeral=True)
        if await self.db.fetchone('SELECT 1 FROM reaction_roles WHERE guild_id=? AND role_id=?',(str(i.guild.id),str(role.id))):return await i.response.send_message('That role is already registered on a reaction panel. Remove the old mapping first.',ephemeral=True)
        if await self.db.fetchone('SELECT 1 FROM reaction_roles WHERE guild_id=? AND message_id=? AND emoji_key=?',(str(i.guild.id),message_id,key)):return await i.response.send_message('That reaction is already registered on this message.',ephemeral=True)
        await i.response.defer(ephemeral=True,thinking=True)
        try:
            message=await channel.fetch_message(int(message_id));await message.add_reaction(partial)
        except discord.HTTPException:return await i.followup.send('Could not find the message or add that reaction. Check channel permissions and emoji access.',ephemeral=True)
        try: await self.db.execute('INSERT INTO reaction_roles(guild_id,channel_id,message_id,emoji_key,emoji_display,role_id,policy_hash) VALUES(?,?,?,?,?,?,?)',(str(i.guild.id),str(channel.id),message_id,key,str(partial),str(role.id),fingerprint))
        except Exception:
            log.exception('Could not save reaction role mapping');return await i.followup.send('Could not save mapping. The reaction may remain on the message.',ephemeral=True)
        await self.bot.log_event(i.guild,'reaction_role_configured',f'<@{i.user.id}> configured reaction role <@&{role.id}> on message {message_id}.')
        await i.followup.send('Reaction role registered. Members may select multiple roles.',ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
    @app_commands.command(name='remove',description='Unregister a reaction role without changing member roles')
    async def remove(self,i:discord.Interaction,role:discord.Role):
        if not await self.check_manager(i):return
        row=await self.db.fetchone('SELECT * FROM reaction_roles WHERE guild_id=? AND role_id=?',(str(i.guild.id),str(role.id)))
        if not row:return await i.response.send_message('That role is not registered.',ephemeral=True)
        # Preserve ownership records so re-registering the same role does not
        # silently convert bot-granted roles into manually managed roles.
        await i.response.defer(ephemeral=True,thinking=True)
        await self.db.execute('DELETE FROM reaction_roles WHERE guild_id=? AND role_id=?',(str(i.guild.id),str(role.id)))
        await self.bot.log_event(i.guild,'reaction_role_removed',f'<@{i.user.id}> unregistered reaction role <@&{role.id}>.')
        await i.followup.send('Mapping removed. Existing member roles and message reactions were not changed.',ephemeral=True)
    @app_commands.command(name='list',description='List configured reaction-role mappings')
    async def list(self,i:discord.Interaction):
        if not await self.check_manager(i):return
        rows=await self.db.fetchall('SELECT * FROM reaction_roles WHERE guild_id=? ORDER BY message_id LIMIT 40',(str(i.guild.id),))
        text='\n'.join(f"{r['emoji_display']} · <@&{r['role_id']}> · <#{r['channel_id']}> · message `{r['message_id']}`" for r in rows) or 'No reaction roles configured.'
        await i.response.send_message(embed=discord.Embed(title='Reaction roles',description=text[:4000]),ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
