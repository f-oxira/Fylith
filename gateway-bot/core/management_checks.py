"""Permission helpers scoped to events and strikes; operator is not a grant."""
from core.checks import manager_plus_roles, member_has_any_role, high_staff_plus_roles


def _without_everyone(guild, cfg):
    # Misconfiguring @everyone as a staff threshold must not authorise the server.
    safe = dict(cfg)
    safe['roles'] = dict(cfg['roles'])
    for key in ('manager_role_ids','high_staff_role_ids','staff_team_role_ids'):
        safe['roles'][key] = [rid for rid in cfg['roles'].get(key, []) if str(rid) != str(guild.default_role.id)]
    return safe


def manager(member, cfg):
    guild = member.guild
    if member.id == guild.owner_id or member.guild_permissions.administrator:
        return True
    safe = _without_everyone(guild, cfg)
    return member_has_any_role(member, (str(r.id) for r in manager_plus_roles(guild, safe)))


def target_is_staff(member, cfg):
    safe = _without_everyone(member.guild, cfg)
    ids = list(safe['roles']['staff_team_role_ids'])
    ids += [str(r.id) for r in high_staff_plus_roles(member.guild, safe)]
    return member_has_any_role(member, ids)


def can_target(actor, target):
    guild = actor.guild
    if target.guild.id != guild.id or target.id == actor.id or target.bot or target.id == guild.owner_id:
        return False
    if actor.id == guild.owner_id:
        return True
    # Equal roles also fail closed. Discord's role comparison breaks equal positions by ID.
    return actor.top_role > target.top_role


def can_read_history(guild, channel):
    """Empty history cannot prove absence without effective channel permissions."""
    if guild.me is None:
        return False
    try:
        perms = channel.permissions_for(guild.me)
        return bool(perms.view_channel and perms.read_message_history)
    except (AttributeError, TypeError):
        return False
