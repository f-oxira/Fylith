"""Safe naming and access primitives for private staff onboarding notebooks."""
from __future__ import annotations
import re
import string
import unicodedata
import discord


SECTIONS=('welcome','guide','rules','training','responsibilities','support')
FIELDS={'emoji','username','user_id','role'}


def validate_template(template):
    if not template or len(template)>120:raise ValueError('Template must be 1–120 characters.')
    try:parts=list(string.Formatter().parse(template))
    except ValueError:raise ValueError('Invalid notebook name template.') from None
    for _,field,spec,conversion in parts:
        if field is not None and (field not in FIELDS or spec or conversion):
            raise ValueError('Only {emoji}, {username}, {user_id} and {role} are allowed; no format expressions.')
    return template


def notebook_name(template,emoji,username,user_id,role):
    value=validate_template(template).format(emoji=emoji,username=username,user_id=str(user_id),role=role).lower()
    result=[]
    for char in value:
        category=unicodedata.category(char)
        if char in ('-','_','【','】','\u200d','\ufe0f') or category[0] in ('L','N') or category=='So':result.append(char)
        elif char.isspace():result.append('-')
    result=re.sub(r'-{2,}','-', ''.join(result)).strip('-_')[:100].strip('-_')
    return result or f'notebook-{user_id}'


def choose_staff_role(member,role_rows):
    configured={str(r['role_id']):r for r in role_rows}
    held=[role for role in member.roles if str(role.id) in configured]
    if not held:return None
    chosen=max(held,key=lambda role:(role.position,role.id))
    return configured[str(chosen.id)]


def private_notebook_overwrites(guild,owner,manager_roles,senior_role=None):
    """Explicit-only overwrites. Discord administrators always bypass them."""
    if not guild.me or not owner:raise ValueError('Notebook owner or bot member is unavailable.')
    roles={role.id:role for role in manager_roles if role is not None}
    if senior_role:roles[senior_role.id]=senior_role
    if not roles or guild.default_role.id in roles:raise ValueError('Configure at least one valid manager role; @everyone cannot receive notebook access.')
    overwrites={guild.default_role:discord.PermissionOverwrite(view_channel=False),
        guild.me:discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True,manage_channels=True,embed_links=True,attach_files=True),
        owner:discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True,embed_links=True,attach_files=True)}
    for role in roles.values():overwrites[role]=discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True,manage_messages=True)
    if len(overwrites)>100:raise ValueError('Too many notebook permission overwrites.')
    return overwrites


def overwrite_fingerprint(overwrites):
    return {(('role' if isinstance(target,discord.Role) or (isinstance(target,discord.Object) and target.type is discord.Role) else 'member'),target.id):tuple(part.value for part in value.pair()) for target,value in overwrites.items()}


def private_thread_parent_safe(guild, parent, manager_roles):
    """Manage Threads grants access to private threads even to non-members.

    Inspect effective parent permissions, including member-specific overrides,
    not just the thread's participant list. Administrators and the guild
    owner bypass channel restrictions and cannot be excluded.
    """
    if not guild.chunked or not guild.me:return False
    allowed={role.id for role in manager_roles}
    if not allowed or guild.default_role.id in allowed:return False
    known_roles={role.id for role in guild.roles}
    known_members={member.id for member in guild.members}
    if not allowed<=known_roles:return False
    for target,overwrite in parent.overwrites.items():
        if isinstance(target,discord.Object):
            if target.type is discord.Role:
                if target.id not in known_roles:return False
            elif target.id not in known_members and target.id not in (guild.me.id,guild.owner_id):
                if overwrite.view_channel is True or overwrite.manage_threads is True:return False
    for role in guild.roles:
        if role.id in allowed or role.permissions.administrator:continue
        perms=parent.permissions_for(role)
        if perms.view_channel and perms.manage_threads:return False
    for member in guild.members:
        if member.id in (guild.me.id,guild.owner_id) or member.guild_permissions.administrator:continue
        if any(role.id in allowed for role in member.roles):continue
        perms=parent.permissions_for(member)
        if perms.view_channel and perms.manage_threads:return False
    return True


def notebook_is_private(guild,channel,owner,manager_roles,senior_role=None):
    """Fail closed if a non-authorised role/member can view the channel.

    A fully chunked member cache is required; Discord administrators and the
    guild owner bypass ordinary overwrites and are intentionally exempt.
    """
    if not guild.chunked or not guild.me or channel.permissions_for(guild.default_role).view_channel:return False
    allowed={r.id for r in manager_roles}
    if senior_role:allowed.add(senior_role.id)
    if not allowed or guild.default_role.id in allowed:return False
    known_roles={role.id for role in guild.roles}
    known_members={member.id for member in guild.members}
    if not allowed<=known_roles:return False
    # discord.py returns typed Object targets when a role/member is no longer
    # cached. A departed account with a View allow can later rejoin; it must not
    # be silently treated as private merely because it is absent today.
    for target,overwrite in channel.overwrites.items():
        if isinstance(target,discord.Object):
            if target.type is discord.Role:
                if target.id not in known_roles:return False
            elif target.id not in known_members and target.id not in (owner.id,guild.me.id,guild.owner_id):
                if overwrite.view_channel is True:return False
    if not channel.permissions_for(owner).view_channel:return False
    mine=channel.permissions_for(guild.me)
    if not (mine.view_channel and mine.send_messages and mine.manage_channels):return False
    for role in guild.roles:
        if role.id==guild.default_role.id or role.id in allowed or role.permissions.administrator:continue
        if channel.permissions_for(role).view_channel:return False
    for member in guild.members:
        if any(role.id not in known_roles for role in member.roles):return False
        if member.id in (owner.id,guild.me.id,guild.owner_id) or member.guild_permissions.administrator:continue
        if any(role.id in allowed for role in member.roles):continue
        if channel.permissions_for(member).view_channel:return False
    return True


def resource_embed(row):
    embed=discord.Embed(title='Staff notebook · onboarding resources',
        description='Your role-specific welcome, responsibilities and training resources are below.',color=0x5865f2)
    for key,title in [('welcome','Welcome'),('guide','Staff Guide'),('rules','Staff Rules'),('training','Training'),('responsibilities','Responsibilities'),('support','Help & Support')]:
        from core.onboarding_resources import utf16_length,chunks_by_units
        value=row[key] or 'Not configured yet.'
        if utf16_length(value)>900:value=chunks_by_units(value,800)[0]+'\n\nFull text is in the numbered resource messages below.'
        embed.add_field(name=title,value=value,inline=False)
    embed.set_footer(text='Use /staff train to revisit these resources.')
    return embed


def notebook_welcome_embed(server_name,user_id,guide_channel_id=None):
    guide=(f'<#{guide_channel_id}>' if guide_channel_id else 'the staff guide channel (ask a Manager+ for its location)')
    description=(
        "Hey! Welcome aboard! We're glad to have you on the team.\n\n"
        "📌 Getting Started\n"
        f"I'd recommend checking out {guide} to familiarize yourself with our staff rules, guidelines, responsibilities, and everything you need to know.\n\n"
        "💬 Need Help?\n"
        "- Have a question?\n"
        "- Need clarification about something?\n"
        "- Facing an issue or unsure what to do?\n\n"
        "Don't hesitate to reach out! I'm always available to guide you and help whenever needed.\n\n"
        "-# Looking forward to working with you and seeing you grow as part of our staff team! 🤝\n\n"
        f"|| <@{user_id}> ||"
    )
    return discord.Embed(title=f'👋 Welcome to {server_name}!',description=description,color=0x5865f2)
