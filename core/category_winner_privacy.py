"""Conservative exposure check for proposed giveaway-winner ticket changes.

This compares effective permissions before and after a prospective edit. It
must not create new low-staff write/management access. A complete member cache
is required. Discord administrators and the guild owner bypass restrictions.
"""
from __future__ import annotations
import discord
from core.category_refresh import parse


def winner_changes_safe(guild,before,after,*,high_role_ids,privileged_member_ids,strict=False):
    if not guild.chunked or guild.me is None:return False
    before,after=parse(before),parse(after)
    roles={str(role.id):role for role in guild.roles}
    members={str(member.id):member for member in guild.members}
    high={str(value) for value in high_role_ids}
    privileged={str(value) for value in privileged_member_ids}|{str(guild.me.id),str(guild.owner_id)}
    default=str(guild.default_role.id)
    if default in high or not high<=roles.keys():return False
    view=discord.Permissions.VALID_FLAGS['view_channel']
    admin=discord.Permissions.VALID_FLAGS['administrator']
    sensitive=(discord.Permissions.VALID_FLAGS['send_messages']|
               discord.Permissions.VALID_FLAGS['manage_channels']|
               discord.Permissions.VALID_FLAGS['manage_roles']|
               discord.Permissions.VALID_FLAGS['manage_webhooks'])
    # Unknown targets with newly granted access cannot be classified; fail
    # closed even if that member is not presently in the member cache.
    for key in before.keys()|after.keys():
        kind,ident=key.split(':',1)
        if kind=='r' and ident not in roles:return False
        if kind=='m' and ident not in members and ident not in privileged:
            old=before.get(key,[0,0]);new=after.get(key,[0,0])
            if (strict or old!=new) and (new[0]&(view|sensitive)):return False
    def effective(data,role_ids,member_id=None):
        bits=guild.default_role.permissions.value
        for ident in role_ids:
            role=roles.get(ident)
            if role is None:raise ValueError('Member role missing from guild cache')
            bits|=role.permissions.value
        if bits&admin:return None
        allow,deny=data.get('r:'+default,(0,0));bits=(bits&~deny)|allow
        allow=deny=0
        for ident in role_ids:
            if ident==default:continue
            a,d=data.get('r:'+ident,(0,0));allow|=a;deny|=d
        bits=(bits&~deny)|allow
        if member_id is not None:
            allow,deny=data.get('m:'+member_id,(0,0));bits=(bits&~deny)|allow
        return bits
    def new_exposure(old,new):
        if old is None or new is None:return False
        old_access=old&sensitive if old&view else 0
        new_access=new&sensitive if new&view else 0
        return bool(new_access if strict else new_access&~old_access)
    try:
        if new_exposure(effective(before,[]),effective(after,[])):return False
        for ident in roles:
            if ident==default or ident in high:continue
            if new_exposure(effective(before,[ident]),effective(after,[ident])):return False
        for ident,member in members.items():
            role_ids={str(role.id) for role in member.roles}
            if not role_ids<=roles.keys():return False
            if ident in privileged or role_ids&high:continue
            if new_exposure(effective(before,role_ids,ident),effective(after,role_ids,ident)):return False
    except ValueError:return False
    return True
