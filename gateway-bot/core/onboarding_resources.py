"""Deterministic, bounded messages for full-length onboarding sections."""
import hashlib

SECTIONS=(('welcome','Welcome'),('guide','Staff Guide'),('rules','Staff Rules'),('training','Training'),('responsibilities','Responsibilities'),('support','Help & Support'))
CHUNK_SIZE=1600
MAX_SECTION_LENGTH=20000


def utf16_length(text):
    return len(text.encode('utf-16-le'))//2


def chunks_by_units(text,limit):
    chunks=[];start=0;size=0
    for index,char in enumerate(text):
        units=2 if ord(char)>0xffff else 1
        if size+units>limit:
            chunks.append(text[start:index]);start=index;size=0
        size+=units
    if start<len(text):chunks.append(text[start:])
    return chunks


def marker(gid,uid,section,part):
    return f'SO-RESOURCE:{gid}:{uid}:{section}:{part}'


def digest(content):
    return hashlib.sha256(content.encode('utf-8')).hexdigest()


def parts_for(config,gid,uid):
    result={}
    for key,title in SECTIONS:
        text=config[key] or ''
        if utf16_length(text)>MAX_SECTION_LENGTH:raise ValueError(f'{title} exceeds the 20,000 character limit')
        if utf16_length(text)<=900:continue
        chunks=chunks_by_units(text,CHUNK_SIZE)
        for index,chunk in enumerate(chunks):
            content=f'**{title} — part {index+1}/{len(chunks)}**\n{chunk}\n\n-# {marker(gid,uid,key,index)}'
            if utf16_length(content)>2000:raise ValueError('Resource message exceeds Discord’s content limit')
            result[(key,index)]=content
    return result


def superseded(gid,uid,section,part):
    return f'This resource part has been superseded.\n\n-# {marker(gid,uid,section,part)}'
