"""Permission helpers — always validate the real Discord permission bits and
role IDs, never role names."""
from __future__ import annotations

from typing import Iterable, Optional
import os

import discord


def operator_ids():
    return {int(part.strip()) for part in os.getenv('BOT_OPERATOR_IDS', '').split(',') if part.strip().isdigit()}

def is_operator(user):
    return user is not None and getattr(user, 'id', None) in operator_ids()

def is_server_owner_or_operator(guild, user):
    return guild is not None and user is not None and (guild.owner_id == user.id or is_operator(user))

def is_owner_or_admin(guild: Optional[discord.Guild], user: discord.abc.User) -> bool:
    """True only for the guild owner or a member with the actual
    `Administrator` permission bit."""
    if guild is None:
        return False
    if is_operator(user) or user.id == guild.owner_id:
        return True
    member = guild.get_member(user.id)
    if member is None:
        # Not cached (shouldn't happen during an interaction): fail closed.
        return False
    return bool(member.guild_permissions.administrator)


def member_has_any_role(member: discord.Member, role_ids: Iterable[str]) -> bool:
    if not role_ids:
        return False
    member_roles = {str(r.id) for r in member.roles}
    return any(str(rid) in member_roles for rid in role_ids)


def member_id_has_any_role(member_id: int, roles: Iterable[discord.Role]) -> bool:
    return any(r.id == member_id for r in roles)


def manager_plus_roles(guild, cfg):
    """Configured managers and roles above the lowest configured manager role.

    Returns no inferred roles if no configured manager role exists.
    """
    ids = cfg['roles']['manager_role_ids']
    get_role = getattr(guild, 'get_role', lambda _: None)
    resolved = [get_role(int(i)) for i in ids if str(i).isdigit()]
    resolved = [r for r in resolved if r is not None]
    if not resolved:
        return []
    threshold = min(r.position for r in resolved)
    return [r for r in getattr(guild, 'roles', []) if str(r.id) in ids or r.position > threshold]


def is_manager_plus(member, cfg):
    if is_owner_or_admin(member.guild, member):
        return True
    if member_has_any_role(member, cfg['roles']['manager_role_ids']):
        return True
    return member_has_any_role(member, [str(r.id) for r in manager_plus_roles(member.guild, cfg)])


def high_staff_plus_roles(guild, cfg):
    """Resolve High Staff threshold plus Manager+ roles for channel policies."""
    ids=cfg['roles']['high_staff_role_ids']
    get_role=getattr(guild,'get_role',lambda _:None)
    resolved=[get_role(int(rid)) for rid in ids if str(rid).isdigit()]
    resolved=[r for r in resolved if r is not None]
    result={r.id:r for r in manager_plus_roles(guild,cfg)}
    if resolved:
        threshold=min(r.position for r in resolved)
        for role in getattr(guild,'roles',[]):
            if str(role.id) in ids or role.position>threshold: result[role.id]=role
    return list(result.values())


def winner_high_roles(guild,cfg):
    """High Staff+ for winner access, excluding explicitly lower staff roles."""
    roles=cfg['roles']
    explicit_high=set(roles['high_staff_role_ids']+roles['manager_role_ids'])
    explicitly_lower=set(roles['staff_team_role_ids'])-explicit_high
    everyone=getattr(getattr(guild,'default_role',None),'id',None)
    return [role for role in high_staff_plus_roles(guild,cfg) if str(role.id) not in explicitly_lower and role.id!=everyone]


def is_winner_high_staff(member,cfg):
    if is_owner_or_admin(member.guild,member):return True
    return member_has_any_role(member,[str(role.id) for role in winner_high_roles(member.guild,cfg)])


def is_high_staff_plus(member, cfg):
    """High Staff or role above the configured High Staff threshold, Manager+, or admin.

    No threshold is inferred when the configured role has been removed.
    """
    if is_manager_plus(member, cfg):
        return True
    guild = member.guild
    ids = cfg['roles']['high_staff_role_ids']
    if member_has_any_role(member, ids):
        return True
    get_role=getattr(guild,'get_role',lambda _:None)
    roles = [get_role(int(rid)) for rid in ids if str(rid).isdigit()]
    roles = [r for r in roles if r is not None]
    if not roles:
        return False
    threshold = min(r.position for r in roles)
    return any(getattr(role, 'position', -1) > threshold for role in member.roles)


async def can_manage_exact_config(bot, interaction):
    """Configured Manager role, real Discord administrator, or server owner.

    Bot operator status alone is neither a grant nor a denial. This check is
    scoped to configuration, leaving other command permission rules intact.
    """
    guild=interaction.guild;user=interaction.user
    if guild is None or user is None:return False
    if user.id==guild.owner_id:return True
    if not isinstance(user,discord.Member):return False
    if getattr(getattr(user,'guild_permissions',None),'administrator',False):return True
    from core.config_store import load_config
    cfg=await load_config(bot.db,str(guild.id))
    return member_has_any_role(user,cfg['roles']['manager_role_ids'])


async def can_manage_config(bot, interaction):
    """Owner/admin or configured Manager+; fail closed for missing guild/member."""
    guild = interaction.guild
    if guild is None or interaction.user is None:
        return False
    if is_owner_or_admin(guild, interaction.user):
        return True
    if not isinstance(interaction.user, discord.Member):
        return False
    from core.config_store import load_config
    cfg = await load_config(bot.db, str(guild.id))
    return is_manager_plus(interaction.user, cfg)
