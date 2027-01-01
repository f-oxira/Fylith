"""Per-guild mention protection handled by Fylith, not Discord AutoMod."""
import json
import random
import re
import discord
from discord import app_commands
from discord.ext import commands
from core.database import now_epoch
from cogs.private_strikes import is_manager

QUEEN_USER_ID = 834689653365800960

PING_REPLIES = (
    "DON'T PING MY QUEEN, YOU HEAR ME? She's busy. Submit a request and await approval.",
    "Excuse you?! My queen is not a public notification service.",
    "The Queen's notification schedule is closed. Please try the royal help desk.",
    "A ping? For her? Bold of you to assume you have an appointment.",
    "My queen is busy being iconic. Your ping has been politely escorted out.",
    "Royal protocol says: no ping without permission. Message removed.",
    "Who authorised this royal disturbance? The Queen is occupied.",
    "The Queen is in a meeting with greatness. Your ping has been declined.",
    "Please do not summon Her Majesty like a side quest.",
    "My queen has a very important appointment with not being bothered.",
    "That ping has been rejected by the Royal Department of Boundaries.",
    "Her Majesty is unavailable. The palace will contact you if necessary.",
    "This is a no-ping zone. The Queen's peace has been restored.",
    "You have reached the Royal Quiet Hours service. Please stop pinging.",
    "My queen is busy. Your notification has been returned to sender.",
    "Royal announcement: stop pinging the Queen. Thank you for your cooperation.",
    "The Queen did not request a summons. Please respect the royal calendar.",
    "Ping denied. Her Majesty is currently doing Queen Things.",
    "A royal disturbance has been detected and removed. Carry on.",
    "The Queen's inbox is not a doorbell. Please use your words elsewhere.",
    "Not every thought needs to become a royal notification. Ping removed.",
    "The palace has reviewed your ping and decided: absolutely not.",
    "My queen is occupied. Kindly take your notification elsewhere.",
    "You have disturbed the royal peace. The message has been dismissed.",
    "Her Majesty is not accepting walk-in pings today.",
    "The Royal Guard has intercepted that ping. You're welcome.",
    "The Queen is busy. Please submit your request in triplicate.",
    "This ping has been denied for being too confident.",
    "Royal boundaries are still boundaries. Please respect them.",
    "The Queen's time is precious. Please don't spend it with unnecessary pings.",
)

 
QUEEN_INSULT_REPLIES = (
    "Don't talk to my queen like that. Try again with some manners.",
    "Careful. That's an Owner you're speaking about. Keep it respectful.",
    "My queen deserves respect. Rephrase that before you embarrass yourself further.",
    "Absolutely not. We do not speak to the Queen like that here.",
    "The Royal Guard has reviewed your attitude and found it lacking.",
    "You can disagree without being disrespectful. Try that.",
    "My queen is not accepting unsolicited nonsense today.",
    "That tone has been denied by royal decree.",
    "Respectfully, take that attitude somewhere else.",
    "The Queen's patience is not a renewable resource. Be civil.",
    "We can have a conversation without the cheap shots.",
    "Not in this server. Keep it respectful when speaking about Foxira.",
    "Your message has failed the basic manners inspection.",
    "The palace requests that you try being decent.",
    "My queen doesn't need to entertain that kind of disrespect.",
    "That was unnecessary. Make your point without the insult.",
    "Royal reminder: criticism is fine; personal insults aren't.",
    "Let's rewind that sentence and add some respect.",
    "The Queen has better things to do than entertain rude comments.",
    "Nope. You can express yourself without talking down to her.",
    "The Royal Department of Manners would like a word.",
    "You have been officially advised to choose a better tone.",
    "We protect the peace around here. Keep it civil.",
    "That comment could use a manners update.",
    "My queen is an Owner. Speak to her with basic respect.",
    "Disagreement accepted. Disrespect rejected.",
    "Let's keep the conversation useful instead of personal.",
    "The royal court recommends an apology and a calmer rewrite.",
    "Try again, but this time leave the insult out.",
    "Respect Foxira. That's the whole announcement.",
)
QUEEN_INSULT_TERMS = (
    "idiot", "stupid", "dumb", "ugly", "loser", "clown", "pathetic",
    "shut up", "hate you", "useless", "worthless", "annoying", "trash",
    "moron", "bitch", "slut", "whore", "stfu", "fuck you", "screw you",
)

def is_queen_insult(message):
    if message.author.bot or message.author.id == QUEEN_USER_ID:
        return False
    normalized = re.sub(r"[^a-z0-9 ]", " ", (getattr(message, "content", "") or "").lower())
    normalized = " ".join(normalized.split())
    targets_queen = any(str(member.id) == str(QUEEN_USER_ID) for member in message.mentions)
    names_queen = "foxira" in normalized
    reference = getattr(message, "reference", None)
    resolved = getattr(reference, "resolved", None) if reference else None
    reply_to_queen = getattr(getattr(resolved, "author", None), "id", None) == QUEEN_USER_ID
    insulted = any(term in normalized for term in QUEEN_INSULT_TERMS)
    return insulted and (targets_queen or names_queen or reply_to_queen)


class PingProtectionGroup(app_commands.Group):
    def __init__(self, bot):
        super().__init__(name="ping-protection", description="Have Fylith remove direct pings to protected members")
        self.bot = bot
        self.db = bot.db

    async def settings(self, guild_id):
        await self.db.execute(
            "INSERT OR IGNORE INTO ping_protection_rules(guild_id,marker,updated_at) VALUES(?,?,?)",
            (str(guild_id), "Fylith message ping protection", now_epoch()),
        )
        return await self.db.fetchone(
            "SELECT * FROM ping_protection_rules WHERE guild_id=?", (str(guild_id),)
        )

    async def disable_legacy_automod(self, guild, row):
        """Disable only the previously recorded bot-owned rule, if one exists."""
        if not row["rule_id"]:
            return None
        try:
            rule = await guild.fetch_automod_rule(int(row["rule_id"]))
        except discord.NotFound:
            return None
        except discord.HTTPException:
            return "I couldn't check the old AutoMod rule. Please check Manage Server permissions."
        if str(rule.creator_id) != str(self.bot.user.id):
            return "The saved AutoMod rule is not owned by this bot, so I left it untouched. Disable it manually if it blocks protected pings."
        try:
            if rule.enabled:
                await rule.edit(enabled=False, reason="Switching Fylith ping protection to message deletion and reply")
        except discord.HTTPException:
            return "I couldn't disable the old AutoMod rule. Disable that old rule manually before testing Fylith's message handler."
        return None

    @app_commands.command(name="set", description="Enable or disable Fylith's delete-and-reply protection for a member")
    async def set(self, interaction: discord.Interaction, member: discord.Member, protected: bool):
        if not await is_manager(interaction, self.db):
            return await interaction.response.send_message("Only Manager+ can manage ping protection.", ephemeral=True)
        if interaction.guild is None or member.guild.id != interaction.guild.id or member.bot:
            return await interaction.response.send_message("Choose a human member of this server.", ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        row = await self.settings(interaction.guild.id)
        legacy_error = await self.disable_legacy_automod(interaction.guild, row)
        if legacy_error:
            return await interaction.followup.send(legacy_error, ephemeral=True)
        desired = json.loads(row["desired_users"] or "[]")
        user_id = str(member.id)
        if protected and user_id not in desired:
            desired.append(user_id)
        elif not protected and user_id in desired:
            desired.remove(user_id)
        await self.db.execute(
            """UPDATE ping_protection_rules SET desired_users=?,applied_enabled=0,
               state='ready',updated_at=? WHERE guild_id=?""",
            (json.dumps(desired), now_epoch(), str(interaction.guild.id)),
        )
        state = "enabled" if protected else "disabled"
        await interaction.followup.send(
            f"Fylith message-based ping protection is now **{state}** for {member.mention}. "
            "When enabled, Fylith deletes messages that directly mention them and posts a random royal response. "
            "The bot needs **Manage Messages** in channels where it should remove pings.",
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @app_commands.command(name="status", description="Show members protected by Fylith's message handler")
    async def status(self, interaction: discord.Interaction, page: app_commands.Range[int, 1] = 1):
        if not await is_manager(interaction, self.db):
            return await interaction.response.send_message("Only Manager+ can view ping protection.", ephemeral=True)
        row = await self.settings(interaction.guild.id)
        users = json.loads(row["desired_users"] or "[]")
        start = (page - 1) * 20
        shown = ", ".join(f"<@{uid}>" for uid in users[start:start + 20]) or "none on this page"
        await interaction.response.send_message(
            f"Mode: Fylith deletes and replies (not AutoMod)\nProtected members: {len(users)} · Page {page}\n{shown}",
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @app_commands.command(name="reconcile", description="Check and refresh the saved message-based protection settings")
    async def reconcile_command(self, interaction: discord.Interaction):
        if not await is_manager(interaction, self.db):
            return await interaction.response.send_message("Only Manager+ can reconcile ping protection.", ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        row = await self.settings(interaction.guild.id)
        error = await self.disable_legacy_automod(interaction.guild, row)
        await self.db.execute(
            "UPDATE ping_protection_rules SET applied_enabled=0,state='ready',updated_at=? WHERE guild_id=?",
            (now_epoch(), str(interaction.guild.id)),
        )
        await interaction.followup.send(
            error or "Message-based ping protection settings are ready. No AutoMod rule is used by the new handler.",
            ephemeral=True,
        )


class PingProtectionService(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.Cog.listener()
    async def on_message(self, message):
        if message.author.bot or message.webhook_id is not None:
            return
        protected_ping = False
        if message.guild is not None and message.mentions:
            row = await self.bot.db.fetchone(
                "SELECT desired_users FROM ping_protection_rules WHERE guild_id=?",
                (str(message.guild.id),),
            )
            if row:
                protected = set(json.loads(row["desired_users"] or "[]"))
                protected_ping = bool(protected.intersection(str(member.id) for member in message.mentions))
        if protected_ping:
            me = message.guild.me
            if me is None or not message.channel.permissions_for(me).manage_messages:
                return
            try:
                await message.delete()
            except (discord.Forbidden, discord.NotFound, discord.HTTPException):
                return
            try:
                await message.channel.send(
                    random.choice(PING_REPLIES),
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except discord.HTTPException:
                # Deletion is the important protection action; do not crash the listener
                # if the channel refuses the follow-up message.
                return
            return
        if is_queen_insult(message):
            try:
                await message.channel.send(random.choice(QUEEN_INSULT_REPLIES), allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                pass
            return
