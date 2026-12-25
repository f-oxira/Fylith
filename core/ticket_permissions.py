"""Copy a private category's overwrites for new, individually accessible tickets."""
import discord


def category_ticket_overwrites(guild, category):
    # A public parent would expose every ticket. Do not quietly override it or
    # create a public channel and fix it later: refuse before the API request.
    if category.permissions_for(guild.default_role).view_channel:
        raise ValueError('The ticket category is visible to everyone. Make it private before creating tickets.')
    result = {}
    for target, overwrite in category.overwrites.items():
        # discord.py's channel-create serializer treats Object as a member even
        # when Object.type is Role. Never turn an uncached role into a member.
        if isinstance(target, discord.Object) and target.type is discord.Role:
            target = guild.get_role(target.id)
            if target is None:
                raise ValueError('Cannot resolve a category role overwrite; check the category permissions and try again.')
        result[target] = discord.PermissionOverwrite.from_pair(*overwrite.pair())
    default = result.get(guild.default_role, discord.PermissionOverwrite())
    default.view_channel = False
    result[guild.default_role] = default
    return result


def grant_ticket_access(overwrites, target, **permissions):
    # A category may already contain a Member while winner/host are represented
    # by Object: normal dict equality does not always unify these types.
    existing = next((key for key in overwrites
                     if getattr(key, 'id', None) == target.id and not isinstance(key, discord.Role)), None)
    previous = overwrites.pop(existing) if existing is not None else discord.PermissionOverwrite()
    for name, value in permissions.items():
        setattr(previous, name, value)
    overwrites[target] = previous
