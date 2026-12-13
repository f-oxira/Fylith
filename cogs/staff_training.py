"""Private staff training panel backed by the onboarding configuration."""
import discord
from discord import ui
from core.interaction_errors import SafeView
from core.staff_onboarding import choose_staff_role,resource_embed


async def training_context(bot,interaction,*,require_complete=True):
    guild=interaction.guild;member=interaction.user
    if not guild or not isinstance(member,discord.Member):return None,None,'Server members only.'
    gid,uid=str(guild.id),str(member.id)
    row=await bot.db.fetchone('SELECT * FROM staff_onboarding_members WHERE guild_id=? AND user_id=?',(gid,uid))
    if not row:return None,None,'No onboarding record. Ask a manager to start onboarding.'
    configs=await bot.db.fetchall('SELECT * FROM staff_onboarding_roles WHERE guild_id=?',(gid,))
    current=choose_staff_role(member,configs)
    if not current or current['role_id']!=row['role_id'] or row['status']=='removed':return None,None,'Your current staff role is not verified; ask a manager to review it.'
    if require_complete and (row['status']!='completed' or row['notebook_state']!='ready' or row['resources_state']!='sent'):
        return row,current,'Onboarding is not complete. Use /staff progress or ask a manager.'
    return row,current,None


class ResourcePages(SafeView):
    def __init__(self,bot,uid,section,page=0):
        super().__init__(timeout=180);self.bot,self.uid,self.section,self.page=bot,str(uid),section,page

    async def display(self,interaction,delta):
        if str(interaction.user.id)!=self.uid:return await interaction.response.send_message('This resource belongs to another member.',ephemeral=True)
        _,config,error=await training_context(self.bot,interaction)
        if error:return await interaction.response.send_message(error,ephemeral=True)
        embed,pages=resource_page(config,self.section,self.page+delta)
        self.page=max(0,min(self.page+delta,pages-1))
        await interaction.response.edit_message(embed=embed,view=self,allowed_mentions=discord.AllowedMentions.none())

    @ui.button(label='Previous',style=discord.ButtonStyle.secondary)
    async def previous(self,interaction,button):await self.display(interaction,-1)

    @ui.button(label='Next',style=discord.ButtonStyle.primary)
    async def next(self,interaction,button):await self.display(interaction,1)


def resource_page(config,section,page):
    from core.onboarding_resources import chunks_by_units
    text=config[section] or 'Not configured.'
    chunks=chunks_by_units(text,3500) or ['Not configured.']
    page=max(0,min(page,len(chunks)-1))
    embed=discord.Embed(title=section.title(),description=chunks[page],color=0x5865f2)
    embed.set_footer(text=f'Page {page+1}/{len(chunks)}')
    return embed,len(chunks)


async def show_section(bot,interaction,config,section):
    embed,_=resource_page(config,section,0)
    await interaction.response.send_message(embed=embed,view=ResourcePages(bot,interaction.user.id,section),ephemeral=True,allowed_mentions=discord.AllowedMentions.none())


class TrainingView(SafeView):
    def __init__(self,bot,gid,uid,notebook_id):
        super().__init__(timeout=180)
        self.bot,self.uid=bot,str(uid)
        for key,label in [('guide','Staff Guide'),('rules','Staff Rules'),('training','Training Materials')]:
            button=ui.Button(label=label,style=discord.ButtonStyle.secondary)
            async def callback(interaction,section=key):await self.show(interaction,section)
            button.callback=callback;self.add_item(button)
        if notebook_id:self.add_item(ui.Button(label='My Notebook',style=discord.ButtonStyle.link,url=f'https://discord.com/channels/{gid}/{notebook_id}'))

    async def show(self,interaction,section):
        if str(interaction.user.id)!=self.uid:return await interaction.response.send_message('This training panel belongs to another member.',ephemeral=True)
        _,config,error=await training_context(self.bot,interaction)
        if error:return await interaction.response.send_message(error,ephemeral=True)
        await show_section(self.bot,interaction,config,section)


async def show_staff_resource(bot,interaction,kind):
    row,config,error=await training_context(bot,interaction,require_complete=(kind!='progress'))
    if error:return await interaction.response.send_message(error,ephemeral=True)
    if kind=='progress':
        return await interaction.response.send_message(f"Onboarding status: **{row['status']}** · notebook: {row['notebook_state']} · resources: {row['resources_state']}."+(' Ask a manager to review a pending issue.' if row['last_error'] else ''),ephemeral=True)
    if kind=='notebook':
        if not row['notebook_id']:return await interaction.response.send_message('Your notebook is unavailable. Ask a manager to review it.',ephemeral=True)
        return await interaction.response.send_message(f"Your private notebook: <#{row['notebook_id']}>. Discord channel permissions still apply.",ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
    if kind in ('guide','rules'):
        return await show_section(bot,interaction,config,kind)
    view=TrainingView(bot,interaction.guild.id,interaction.user.id,row['notebook_id'])
    await interaction.response.send_message(embed=resource_embed(config),view=view,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
