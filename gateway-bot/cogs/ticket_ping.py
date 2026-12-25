"""Per-category ticket notification roles and reaction subscriptions."""
import asyncio
import logging
import re
import discord
from discord import app_commands
from discord.ext import commands
from core.checks import is_manager_plus, is_operator
from core.config_store import load_config

log=logging.getLogger('ticket-ping')
EMOJIS=('1️⃣','2️⃣','3️⃣','4️⃣','5️⃣','6️⃣','7️⃣','8️⃣','9️⃣','🔟')

def safe_role(guild, role):
    if not role or role == guild.default_role or role.managed or role.permissions.value != 0 or not guild.me or not guild.me.guild_permissions.manage_roles or role >= guild.me.top_role:
        return False
    # Roles used as self-service subscriptions must not unlock channel permissions.
    return not any(channel.overwrites_for(role).pair()[0].value for channel in guild.channels)

async def category_ping_roles(db,guild,category_id):
    rows=await db.fetchall('SELECT p.role_id FROM ping_category_roles p JOIN ping_roles r ON r.guild_id=p.guild_id AND r.role_id=p.role_id WHERE p.guild_id=? AND p.category_id=? ORDER BY p.role_id',(str(guild.id),str(category_id)))
    roles=[]
    for row in rows:
        role=guild.get_role(int(row['role_id']))
        if role: roles.append(role)
    return roles

class TicketPing(commands.Cog):
    def __init__(self,bot): self.bot=bot;self.db=bot.db;self.locks={}
    async def create_role(self,guild,name):
        name=name.strip()
        if not 1<=len(name)<=100: raise ValueError('Role name must be 1–100 characters.')
        async with self.locks.setdefault(guild.id,asyncio.Lock()):
            rows=await self.db.fetchall('SELECT emoji FROM ping_roles WHERE guild_id=?',(str(guild.id),))
            emoji=next((e for e in EMOJIS if e not in {r['emoji'] for r in rows}),None)
            if not emoji: raise ValueError('A maximum of 10 toggle roles is supported.')
            if not guild.me or not guild.me.guild_permissions.manage_roles: raise ValueError('The bot needs Manage Roles.')
            role=await guild.create_role(name=name,permissions=discord.Permissions.none(),mentionable=False,reason='Ticket notification toggle')
            try:
                await self.db.execute('INSERT INTO ping_roles VALUES(?,?,?)',(str(guild.id),str(role.id),emoji))
                await self.db.execute('DELETE FROM ping_panels WHERE guild_id=?',(str(guild.id),))
            except Exception:
                try: await role.delete(reason='Failed to register notification role')
                except discord.HTTPException: log.exception('Could not remove orphan role')
                raise
            return role,emoji
    async def remove_role(self,guild,role_id):
        async with self.locks.setdefault(guild.id,asyncio.Lock()):
            n=await self.db.execute_changed('DELETE FROM ping_roles WHERE guild_id=? AND role_id=?',(str(guild.id),str(role_id)))
            await self.db.execute('DELETE FROM ping_category_roles WHERE guild_id=? AND role_id=?',(str(guild.id),str(role_id)))
            await self.db.execute('DELETE FROM ping_panels WHERE guild_id=?',(str(guild.id),))
            return n
    async def set_role(self,guild,category,role,enabled):
        row=await self.db.fetchone('SELECT 1 FROM ping_roles WHERE guild_id=? AND role_id=?',(str(guild.id),str(role.id)))
        if not row: raise ValueError('That role is not a registered toggle role.')
        if enabled:
            if not safe_role(guild,role): raise ValueError('Role is unsafe or above the bot: use a zero-permission role with no channel overrides.')
            await self.db.execute('INSERT OR IGNORE INTO ping_category_roles VALUES(?,?,?)',(str(guild.id),str(category.id),str(role.id)))
        else: await self.db.execute('DELETE FROM ping_category_roles WHERE guild_id=? AND category_id=? AND role_id=?',(str(guild.id),str(category.id),str(role.id)))
    async def listing(self,guild):
        rows=await self.db.fetchall('SELECT role_id,emoji FROM ping_roles WHERE guild_id=? ORDER BY rowid',(str(guild.id),))
        mappings=await self.db.fetchall('SELECT category_id,role_id FROM ping_category_roles WHERE guild_id=? ORDER BY category_id',(str(guild.id),))
        if not rows: return 'No notification roles configured.'
        lines=[]
        for r in rows:
            role=guild.get_role(int(r['role_id'])); cats=[f'<#{x["category_id"]}>' for x in mappings if x['role_id']==r['role_id']]
            lines.append(f'{r["emoji"]} {role.mention if role else "Deleted role ("+r["role_id"]+")"} — categories: {", ".join(cats) or "none"}')
        return '\n'.join(lines)
    async def send_panel(self,guild,channel):
        async with self.locks.setdefault(guild.id,asyncio.Lock()):
            rows=await self.db.fetchall('SELECT role_id,emoji FROM ping_roles WHERE guild_id=? ORDER BY rowid',(str(guild.id),))
            roles=[(guild.get_role(int(r['role_id'])),r['emoji']) for r in rows]
            roles=[(r,e) for r,e in roles if safe_role(guild,r)]
            if not roles: raise ValueError('No safe toggle roles available. Create one first.')
            embed=discord.Embed(title='Ticket notifications',description='React to receive ticket notifications for the selected role. Remove your reaction to unsubscribe.\n\n'+'\n'.join(f'{e} — {r.mention}' for r,e in roles),color=0x5865f2)
            msg=await channel.send(embed=embed,allowed_mentions=discord.AllowedMentions.none())
            try:
                for _,emoji in roles: await msg.add_reaction(emoji)
                await self.db.execute('INSERT INTO ping_panels VALUES(?,?,?) ON CONFLICT(guild_id) DO UPDATE SET channel_id=excluded.channel_id,message_id=excluded.message_id',(str(guild.id),str(channel.id),str(msg.id)))
            except Exception:
                try: await msg.delete()
                except discord.HTTPException: pass
                raise
            return msg
    async def react(self,payload,adding):
        if not payload.guild_id or payload.user_id==self.bot.user.id: return
        state=getattr(self.bot,'runtime',None)
        if state and state.blocked(discord.Object(id=payload.user_id)): return
        panel=await self.db.fetchone('SELECT * FROM ping_panels WHERE guild_id=? AND message_id=?',(str(payload.guild_id),str(payload.message_id)))
        if not panel: return
        row=await self.db.fetchone('SELECT role_id FROM ping_roles WHERE guild_id=? AND emoji=?',(str(payload.guild_id),str(payload.emoji)))
        if not row: return
        guild=self.bot.get_guild(payload.guild_id)
        if guild is None: return
        async with self.locks.setdefault((payload.guild_id,payload.user_id),asyncio.Lock()):
            # Re-check registration and actual current reaction after acquiring the lock.
            panel=await self.db.fetchone('SELECT 1 FROM ping_panels WHERE guild_id=? AND message_id=?',(str(payload.guild_id),str(payload.message_id)))
            row=await self.db.fetchone('SELECT role_id FROM ping_roles WHERE guild_id=? AND emoji=?',(str(payload.guild_id),str(payload.emoji)))
            if not panel or not row: return
            try:
                channel=guild.get_channel(payload.channel_id) or await guild.fetch_channel(payload.channel_id)
                msg=await channel.fetch_message(payload.message_id)
                reaction=next((r for r in msg.reactions if str(r.emoji)==str(payload.emoji)),None)
                present=False
                if reaction:
                    async for u in reaction.users(limit=None):
                        if u.id==payload.user_id: present=True;break
                member=guild.get_member(payload.user_id) or await guild.fetch_member(payload.user_id)
                role=guild.get_role(int(row['role_id']))
                if member.bot or not safe_role(guild,role): return
                if present and role not in member.roles: await member.add_roles(role,reason='Ticket ping subscription')
                elif not present and role in member.roles: await member.remove_roles(role,reason='Ticket ping unsubscription')
            except (discord.HTTPException,discord.ClientException): log.exception('Could not update ticket ping subscription')
    @commands.Cog.listener()
    async def on_raw_reaction_add(self,payload): await self.react(payload,True)
    @commands.Cog.listener()
    async def on_raw_reaction_remove(self,payload): await self.react(payload,False)

async def authorized(interaction,cog):
    if not interaction.guild or not isinstance(interaction.user,discord.Member): return False
    cfg=await load_config(cog.db,str(interaction.guild.id))
    return is_manager_plus(interaction.user,cfg)

class PingGroup(app_commands.Group):
    async def allowed(self, interaction):
        if not await authorized(interaction,self.cog):
            await interaction.response.send_message('Only Manager+ can configure notification roles.',ephemeral=True);return False
        return True
    @app_commands.command(name='create',description='Create a notification toggle role')
    async def create(self,interaction:discord.Interaction,name:str):
        if not await self.allowed(interaction): return
        await interaction.response.defer(ephemeral=True,thinking=True)
        try: role,emoji=await self.cog.bot.get_cog('TicketPing').create_role(interaction.guild,name)
        except (ValueError,discord.HTTPException) as e: return await interaction.followup.send(f'Could not create role: {e}',ephemeral=True)
        await interaction.followup.send(f'Created {role.mention} ({emoji}). Set its ticket categories with /ticket ping set and post a new panel with /ticket ping send.',ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
    @app_commands.command(name='remove',description='Unregister a toggle role without deleting it')
    async def remove(self,interaction:discord.Interaction,role:discord.Role):
        if not await self.allowed(interaction): return
        n=await self.cog.bot.get_cog('TicketPing').remove_role(interaction.guild,role.id)
        await interaction.response.send_message('Role unregistered, not deleted. Repost the panel.' if n else 'Role was not registered.',ephemeral=True)
    @app_commands.command(name='list',description='List toggle roles and category mappings')
    async def list(self,interaction:discord.Interaction):
        if not await self.allowed(interaction): return
        text=await self.cog.bot.get_cog('TicketPing').listing(interaction.guild)
        await interaction.response.send_message(text[:1900],ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
    @app_commands.command(name='set',description='Enable or disable a toggle ping for a ticket category')
    async def set(self,interaction:discord.Interaction,category:discord.CategoryChannel,role:discord.Role,enabled:bool):
        if not await self.allowed(interaction): return
        try: await self.cog.bot.get_cog('TicketPing').set_role(interaction.guild,category,role,enabled)
        except ValueError as e: return await interaction.response.send_message(str(e),ephemeral=True)
        await interaction.response.send_message('Category notification setting saved.',ephemeral=True)
    @app_commands.command(name='send',description='Post the ticket notification reaction panel')
    async def send(self,interaction:discord.Interaction,channel:discord.TextChannel=None):
        if not await self.allowed(interaction): return
        await interaction.response.defer(ephemeral=True,thinking=True)
        try: msg=await self.cog.bot.get_cog('TicketPing').send_panel(interaction.guild,channel or interaction.channel)
        except (ValueError,discord.HTTPException) as e: return await interaction.followup.send(f'Could not post panel: {e}',ephemeral=True)
        await interaction.followup.send(f'Panel posted: {msg.jump_url}. Previous panels are inactive.',ephemeral=True)


from cogs.operator_view import su_reply
from cogs.operator_audit import begin, finish
async def operator_command(bot,message,args):
    if not is_operator(message.author): return await su_reply(message, 'Not authorised.')
    guild=message.guild
    if args and args[0].isdigit():
        guild=bot.get_guild(int(args[0]));args=args[1:]
        if guild is None: return await su_reply(message, 'The bot is not connected to that server.')
    if guild is None: return await su_reply(message, 'In DMs, provide the server ID before the ping subcommand.')
    cog=bot.get_cog('TicketPing')
    audit_id = None
    if args and args[0].lower() in ('create','remove','set','send'):
        audit_id=await begin(bot,message.author.id,'ping '+args[0].lower(),str(guild.id))
    succeeded=False
    audit_target=str(guild.id)
    try:
        if len(args)>=3 and args[:2]==['create','role']:
            role,emoji=await cog.create_role(guild,' '.join(args[2:]));audit_target=f'{guild.id}:role:{role.id}';text=f'Created {role.mention} ({emoji}). Set categories and repost the panel.'
        elif len(args)==3 and args[:2]==['remove','role']:
            uid=re.sub(r'[^0-9]','',args[2]);n=await cog.remove_role(guild,uid);audit_target=f'{guild.id}:role:{uid}';text='Unregistered; role was not deleted. Repost the panel.' if n else 'Role not registered.'
        elif args==['list']:
            text=await cog.listing(guild)
        elif args[0:1]==['send'] and len(args) in (1,2):
            if len(args)==2:
                match=re.fullmatch(r'<#(\d+)>|(\d+)',args[1])
                if not match: raise ValueError('Provide a channel ID or mention.')
                channel=guild.get_channel(int(match.group(1) or match.group(2)))
            else: channel=message.channel if message.guild is not None else None
            if not isinstance(channel,discord.TextChannel) or channel.guild.id!=guild.id:
                raise ValueError('Provide a text channel in the selected server; a channel ID is required in DMs.')
            msg=await cog.send_panel(guild,channel);audit_target=f'{guild.id}:channel:{channel.id}';text=f'Panel posted: {msg.jump_url}. Previous panels are inactive.'
        elif len(args)==4 and args[0]=='set' and args[3].lower() in ('on','off'):
            cat=guild.get_channel(int(re.sub(r'[^0-9]','',args[1])));role=guild.get_role(int(re.sub(r'[^0-9]','',args[2])))
            if not isinstance(cat,discord.CategoryChannel) or not role: raise ValueError('Provide a valid category ID and role mention or ID.')
            await cog.set_role(guild,cat,role,args[3].lower()=='on');audit_target=f'{guild.id}:category:{cat.id}:role:{role.id}';text='Category notification setting saved.'
        else: text='Usage: `.su ping create role NAME`, `.su ping remove role ROLE_ID`, `.su ping list`, `.su ping set CATEGORY_ID ROLE_ID on|off`, `.su ping send`.'
        succeeded=not text.startswith('Usage:')
    except ValueError as exc: text=f'Could not complete request: {exc}'
    except discord.HTTPException:
        log.exception('Discord rejected ticket notification operation')
        text='Discord rejected the operation. Check bot permissions and the server console.'
    except Exception:
        if audit_id is not None:
            try: await finish(bot,audit_id,'failed')
            except Exception: log.exception('Could not finish SU audit record')
        raise
    if audit_id is not None:
        await bot.db.execute('UPDATE su_audit SET target=? WHERE id=?',(audit_target,audit_id))
        await finish(bot,audit_id,'completed' if succeeded else 'rejected')
    elif args==['list']:
        from cogs.operator_dashboard import audit
        await audit(bot,message.author.id,'ping list','completed',str(guild.id))
    await su_reply(message, text[:1900],allowed_mentions=discord.AllowedMentions.none())
