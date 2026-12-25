"""Build a conservative inventory for claimed-ticket refresh planning.

This is deliberately separate from the live executor until claim snapshot
commit, crash recovery and operation interlocks are implemented.
"""
from __future__ import annotations


def claim_targets(guild,*,creator_id,claimant_id,bot_id,staff_role_ids):
    if not guild.chunked:raise ValueError('A complete member cache is required')
    if not creator_id or not claimant_id or not bot_id:raise ValueError('Ticket principals are unavailable')
    ids={str(x) for x in staff_role_ids}
    if not ids or any(not ident.isdigit() for ident in ids):raise ValueError('Staff role configuration is invalid')
    default=str(guild.default_role.id)
    if default in ids:raise ValueError('@everyone cannot be a claim staff role')
    known={str(role.id) for role in guild.roles}
    if not ids<=known:raise ValueError('A configured staff role is missing')
    protected={f'r:{default}',f'm:{creator_id}',f'm:{claimant_id}',f'm:{bot_id}'}
    restricted={f'r:{ident}' for ident in ids}
    for member in guild.members:
        member_roles={str(role.id) for role in member.roles}
        if not member_roles<=known:raise ValueError('A member role is missing from the guild cache')
        key=f'm:{member.id}'
        if key not in protected and member_roles&ids:restricted.add(key)
    return protected,restricted


def scope_for_ticket(guild,ticket,cfg,bot_id):
    """Match the staff inventory used when a support/report ticket is claimed."""
    from cogs.tickets import sensitive_manager_roles,manager_plus_roles
    roles=cfg['roles']
    if ticket['ticket_type']=='staff_report':
        staff_ids={str(role.id) for role in sensitive_manager_roles(guild,cfg)}
    else:
        staff_ids=set(roles['staff_team_role_ids']+roles['high_staff_role_ids']+
                      roles['ticket_manager_role_ids']+roles['ticket_close_role_ids']+
                      [str(role.id) for role in manager_plus_roles(guild,cfg)])
    return claim_targets(guild,creator_id=ticket['creator_id'],claimant_id=ticket['staff_id'],
                         bot_id=bot_id,staff_role_ids=staff_ids)
