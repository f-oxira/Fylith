"""Effective View Channel check for a proposed sensitive-ticket overwrite map.

Channel overwrites apply everyone, the union of member role overwrites, then
member overwrites, in Discord's order. A complete member cache is required;
administrators and the server owner inherently bypass channel restrictions.
"""
from __future__ import annotations
import discord
from core.category_refresh import parse


def private_report_map(guild,data,*,creator_id,manager_roles):
    if not guild.chunked or guild.me is None:return False
    data=parse(data)
    managers={str(role.id) for role in manager_roles}
    default=str(guild.default_role.id)
    if not managers or default in managers:return False
    known_roles={str(role.id):role for role in guild.roles}
    known_members={str(member.id):member for member in guild.members}
    allowed_members={str(creator_id),str(guild.me.id),str(guild.owner_id)}
    for key,(allow,deny) in data.items():
        kind,ident=key.split(':',1)
        if kind=='r' and ident not in known_roles:return False
        # An unresolved member allow could leak to that account after it joins.
        if kind=='m' and ident not in known_members and ident not in allowed_members:
            if allow & discord.Permissions.VALID_FLAGS['view_channel']:return False
    view=discord.Permissions.VALID_FLAGS['view_channel']
    admin=discord.Permissions.VALID_FLAGS['administrator']
    def apply(bits,pair):
        allow,deny=pair
        return (bits & ~deny) | allow
    def effective(role_ids,member_id=None):
        bits=guild.default_role.permissions.value
        for ident in role_ids:
            role=known_roles.get(ident)
            if role is None:raise ValueError('Member role is missing from the guild cache')
            bits|=role.permissions.value
        if bits&admin:return None
        bits=apply(bits,data.get('r:'+default,(0,0)))
        role_allow=role_deny=0
        for ident in role_ids:
            if ident==default:continue
            allow,deny=data.get('r:'+ident,(0,0))
            role_allow|=allow;role_deny|=deny
        bits=apply(bits,(role_allow,role_deny))
        if member_id is not None:bits=apply(bits,data.get('m:'+member_id,(0,0)))
        return bool(bits&view)
    try:
        if effective([]):return False
        for ident,role in known_roles.items():
            if ident==default or ident in managers:continue
            if effective([ident]):return False
        for ident,member in known_members.items():
            if ident in allowed_members:continue
            roles={str(role.id) for role in member.roles}
            if roles&managers:continue
            if effective(roles,ident):return False
    except ValueError:return False
    return True
