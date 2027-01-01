"""Manager-controlled direct-mention protection using one bot-owned AutoMod rule.

Only the dedicated rule recorded here is touched; unrelated rules are never
edited. Discord can exempt administrators, bots or certain message types.
A blocked message is blocked in its entirety, not silently stripped of a ping.
"""
import asyncio
import json
import uuid
import discord
from discord import app_commands
from core.database import now_epoch
from cogs.private_strikes import is_manager

NOTICE="DON'T PING MY QUEEN. SHE'S BUSY; SUBMIT A REQUEST AND AWAIT APPROVAL."
LEGACY_NOTICE='This member has disabled direct mentions. Please contact them another way.'


def keywords(users):
    values=sorted({str(x) for x in users}, key=int)
    if len(values)>500 or any(not x.isdigit() or not 15<=len(x)<=21 for x in values):
        raise ValueError('Invalid user ID or AutoMod keyword capacity exceeded (maximum 500 protected members).')
    return [pattern for value in values for pattern in (f'*<@{value}>*',f'*<@!{value}>*')]


def rule_matches(rule, bot_id, marker, expected, enabled, custom_messages=(NOTICE,)):
    """Fail closed if the bot-owned rule was edited outside this feature."""
    trigger=rule.trigger
    return (rule.name==marker and str(rule.creator_id)==str(bot_id)
        and rule.event_type==discord.AutoModRuleEventType.message_send
        and trigger.type==discord.AutoModRuleTriggerType.keyword
        and sorted(trigger.keyword_filter or [])==sorted(expected)
        and not (trigger.regex_patterns or []) and not (trigger.allow_list or [])
        and not rule.exempt_role_ids and not rule.exempt_channel_ids
        and len(rule.actions)==1 and rule.actions[0].type==discord.AutoModRuleActionType.block_message
        and rule.actions[0].custom_message in custom_messages and bool(rule.enabled)==bool(enabled))


class PingProtectionGroup(app_commands.Group):
    def __init__(self,bot):
        super().__init__(name='ping-protection',description='Manager-controlled AutoMod direct-mention protection')
        self.bot,self.db=bot,bot.db
        self.locks={}

    async def settings(self,gid):
        await self.db.execute("INSERT OR IGNORE INTO ping_protection_rules(guild_id,marker,updated_at) VALUES(?,?,?)",(str(gid),'Mention protection '+uuid.uuid4().hex,now_epoch()))
        return await self.db.fetchone('SELECT * FROM ping_protection_rules WHERE guild_id=?',(str(gid),))

    async def reconcile(self,guild,*,confirm_missing=False):
        """Reconcile an idempotent rule edit or recover a possibly-created rule."""
        row=await self.settings(guild.id)
        desired=json.loads(row['desired_users']); wanted=keywords(desired)
        old=json.loads(row['applied_keywords']); old_enabled=bool(row['applied_enabled'])
        wanted_keywords=wanted if wanted else old
        wanted_enabled=bool(wanted)
        rule=None
        if row['rule_id']:
            try:rule=await guild.fetch_automod_rule(int(row['rule_id']))
            except discord.NotFound:
                if not confirm_missing:return 'The recorded AutoMod rule was not found. Inspect all AutoMod rules, then use confirm_missing:true to recreate it if appropriate.'
                try:rules=await guild.fetch_automod_rules()
                except discord.HTTPException:return 'Cannot verify the rule list; nothing was recreated.'
                if any(str(r.id)==str(row['rule_id']) or r.name==row['marker'] for r in rules):
                    return 'A matching rule is still present. Inspect it manually; nothing was recreated.'
                await self.db.execute("UPDATE ping_protection_rules SET rule_id=NULL,applied_keywords='[]',applied_enabled=0,state='pending',updated_at=? WHERE guild_id=?",(now_epoch(),str(guild.id)))
                return await self.reconcile(guild)
            except discord.HTTPException:return 'Could not inspect the AutoMod rule. Check Manage Server permission; nothing was changed.'
        elif row['state'] in ('creating','uncertain'):
            try:rules=await guild.fetch_automod_rules()
            except discord.HTTPException:return 'Could not inspect AutoMod rules. The previous create remains uncertain.'
            candidates=[r for r in rules if r.name==row['marker'] and str(r.creator_id)==str(self.bot.user.id)]
            if len(candidates)>1:return 'Multiple matching bot-owned rules exist. Inspect them manually; nothing was changed.'
            if candidates:
                rule=candidates[0]
                if not rule_matches(rule,self.bot.user.id,row['marker'],wanted_keywords,wanted_enabled,(NOTICE,LEGACY_NOTICE)):
                    return 'A matching rule exists but its settings differ. Inspect it manually; nothing was changed.'
                await self.db.execute("UPDATE ping_protection_rules SET rule_id=?,applied_keywords=?,applied_enabled=?,state='ready',updated_at=? WHERE guild_id=?",(str(rule.id),json.dumps(wanted_keywords),int(wanted_enabled),now_epoch(),str(guild.id)))
                return 'Existing AutoMod rule recovered and verified.'
            if not confirm_missing:
                return 'No matching rule was found. Inspect AutoMod manually for a possibly renamed or unmarked rule before using confirm_missing:true; nothing was created.'
            # Explicit human confirmation plus a complete API list is needed
            # before repeating a possibly accepted create request.
            await self.db.execute("UPDATE ping_protection_rules SET state='pending',updated_at=? WHERE guild_id=?",(now_epoch(),str(guild.id)))
        if not rule and not row['rule_id']:
            if not wanted:
                await self.db.execute("UPDATE ping_protection_rules SET state='ready',updated_at=? WHERE guild_id=?",(now_epoch(),str(guild.id)))
                return 'Protection is off; no rule is needed.'
            await self.db.execute("UPDATE ping_protection_rules SET state='creating',updated_at=? WHERE guild_id=?",(now_epoch(),str(guild.id)))
            try:
                rule=await guild.create_automod_rule(name=row['marker'],event_type=discord.AutoModRuleEventType.message_send,trigger=discord.AutoModTrigger(type=discord.AutoModRuleTriggerType.keyword,keyword_filter=wanted),actions=[discord.AutoModRuleAction(type=discord.AutoModRuleActionType.block_message,custom_message=NOTICE)],enabled=True,reason='Manager requested direct mention protection')
            except Exception:
                await self.db.execute("UPDATE ping_protection_rules SET state='uncertain',updated_at=? WHERE guild_id=?",(now_epoch(),str(guild.id)))
                return 'Rule creation was not confirmed. Check AutoMod and use /ping-protection reconcile; do not retry blindly.'
            if not rule_matches(rule,self.bot.user.id,row['marker'],wanted,True):
                await self.db.execute("UPDATE ping_protection_rules SET rule_id=?,state='uncertain',updated_at=? WHERE guild_id=?",(str(rule.id),now_epoch(),str(guild.id)))
                return 'Created rule has unexpected settings; inspect it manually before using the feature.'
            await self.db.execute("UPDATE ping_protection_rules SET rule_id=?,applied_keywords=?,applied_enabled=1,state='ready',updated_at=? WHERE guild_id=?",(str(rule.id),json.dumps(wanted),now_epoch(),str(guild.id)))
            return 'AutoMod rule created and protection enabled.'
        # A known rule can only be changed if it still has our last confirmed
        # configuration, or already matches the intended update after timeout.
        if rule_matches(rule,self.bot.user.id,row['marker'],wanted_keywords,wanted_enabled):
            pass
        elif rule_matches(rule,self.bot.user.id,row['marker'],old,old_enabled,(NOTICE,LEGACY_NOTICE)):
            await self.db.execute("UPDATE ping_protection_rules SET state='updating',updated_at=? WHERE guild_id=?",(now_epoch(),str(guild.id)))
            try:
                rule=await rule.edit(trigger=discord.AutoModTrigger(type=discord.AutoModRuleTriggerType.keyword,keyword_filter=wanted_keywords),actions=[discord.AutoModRuleAction(type=discord.AutoModRuleActionType.block_message,custom_message=NOTICE)],enabled=wanted_enabled,reason='Manager updated direct mention protection')
            except Exception:
                return 'Rule edit was not confirmed. Use /ping-protection reconcile to compare the actual rule before doing anything else.'
            if not rule_matches(rule,self.bot.user.id,row['marker'],wanted_keywords,wanted_enabled):
                return 'Rule returned unexpected settings; inspect AutoMod manually. No further change was attempted.'
        else:
            return 'The bot-owned rule differs from both the last confirmed and intended settings. Inspect manual edits; nothing was overwritten.'
        await self.db.execute("UPDATE ping_protection_rules SET applied_keywords=?,applied_enabled=?,state='ready',updated_at=? WHERE guild_id=?",(json.dumps(wanted_keywords),int(wanted_enabled),now_epoch(),str(guild.id)))
        return 'AutoMod rule verified and updated.'

    @app_commands.command(name='set',description='Protect or unprotect a member from direct mentions')
    async def set(self,interaction:discord.Interaction,member:discord.Member,protected:bool):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can manage ping protection.',ephemeral=True)
        if member.guild.id!=interaction.guild.id or member.bot:return await interaction.response.send_message('Choose a human member of this server.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        async with self.locks.setdefault(str(interaction.guild.id),asyncio.Lock()):
            row=await self.settings(interaction.guild.id)
            if row['state']!='ready':return await interaction.followup.send('A prior rule update is unresolved. Use /ping-protection status and reconcile first.',ephemeral=True)
            desired=json.loads(row['desired_users']);uid=str(member.id)
            if protected and uid not in desired:desired.append(uid)
            if not protected and uid in desired:desired.remove(uid)
            try:keywords(desired)
            except ValueError as e:return await interaction.followup.send(str(e),ephemeral=True)
            await self.db.execute("UPDATE ping_protection_rules SET desired_users=?,state='pending',updated_at=? WHERE guild_id=?",(json.dumps(desired),now_epoch(),str(interaction.guild.id)))
            result=await self.reconcile(interaction.guild)
        await interaction.followup.send(result+' AutoMod blocks the whole matching message and has Discord-enforced exemptions; this is not a guarantee against all kinds of ping.',ephemeral=True)

    @app_commands.command(name='status',description='Show configured protected members and rule state')
    async def status(self,interaction:discord.Interaction,page:app_commands.Range[int,1]=1):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can view ping protection.',ephemeral=True)
        row=await self.settings(interaction.guild.id);users=json.loads(row['desired_users']);start=(page-1)*20
        text=', '.join('<@'+uid+'>' for uid in users[start:start+20]) or 'none on this page'
        await interaction.response.send_message(f"Rule: {row['rule_id'] or 'not created'} · State: {row['state']} · Desired members: {len(users)} · Page {page}\n{text}\nStatus is last recorded state, not proof of current Discord enforcement. Exemptions and message-type limitations apply.",ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='reconcile',description='Inspect and reconcile a pending AutoMod update')
    async def reconcile_command(self,interaction:discord.Interaction,confirm_missing:bool=False):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can reconcile ping protection.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        async with self.locks.setdefault(str(interaction.guild.id),asyncio.Lock()):
            result=await self.reconcile(interaction.guild,confirm_missing=confirm_missing)
        await interaction.followup.send(result,ephemeral=True)
