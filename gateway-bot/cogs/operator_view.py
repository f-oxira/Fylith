"""Private-to-invoker controls for operator messages (prefix replies remain visible)."""
import logging
import discord
from core.checks import is_operator

log=logging.getLogger('bot.operator')

async def send_channel_notice(message, description, *, require_operator=True):
    """A channel acknowledgement is optional and must not leak private data."""
    view=OperatorDismiss(message.author.id,require_operator=require_operator)
    try:
        view.message=await message.channel.send(embed=discord.Embed(title='Super User',description=description),view=view,allowed_mentions=discord.AllowedMentions.none())
        return view.message
    except discord.HTTPException:
        log.warning('Could not send the Super User channel acknowledgement; check channel permissions.')
        return None

class OperatorDismiss(discord.ui.View):
    def __init__(self, owner_id, *, require_operator=True):
        super().__init__(timeout=900)
        self.owner_id = owner_id
        self.require_operator = require_operator
        self.message = None
    async def interaction_check(self, interaction):
        if interaction.user.id != self.owner_id or (self.require_operator and not is_operator(interaction.user)):
            view=OperatorDismiss(interaction.user.id, require_operator=False)
            await interaction.response.send_message(embed=discord.Embed(title='Access denied',description='Only the authorised operator who opened this message may use it.'),view=view,ephemeral=True)
            return False
        return True
    @discord.ui.button(label='Dismiss', style=discord.ButtonStyle.secondary)
    async def dismiss(self, interaction, button):
        self.clear_items()
        await interaction.response.defer()
        try: await interaction.delete_original_response()
        except discord.HTTPException:
            await interaction.edit_original_response(content='Dismissed.',embed=None,view=None)
        self.stop()
    async def on_timeout(self):
        self.clear_items()
        if self.message:
            try: await self.message.edit(view=self)
            except discord.HTTPException: pass

async def send_slash_embed(message,embed,view):
    interaction=message.su_interaction
    if not message.sent:
        message.sent=True
        await interaction.edit_original_response(embed=embed,view=view,allowed_mentions=discord.AllowedMentions.none())
        return await interaction.original_response()
    return await interaction.followup.send(embed=embed,view=view,ephemeral=True,wait=True,allowed_mentions=discord.AllowedMentions.none())

async def send_operator_embed(message, embed):
    """Send private details by DM; only a generic acknowledgement in servers."""
    authorised=is_operator(message.author)
    interaction=getattr(message,'su_interaction',None)
    if interaction is not None:
        view=OperatorDismiss(message.author.id,require_operator=authorised)
        view.message=await send_slash_embed(message,embed,view)
        return view.message
    view=OperatorDismiss(message.author.id,require_operator=authorised)
    if getattr(message,'guild',None) is not None and authorised:
        try:
            view.message=await message.author.send(embed=embed,view=view,allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            log.warning('Could not deliver a Super User DM; operation state may need checking.')
            return await send_channel_notice(message,'Could not send a DM. The operation may already have completed; enable DMs and check its state or audit.')
        await send_channel_notice(message,'Sent you a private response.')
        return view.message
    try:
        view.message=await message.channel.send(embed=embed,view=view,allowed_mentions=discord.AllowedMentions.none())
        return view.message
    except discord.HTTPException:
        log.warning('Could not send the Super User response; check channel or DM permissions.')
        return None

async def su_reply(message, text, **kwargs):
    """A dismiss-only response; unauthorised callers may dismiss their own denial."""
    embed=discord.Embed(title='Super User',description=str(text)[:4000],color=discord.Color.blurple())
    embed.set_footer(text='Operator response')
    return await send_operator_embed(message,embed)

async def show_help(message):
    embed=discord.Embed(title='Super User · Help',color=discord.Color.blurple(),description='Use `/su` to open the private dashboard, or enter a control in its `control` option. For prefix use, add `.su` before a control.')
    embed.add_field(name='Information',value='`dashboard` · `status` · `version` · `uptime`\n`servers` · `diagnostics` · `db` · `tasks` · `cogs`\n`logs` · `audit` · `commands` · `ping`',inline=False)
    embed.add_field(name='Runtime controls',value='`maintenance on|off` — confirmation required\n`emergencylock` / `emergencyunlock`\n`restart` / `shutdown` · `reload`',inline=False)
    embed.add_field(name='Health alerts',value='`health status` · `health dm` · `health off`\n`health channel SERVER_ID CHANNEL_ID`\nChannel alerts are visible to everyone with access.',inline=False)
    embed.add_field(name='Administration',value='`admin add|remove tickets|gw [SERVER_ID] MEMBER AMOUNT [-000]`\n`blacklist [SERVER_ID] tickets|gw add|remove|check user|role ID [reason]`\n`blacklist [SERVER_ID] tickets|gw list`',inline=False)
    embed.add_field(name='Ticket notification roles',value='`ping create role NAME` · `ping remove role ROLE_ID` · `ping list`\n`ping set CATEGORY_ID ROLE_ID on|off` · `ping send`\nIn DMs, include a server ID after `ping`; `send` also needs a channel ID.',inline=False)
    embed.add_field(name='Server feature setup',value='`/ticket question-set|question-list|question-remove` — Manager+; `/config tickets` buttons require the exact Manager role or Discord admin/owner\n`/reactionrole panel|add|remove|list` — Manager+; Discord role permissions also apply\n`/health manager-channel` — Manager+ private warning channel\n`/loa panel|review-channel|decision-channel|role|pending-role|end` — Manager+ LOA setup/actions; `decision-channel` is a staff-visible LOA board (not @everyone), review messages have Accept/Deny buttons, nickname marking starts on acceptance, the role starts on the LOA start date, and pending extensions use their own role and ` [PENDING]`, and endings post to the board after cleanup',inline=False)
    embed.add_field(name='Privacy and access',value='Slash responses are ephemeral and dismissible. A typed `.su` command is visible in a server; detailed prefix responses are sent by DM. Operator status alone does not grant access to another member’s LOA; LOA review and decisions remain Manager+/Discord administrator only.',inline=False)
    embed.set_footer(text='Operator access is checked for every control.')
    await send_operator_embed(message,embed)
