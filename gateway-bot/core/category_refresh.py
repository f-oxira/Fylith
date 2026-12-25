"""Three-way category overwrite merge primitives.

The managed baseline is captured only for new channels. Per-ticket and manual
changes relative to that baseline win. Discord offers no compare-and-swap for
channel overwrites: callers must use the ticket lock and recheck API state.
"""
from __future__ import annotations
import json
import discord


def snapshot(overwrites):
    data={}
    for target,overwrite in overwrites.items():
        if isinstance(target,discord.Role):kind='r'
        elif isinstance(target,discord.Object) and target.type is discord.Role:kind='r'
        else:kind='m'
        allow,deny=overwrite.pair()
        key=f'{kind}:{target.id}'
        if key in data:raise ValueError('Duplicate overwrite target')
        data[key]=[allow.value,deny.value]
    return data


def parse(raw):
    data=json.loads(raw) if isinstance(raw,str) else raw
    if not isinstance(data,dict):raise ValueError('Invalid overwrite snapshot')
    result={}
    for key,value in data.items():
        if not isinstance(key,str) or len(key)<3 or key[:2] not in ('r:','m:') or not key[2:].isdigit():raise ValueError('Invalid overwrite target')
        if not isinstance(value,list) or len(value)!=2 or any(type(v) is not int or v<0 for v in value) or value[0]&value[1]:raise ValueError('Invalid permission bits')
        result[key]=list(value)
    return result


def dump(data):return json.dumps(parse(data),sort_keys=True,separators=(',',':'))


def merge(previous,current,updated):
    """Propagate changed parent bits only where the channel still matches it."""
    previous,current,updated=map(parse,(previous,current,updated))
    result={}
    for key in previous.keys()|current.keys()|updated.keys():
        old_a,old_d=previous.get(key,(0,0));cur_a,cur_d=current.get(key,(0,0));new_a,new_d=updated.get(key,(0,0))
        local=(old_a^cur_a)|(old_d^cur_d)
        allow=(cur_a&local)|(new_a&~local)
        deny=(cur_d&local)|(new_d&~local)
        if allow&deny:raise ValueError('Conflicting permission result')
        if allow or deny:result[key]=[allow,deny]
    return result


def decode(guild,data):
    result={}
    for key,(allow,deny) in parse(data).items():
        kind,raw=key.split(':',1);ident=int(raw)
        if kind=='r':
            target=guild.get_role(ident)
            if target is None:raise ValueError('A role overwrite could not be resolved')
        else:
            target=guild.get_member(ident) or discord.Object(id=ident)
        result[target]=discord.PermissionOverwrite.from_pair(discord.Permissions(allow),discord.Permissions(deny))
    if len(result)>100:raise ValueError('Too many ticket permission overwrites')
    return result


def keep_targets(result,current,keys):
    result=parse(result);current=parse(current)
    for key in keys:
        if key in current:result[key]=current[key][:]
        else:result.pop(key,None)
    return result


def get_field(data,key,field):
    bit=discord.Permissions.VALID_FLAGS[field]
    allow,deny=parse(data).get(key,(0,0))
    return True if allow&bit else False if deny&bit else None


def put_field(data,key,field,value):
    if value not in (True,False,None):raise ValueError('Invalid permission value')
    data=parse(data);allow,deny=data.get(key,(0,0));bit=discord.Permissions.VALID_FLAGS[field]
    allow&=~bit;deny&=~bit
    if value is True:allow|=bit
    elif value is False:deny|=bit
    if allow or deny:data[key]=[allow,deny]
    else:data.pop(key,None)
    return data


def plan(previous,current,updated,*,protected=(),claim_snapshot=None,restrict_changed=()):
    """Merge and preserve claim restrictions; return channel map and snapshot.

    `restrict_changed` is a set of typed targets that must remain unable to
    send while claimed. Caller determines winner/high-staff policy and skips
    public or unsafe categories before using this function.
    """
    previous,current,updated=map(parse,(previous,current,updated))
    result=keep_targets(merge(previous,current,updated),current,protected)
    claimed=None
    if claim_snapshot is not None:
        claimed=json.loads(claim_snapshot) if isinstance(claim_snapshot,str) else claim_snapshot
        if not isinstance(claimed,dict):raise ValueError('Invalid claim snapshot')
        checked={}
        for ident,entry in claimed.items():
            if not isinstance(ident,str) or not ident.isdigit() or not isinstance(entry,dict):raise ValueError('Invalid claim snapshot target')
            if any(field not in entry for field in ('view_channel','send_messages','read_message_history','changed_history')):raise ValueError('Incomplete claim snapshot')
            if any(entry[field] is not None and type(entry[field]) is not bool for field in ('view_channel','send_messages','read_message_history')) or type(entry['changed_history']) is not bool:
                raise ValueError('Invalid claim snapshot value')
            checked[ident]=dict(entry)
        claimed=checked
        # A legacy snapshot is keyed only by numeric ID, so ambiguous typed
        # target IDs cannot safely be mapped back during unclaim.
        kinds={}
        for key in previous.keys()|current.keys()|updated.keys():
            kind,ident=key.split(':',1)
            if ident in kinds and kinds[ident]!=kind:raise ValueError('Ambiguous claim snapshot target')
            kinds[ident]=kind
        for key in previous.keys()|updated.keys():
            ident=key[2:]
            if ident not in claimed:continue
            before=claimed[ident]
            if any(field not in before for field in ('view_channel','send_messages','read_message_history','changed_history')):raise ValueError('Incomplete claim snapshot')
            for field in ('view_channel','send_messages','read_message_history'):
                if before[field] is get_field(previous,key,field):before[field]=get_field(updated,key,field)
    for key in restrict_changed:
        if key in protected or previous.get(key)==updated.get(key):continue
        if key not in result and key not in updated:continue
        ident=key[2:]
        if claimed is not None and ident not in claimed:
            claimed[ident]={field:get_field(result,key,field) for field in ('view_channel','send_messages','read_message_history')}
            claimed[ident]['changed_history']=False
        result=put_field(result,key,'send_messages',False)
    return result,claimed


def plan_claimed_ticket(previous,current,updated,*,protected,claim_snapshot,restricted):
    """Plan a claimed-ticket refresh only when all restrictions are known.

    The caller must derive `restricted` from the complete current staff/member
    inventory, not just the category overwrites. Newly added staff or manual
    modifications that do not match the stored claim are ambiguous and must
    defer instead of being silently overwritten. This planner is not yet used
    by the active bot; safe durable commit/recovery is still required.
    """
    current=parse(current)
    original=json.loads(claim_snapshot) if isinstance(claim_snapshot,str) else claim_snapshot
    if not isinstance(original,dict):raise ValueError('A claim snapshot is required')
    result,claimed=plan(previous,current,updated,protected=protected,claim_snapshot=original,restrict_changed=set(restricted))
    for key in set(restricted)-set(protected):
        if not isinstance(key,str) or key[:2] not in ('r:','m:') or not key[2:].isdigit():raise ValueError('Invalid restricted target')
        if key[2:] not in original or get_field(current,key,'send_messages') is not False:
            raise ValueError('Claim restriction is incomplete or was manually changed')
        if get_field(result,key,'send_messages') is not False:
            raise ValueError('Refresh would weaken a claim restriction')
    return result,claimed
