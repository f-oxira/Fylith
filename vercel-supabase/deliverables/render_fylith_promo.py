from __future__ import annotations
import re
import subprocess
from array import array
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont, ImageFilter
import imageio_ffmpeg
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "deliverables"
CACHE = ROOT / ".cache" / "fylith-promo"
SITE = ROOT / ".cache" / "FyLith.Page"
BANNER = ROOT / "assets" / "fylith-banner.png"
LOGO = ROOT / "assets" / "fylith-logo.png"
YT_AUDIO = OUT / "fylith-youtube-narration.mp3"
TT_AUDIO = OUT / "fylith-tiktok-narration.mp3"
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
CACHE.mkdir(parents=True, exist_ok=True)

PLUM = "#160c24"
PANEL = "#1d1130"
PANEL2 = "#241640"
PINK = "#d889c8"
PINK_LINK = "#edaee0"
GOLD = "#e9c76b"
TEXT = "#f4eef8"
MUTED = "#cbbcdc"
DIM = "#a996bf"
RULE = "#543752"
WHITE = "#ffffff"


def prepare_font(src: Path, out: Path, weight: int) -> Path:
    if out.exists():
        return out
    font = TTFont(str(src))
    if "fvar" in font:
        axes = {a.axisTag: weight for a in font["fvar"].axes if a.axisTag == "wght"}
        if axes:
            font = instantiateVariableFont(font, axes, inplace=False)
    font.flavor = None
    font.save(str(out))
    return out


SERIF = prepare_font(SITE / "assets/fonts/source-serif-4-latin-wght-normal.woff2", CACHE / "serif-semibold.ttf", 600)
SANS = prepare_font(SITE / "assets/fonts/ibm-plex-sans-latin-wght-normal.woff2", CACHE / "sans-regular.ttf", 400)
SANS_BOLD = prepare_font(SITE / "assets/fonts/ibm-plex-sans-latin-wght-normal.woff2", CACHE / "sans-semibold.ttf", 600)
MONO = prepare_font(SITE / "assets/fonts/ibm-plex-mono-latin-400-normal.woff2", CACHE / "mono.ttf", 400)


def font(path: Path, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(path), size=size)


def text_width(draw, text, f):
    return draw.textbbox((0, 0), text, font=f)[2]


def wrap(draw, text: str, f, max_width: int):
    result=[]
    for paragraph in text.split("\n"):
        if not paragraph:
            result.append("")
            continue
        line=""
        for word in paragraph.split():
            candidate=(line+" "+word).strip()
            if line and text_width(draw,candidate,f)>max_width:
                result.append(line);line=word
            else:line=candidate
        if line:result.append(line)
    return result


def draw_wrapped(draw, xy, text, f, fill, max_width, line_gap=1.23, max_lines=None):
    x,y=xy
    lines=wrap(draw,text,f,max_width)
    if max_lines and len(lines)>max_lines:
        lines=lines[:max_lines]
        while lines[-1] and text_width(draw,lines[-1]+"…",f)>max_width:
            lines[-1]=lines[-1][:-1]
        lines[-1]=lines[-1].rstrip()+"…"
    h=draw.textbbox((0,0),"Ag",font=f)[3]
    for line in lines:
        if line:draw.text((x,y),line,font=f,fill=fill)
        y+=int(h*line_gap)
    return y, len(lines)


def rounded(draw, box, radius, fill, outline=None, width=1):
    draw.rounded_rectangle(box,radius=radius,fill=fill,outline=outline,width=width)


def image_cover(img: Image.Image, box):
    x,y,w,h=box
    img=img.convert("RGB")
    scale=max(w/img.width,h/img.height)
    nw,nh=int(img.width*scale),int(img.height*scale)
    img=img.resize((nw,nh),Image.Resampling.LANCZOS)
    left=(nw-w)//2;top=(nh-h)//2
    return img.crop((left,top,left+w,top+h))

BANNER_IMG=Image.open(BANNER).convert("RGB")
LOGO_IMG=Image.open(LOGO).convert("RGB")


def draw_teasers(draw, x, y, width, landscape):
    """Show the site's real capability groups in a compact, readable strip."""
    draw.line((x,y,x+width,y),fill=RULE,width=2)
    if landscape:
        items=[("SUPPORT","Tickets and request forms"),("STAFF","Applications and onboarding"),("COMMUNITY","Events and suggestions")]
        gap=32;col=(width-2*gap)//3
        for i,(head,body) in enumerate(items):
            xx=x+i*(col+gap)
            draw.text((xx,y+17),head,font=font(MONO,16),fill=PINK)
            draw_wrapped(draw,(xx,y+44),body,font(SANS_BOLD,20),TEXT,col,1.2,2)
    else:
        items=[("SUPPORT","Tickets and request forms"),("STAFF","Applications and onboarding"),("COMMUNITY","Events and suggestions")]
        yy=y+8
        card_h=58;gap=8
        for head,body in items:
            rounded(draw,(x,yy,x+width,yy+card_h),7,PANEL2,outline=RULE,width=1)
            draw.text((x+16,yy+8),head,font=font(MONO,14),fill=PINK)
            draw_wrapped(draw,(x+16,yy+29),body,font(SANS_BOLD,17),TEXT,width-32,1.1,1)
            yy+=card_h+gap


def base_canvas(size, landscape):
    w,h=size
    im=Image.new("RGB",size,PLUM)
    if not landscape:
        # Brand texture fills the TikTok UI-safe lower area without placing key text under app controls.
        safe_top=1390
        lower=image_cover(BANNER_IMG,(0,safe_top,w,h-safe_top))
        lower=Image.blend(lower,Image.new("RGB",lower.size,PLUM),0.86)
        im.paste(lower,(0,safe_top))
    d=ImageDraw.Draw(im)
    # A very restrained plum vignette, keeping the actual site’s flat palette.
    d.rectangle((0,0,w,14),fill=PINK)
    d.rectangle((0,h-9,w,h),fill=PANEL)
    return im


def draw_browser(im, landscape, page_label):
    d=ImageDraw.Draw(im)
    W,H=im.size
    if landscape:
        x,y,bw,bh=76,48,W-152,H-170
        chrome=43
        header_h=104
        radius=12
    else:
        # Keep all important mobile UI above TikTok's lower controls and clear of the right action rail.
        x,y,bw,bh=40,110,W-230,H-820
        chrome=52
        header_h=132
        radius=13
    rounded(d,(x,y,x+bw,y+bh),radius,PANEL,outline=RULE,width=2)
    # Neutral browser chrome: show the site itself, but no URL or address.
    d.rectangle((x+2,y+2,x+bw-2,y+chrome),fill="#120b1c")
    dot_r=6 if landscape else 7
    for j,c in enumerate((PINK,"#bd9bd5",GOLD)):
        cx=x+(22 if landscape else 28)+j*(19 if landscape else 23)
        cy=y+chrome//2
        d.ellipse((cx-dot_r,cy-dot_r,cx+dot_r,cy+dot_r),fill=c)
    # Site masthead: wordmark, pronunciation and real navigation labels.
    hy=y+chrome
    d.rectangle((x+2,hy,x+bw-2,hy+header_h),fill=PLUM)
    logo_size=67 if landscape else 88
    lx=x+29;ly=hy+(header_h-logo_size)//2
    im.paste(LOGO_IMG.resize((logo_size,logo_size),Image.Resampling.LANCZOS),(lx,ly))
    title_f=font(SERIF,40 if landscape else 48)
    d.text((lx+logo_size+17,hy+22 if landscape else hy+20),"FyLith",font=title_f,fill=TEXT)
    pron_f=font(MONO,12 if landscape else 14)
    d.text((lx+logo_size+20,hy+(67 if landscape else 78)),"FIE-LITH",font=pron_f,fill=PINK)
    if landscape:
        nav="Home   Why FyLith   Capabilities   How it works   Privacy   Compare   FAQ"
        navf=font(SANS,18)
        navw=text_width(d,nav,navf)
        if navw>bw-logo_size-410:
            navf=font(SANS,15)
        navw=text_width(d,nav,navf)
        d.text((x+bw-35-navw,hy+43),nav,font=navf,fill=MUTED)
    else:
        nav="HOME   ·   CAPABILITIES   ·   PRIVACY   ·   COMPARE   ·   FAQ"
        navf=font(MONO,14)
        maxw=bw-56
        d.text((x+29,hy+header_h-31),nav,font=navf,fill=MUTED)
    d.line((x+26,hy+header_h,x+bw-26,hy+header_h),fill=RULE,width=2)
    return (x+36,hy+header_h+34,bw-72, y+bh-(hy+header_h+45))


def draw_home(im, landscape):
    d=ImageDraw.Draw(im);W,H=im.size
    cx,cy,cw,ch=draw_browser(im,landscape,"Home")
    if landscape:
        title=font(SERIF,72);body=font(SANS,25);button=font(SANS_BOLD,19)
        tx,ty=cx+72,cy+32
        maxw=int(cw*.50)
        y,_=draw_wrapped(d,(tx,ty),"Staff operations, thoughtfully brought together.",title,TEXT,maxw,1.10,3)
        y+=18
        y,_=draw_wrapped(d,(tx,y),"A Discord bot for support, staff workflows and community management. Each server configures the tools it needs, with clear permission boundaries.",body,MUTED,maxw,1.36,4)
        by=y+28
        rounded(d,(tx,by,tx+205,by+54),6,GOLD)
        d.text((tx+22,by+14),"Explore features",font=button,fill=PLUM)
        bx=cx+int(cw*.63);byimg=cy+50;bw=int(cw*.34);bh=int(bw*9/16)
        im.paste(image_cover(BANNER_IMG,(0,0,bw,bh)),(bx,byimg))
        d.rectangle((bx,byimg,bx+bw,byimg+bh),outline=RULE,width=2)
        draw_teasers(d,cx+72,cy+ch-148,cw-144,True)
    else:
        title=font(SERIF,51);body=font(SANS,22)
        tx=cx+24;ty=cy+20;maxw=cw-48
        y,_=draw_wrapped(d,(tx,ty),"Staff workflows, all together.",title,TEXT,maxw,1.06,2)
        y+=8
        y,_=draw_wrapped(d,(tx,y),"Support, staff workflows, and community tools—all in Discord.",body,MUTED,maxw,1.25,2)
        bw=min(cw-80,730);bh=int(bw*9/16);bx=cx+(cw-bw)//2;byimg=y+14
        if byimg+bh>cy+ch-206:
            bh=max(170,cy+ch-byimg-212);bw=int(bh*16/9);bx=cx+(cw-bw)//2
        im.paste(image_cover(BANNER_IMG,(0,0,bw,bh)),(bx,byimg))
        d.rectangle((bx,byimg,bx+bw,byimg+bh),outline=RULE,width=2)
        draw_teasers(d,cx+18,byimg+bh+12,cw-36,False)
    return im


def draw_content_scene(im, landscape, label, heading, lead, rows, kicker=None, show_banner=False):
    d=ImageDraw.Draw(im);W,H=im.size
    cx,cy,cw,ch=draw_browser(im,landscape,label)
    if landscape:
        left=cx+112; maxw=cw-224; title_size=68; lead_size=25; row_title=31; row_body=21
        y=cy+28
    else:
        left=cx+30;maxw=cw-60;title_size=60;lead_size=27;row_title=31;row_body=22
        y=cy+28
    if kicker:
        kf=font(MONO,16 if landscape else 17)
        d.text((left,y),kicker.upper(),font=kf,fill=GOLD);y+=36
    title=font(SERIF,title_size)
    y,_=draw_wrapped(d,(left,y),heading,title,TEXT,maxw,1.12,2)
    y+=16
    leadfont=font(SANS,lead_size)
    y,_=draw_wrapped(d,(left,y),lead,leadfont,MUTED,maxw,1.35,3)
    y+=24
    titlef=font(SANS_BOLD,row_title);bodyf=font(SANS,row_body)
    avail=cy+ch-28-y
    each=max(88,min(138,int(avail/max(1,len(rows))))) if landscape else max(160,min(210,int(avail/max(1,len(rows)))))
    for n,(rowhead,rowbody) in enumerate(rows,1):
        if y+each>cy+ch-14 and n>1:break
        d.line((left,y,left+maxw,y),fill=RULE,width=2)
        y+=15
        numfont=font(MONO,18 if landscape else 19)
        d.text((left,y),f"{n:02d}",font=numfont,fill=PINK)
        hx=left+(45 if landscape else 48)
        d.text((hx,y-1),rowhead,font=titlef,fill=TEXT)
        y2,_=draw_wrapped(d,(hx,y+38),rowbody,bodyf,MUTED,maxw-(hx-left),1.26,2)
        y=max(y+each,y2+10)
    if show_banner and not landscape:
        remain=cy+ch-66-y
        bw=min(maxw,int(remain*16/9))
        if bw>=480:
            bh=int(bw*9/16);bx=left+(maxw-bw)//2;by=min(y+22,cy+ch-bh-24)
            im.paste(image_cover(BANNER_IMG,(0,0,bw,bh)),(bx,by))
            d.rectangle((bx,by,bx+bw,by+bh),outline=RULE,width=2)
    return im


def draw_demo_panel(draw, box, demo, landscape):
    x,y,w,h=box
    rounded(draw,(x,y,x+w,y+h),8,PANEL2,outline=RULE,width=2)
    pad=24 if landscape else 30
    top_size=14 if landscape else 17
    title_size=30 if landscape else 38
    body_size=18 if landscape else 23
    row_head_size=18 if landscape else 23
    row_body_size=15 if landscape else 19
    draw.text((x+pad,y+17),demo.get("eyebrow","FYLITH WORKFLOW").upper(),font=font(MONO,top_size),fill=PINK)
    title_y=y+46
    draw_wrapped(draw,(x+pad,title_y),demo["panel_title"],font(SERIF,title_size),TEXT,w-2*pad,1.12,2)
    body_y=title_y+(title_size*2 if len(wrap(draw,demo["panel_title"],font(SERIF,title_size),w-2*pad))>1 else title_size)+8
    body_y,_=draw_wrapped(draw,(x+pad,body_y),demo.get("panel_body",""),font(SANS,body_size),MUTED,w-2*pad,1.25,3)
    body_y+=14
    rows=demo.get("panel_rows",[])
    if landscape:
        row_h=max(58,(h-(body_y-y)-115)//max(1,len(rows)))
    else:
        row_h=max(82,(h-(body_y-y)-145)//max(1,len(rows)))
    headf=font(SANS_BOLD,row_head_size);bodyf=font(SANS,row_body_size)
    for idx,row in enumerate(rows):
        ry=body_y+idx*row_h
        if ry+row_h>y+h-82:break
        draw.line((x+pad,ry,x+w-pad,ry),fill=RULE,width=1)
        hx=x+pad+23
        body_lines=wrap(draw,row[1],bodyf,w-(hx-x)-pad)
        line_h=draw.textbbox((0,0),"Ag",font=bodyf)[3]
        block_h=draw.textbbox((0,0),row[0],font=headf)[3]+8+min(2,len(body_lines))*int(line_h*1.2)
        text_y=ry+max(8,(row_h-block_h)//2)
        dot_x=x+pad+5;dot_y=text_y+row_head_size//2
        if idx+1<len(rows):
            next_y=body_y+(idx+1)*row_h+row_h//2
            draw.line((dot_x+5,dot_y+7,dot_x+5,next_y),fill=RULE,width=2)
        draw.ellipse((dot_x,dot_y-6,dot_x+11,dot_y+5),fill=GOLD if idx==0 else PINK)
        draw.text((hx,text_y),row[0],font=headf,fill=TEXT)
        draw_wrapped(draw,(hx,text_y+draw.textbbox((0,0),row[0],font=headf)[3]+8),row[1],bodyf,MUTED,w-(hx-x)-pad,1.2,2)
    if demo.get("button"):
        by=y+h-67
        rounded(draw,(x+pad,by,x+w-pad,by+43),5,GOLD)
        bf=font(SANS_BOLD,16 if landscape else 19)
        tw=text_width(draw,demo["button"],bf)
        draw.text((x+(w-tw)//2,by+10),demo["button"],font=bf,fill=PLUM)
    elif demo.get("footer"):
        ff=font(MONO,12 if landscape else 15)
        draw.text((x+pad,y+h-37),demo["footer"].upper(),font=ff,fill=GOLD)


def draw_demo_scene(im, landscape, label, heading, lead, demo):
    d=ImageDraw.Draw(im);cx,cy,cw,ch=draw_browser(im,landscape,label)
    if landscape:
        lx=cx+38;maxw=int(cw*.43)
        d.text((lx,cy+31),label.upper(),font=font(MONO,16),fill=GOLD)
        title_size=60;lead_size=24
        ty=cy+72
        ty,_=draw_wrapped(d,(lx,ty),heading,font(SERIF,title_size),TEXT,maxw,1.1,3)
        ty+=18
        ty,_=draw_wrapped(d,(lx,ty),lead,font(SANS,lead_size),MUTED,maxw,1.35,5)
        # Add a compact visual flow so the left half of the landscape page is useful, not empty.
        steps=demo.get("steps",[])
        if steps:
            sy=cy+ch-132;sh=112
            rounded(d,(lx,sy,lx+maxw,sy+sh),7,PANEL,outline=RULE,width=1)
            d.text((lx+15,sy+12),"AT A GLANCE",font=font(MONO,14),fill=GOLD)
            gap=9;inner_x=lx+15;inner_w=maxw-30
            card_w=(inner_w-gap*(len(steps)-1))//len(steps)
            for idx,step in enumerate(steps):
                sx=inner_x+idx*(card_w+gap)
                rounded(d,(sx,sy+39,sx+card_w,sy+sh-10),5,PANEL2)
                draw_wrapped(d,(sx+9,sy+54),step,font(SANS_BOLD,16),TEXT,card_w-18,1.1,2)
        px=cx+int(cw*.51);py=cy+19;pw=cw-int(cw*.54)-20;ph=ch-38
    else:
        lx=cx+30;maxw=cw-60
        d.text((lx,cy+20),label.upper(),font=font(MONO,17),fill=GOLD)
        title_size=55;lead_size=25
        ty=cy+54
        ty,_=draw_wrapped(d,(lx,ty),heading,font(SERIF,title_size),TEXT,maxw,1.1,2)
        ty+=12
        ty,_=draw_wrapped(d,(lx,ty),lead,font(SANS,lead_size),MUTED,maxw,1.28,3)
        py=ty+19;px=cx+15;pw=cw-30;ph=cy+ch-20-py
        # Let the workflow card use the available page height instead of leaving a large blank tail.
    draw_demo_panel(d,(px,py,pw,ph),demo,landscape)
    return im


def draw_closing(im, landscape):
    d=ImageDraw.Draw(im);W,H=im.size
    if landscape:
        banner_h=500;banner_w=890
        im.paste(image_cover(BANNER_IMG,(0,0,banner_w,banner_h)),((W-banner_w)//2,80))
        logo_size=130;lx=(W-logo_size)//2;ly=600
        im.paste(LOGO_IMG.resize((logo_size,logo_size),Image.Resampling.LANCZOS),(lx,ly))
        d.text((W//2,755),"FyLith",font=font(SERIF,58),fill=TEXT,anchor="mt")
        d.text((W//2,825),"Staff operations, thoughtfully brought together.",font=font(SANS_BOLD,28),fill=PINK,anchor="mt")
    else:
        banner_w=730;banner_h=int(banner_w*9/16)
        im.paste(image_cover(BANNER_IMG,(0,0,banner_w,banner_h)),((W-banner_w)//2,245))
        logo_size=125;lx=(W-logo_size)//2;ly=700
        im.paste(LOGO_IMG.resize((logo_size,logo_size),Image.Resampling.LANCZOS),(lx,ly))
        d.text((W//2,850),"FyLith",font=font(SERIF,58),fill=TEXT,anchor="mt")
        draw_wrapped(d,(160,950),"Staff operations, thoughtfully brought together.",font(SANS_BOLD,29),PINK,W-320,1.2,3)
    return im


def add_caption(im, text, landscape):
    d=ImageDraw.Draw(im);W,H=im.size
    if landscape:
        x,y,w,h=76,H-123,W-152,96
        size=27
    else:
        # Place subtitles above the lower interface/caption stack and inside the centered safe area.
        x,y,w,h=65,1260,820,116
        size=28
    rounded(d,(x,y,x+w,y+h),7,PANEL2,outline=RULE,width=1)
    d.rectangle((x,y+3,x+5,y+h-3),fill=PINK)
    f=font(SANS_BOLD,size)
    lines=wrap(d,text,f,w-48)
    line_h=d.textbbox((0,0),"Ag",font=f)[3]+5
    total=line_h*len(lines)
    yy=y+(h-total)//2-2
    for line in lines[:3]:
        d.text((x+24,yy),line,font=f,fill=TEXT);yy+=line_h
    return im


def render_set(name, landscape, scenes):
    size=(1920,1080) if landscape else (1080,1920)
    paths=[]
    W,H=size
    zoom=1.10 if landscape else 1.05
    for i,scene in enumerate(scenes):
        im=base_canvas(size,landscape)
        if scene.get("kind")=="home":
            im=draw_home(im,landscape)
        elif scene.get("kind")=="closing":
            im=draw_closing(im,landscape)
        elif scene.get("demo"):
            im=draw_demo_scene(im,landscape,scene["label"],scene["heading"],scene["lead"],scene["demo"])
        else:
            im=draw_content_scene(im,landscape,scene["label"],scene["heading"],scene["lead"],scene["rows"],scene.get("kicker"),scene.get("show_banner",False))
        # Two matching compositions per narration line create a cut every ~2–4 seconds.
        close=im.resize((int(W*zoom),int(H*zoom)),Image.Resampling.LANCZOS)
        left=(close.width-W)//2;top=(close.height-H)//2
        variants=(im,close.crop((left,top,left+W,top+H)))
        for variant,frame in enumerate(variants,1):
            frame=add_caption(frame,scene["caption"],landscape)
            p=CACHE/f"{name}-{i+1:02}-{variant}.jpg"
            frame.save(p,"JPEG",quality=94,optimize=True,subsampling=0)
            paths.append(p)
    return paths


def duration_of(path: Path) -> float:
    p=subprocess.run([FFMPEG,"-hide_banner","-i",str(path)],capture_output=True,text=True)
    line=next((line for line in p.stderr.splitlines() if "Duration:" in line),None)
    if not line:raise RuntimeError(f"Could not read audio duration: {path}")
    value=re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)",line)
    if not value:raise RuntimeError(line)
    h,m,s=map(float,value.groups())
    return h*3600+m*60+s


def prepare_voice_clip(name: str, index: int, source: Path, tempo: float) -> Path:
    """Trim only edge silence, preserving pauses inside the spoken line, then apply the cut's tempo."""
    raw=subprocess.check_output([FFMPEG,"-hide_banner","-loglevel","error","-i",str(source),
                                 "-f","s16le","-acodec","pcm_s16le","-ac","1","-ar","48000","-"])
    samples=array("h");samples.frombytes(raw)
    frame=960;levels=[]
    for start in range(0,len(samples)-frame,frame):
        chunk=samples[start:start+frame]
        levels.append((sum(sample*sample for sample in chunk)/frame)**0.5)
    active=[i for i,level in enumerate(levels) if level>160]
    if not active:
        raise RuntimeError(f"No speech detected in {source}")
    duration=len(samples)/48000
    trim_start=max(0.0,active[0]*0.02-0.06)
    trim_end=min(duration,(active[-1]+1)*0.02+0.06)
    output=CACHE/f"{name}-voice-{index+1:02}.wav"
    filters=f"atrim=start={trim_start:.3f}:end={trim_end:.3f},asetpts=PTS-STARTPTS"
    if abs(tempo-1.0)>0.001:
        filters+=f",atempo={tempo:.3f}"
    filters+=",aresample=48000"
    subprocess.run([FFMPEG,"-y","-hide_banner","-loglevel","error","-i",str(source),"-af",filters,
                    "-ac","1","-ar","48000","-c:a","pcm_s16le",str(output)],check=True)
    return output


def make_video(name: str, scenes, landscape: bool, output: Path, tempo: float = 1.0):
    """Pair each short voice clip with its matching scene, then cut to a closer view mid-line."""
    paths=render_set(name,landscape,scenes)
    sources=[OUT/scene["audio"] for scene in scenes]
    audios=[prepare_voice_clip(name,i,source,tempo) for i,source in enumerate(sources)]
    durations=[duration_of(path) for path in audios]
    shot_durations=[dur/2 for dur in durations for _ in range(2)]
    total=sum(durations)
    args=[FFMPEG,"-y","-hide_banner","-loglevel","warning"]
    for p,dur in zip(paths,shot_durations):
        args += ["-loop","1","-framerate","30","-t",f"{dur:.4f}","-i",str(p)]
    for audio in audios:
        args += ["-i",str(audio)]
    vf=[]
    for i,dur in enumerate(shot_durations):
        w,h=(1920,1080) if landscape else (1080,1920)
        vf.append(f"[{i}:v]scale={w}:{h}:flags=lanczos,zoompan=z='min(zoom+0.00018,1.025)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s={w}x{h}:fps=30,trim=duration={dur:.4f},setpts=PTS-STARTPTS,format=yuv420p[v{i}]")
    vconcat="".join(f"[v{i}]" for i in range(len(paths)))
    vf.append(f"{vconcat}concat=n={len(paths)}:v=1:a=0,fade=t=in:st=0:d=0.18,fade=t=out:st={max(0,total-0.28):.3f}:d=0.25[vout]")
    audio_labels=[]
    for i,(audio,dur) in enumerate(zip(audios,durations)):
        source_index=len(paths)+i
        vf.append(f"[{source_index}:a]aresample=48000,asetpts=PTS-STARTPTS,atrim=duration={dur:.4f}[a{i}]")
        audio_labels.append(f"[a{i}]")
    vf.append(f"{''.join(audio_labels)}concat=n={len(audios)}:v=0:a=1,afade=t=in:st=0:d=0.12,afade=t=out:st={max(0,total-0.25):.3f}:d=0.25,loudnorm=I=-16:LRA=11:TP=-1.5[aout]")
    args += ["-filter_complex",";".join(vf),"-map","[vout]","-map","[aout]",
             "-t",f"{total:.3f}","-r","30","-c:v","libx264","-preset","veryfast","-crf","20",
             "-pix_fmt","yuv420p","-c:a","aac","-b:a","192k","-movflags","+faststart",str(output)]
    subprocess.run(args,check=True)
    print(f"{output} | {output.stat().st_size} bytes | {total:.2f}s | {w}x{h} | {len(paths)} timed shots / {len(scenes)} voice lines")


YT_SCENES=[
 {"kind":"home","audio":"fylith-youtube-01.mp3","caption":"Support requests, staff applications, event planning—your team is juggling a lot. Here's a clearer flow."},
 {"label":"Support","heading":"Give members a clear place to ask for help.","lead":"Tickets give staff a clear start—and a way to keep up with the request.","audio":"fylith-youtube-02.mp3","demo":{"eyebrow":"SUPPORT WORKFLOW","panel_title":"A request your team can pick up","panel_body":"Collect the starting details, then keep the next step connected.","panel_rows":[("Member request","A clear place to begin."),("Staff follow-up","Keep the request moving.")],"steps":["ASK","REVIEW","FOLLOW UP"],"button":"Open a ticket"},"caption":"Give members a clear place to ask for help, then let staff follow the request through."},
 {"label":"Staff","heading":"Bring new teammates in with a clearer flow.","lead":"Applications and onboarding resources help staff guide the next steps.","audio":"fylith-youtube-03.mp3","demo":{"eyebrow":"STAFF WORKFLOWS","panel_title":"From application to onboarding","panel_body":"Set up the resources and review destinations that fit your server.","panel_rows":[("Applications","A structured first step."),("Private review","Configured resources for reviewers."),("Onboarding","Guides and manager resources.")],"steps":["APPLY","REVIEW","ONBOARD"],"footer":"CONFIGURED FOR EACH SERVER"},"caption":"Guide new teammates with applications, onboarding resources, and manager tools."},
 {"label":"Community","heading":"Keep community work moving.","lead":"Everyday tools for staff and ways for members to take part.","audio":"fylith-youtube-04.mp3","demo":{"eyebrow":"STAFF AND COMMUNITY","panel_title":"Tools for the day-to-day","panel_body":"Bring common staff and community workflows into one configurable toolkit.","panel_rows":[("Moderation","Role-authorised server tools."),("Leave requests","A workflow for staff leave."),("Events and giveaways","Activities for members."),("Suggestions","Ideas your team can review.")],"steps":["STAFF TOOLS","ACTIVITIES","IDEAS"],"footer":"ROLES AND PERMISSIONS APPLY"},"caption":"Keep community work moving with moderation, leave requests, events, giveaways, and suggestions."},
 {"label":"Configuration","heading":"Choose the setup that fits your server.","lead":"Set roles, channels, tools, and Discord permissions around your team.","audio":"fylith-youtube-05.mp3","demo":{"eyebrow":"SERVER SETUP","panel_title":"Make FyLith yours","panel_body":"Your team chooses the workflows and destinations for each server.","panel_rows":[("Choose tools","Enable what fits your team."),("Set roles and channels","Choose who can do what and where workflows go."),("Check permissions","Keep Discord's rules in the loop.")],"steps":["CHOOSE TOOLS","SET ROLES","CHECK ACCESS"],"footer":"CONFIGURED PER SERVER"},"caption":"Each server chooses its setup: roles, channels, tools, and Discord permissions stay in the loop."},
 {"kind":"closing","audio":"fylith-youtube-06.mp3","caption":"Your team stays in control. Fie Lith brings staff operations together, thoughtfully."},
]

TT_SCENES=[
 {"kind":"home","audio":"fylith-tiktok-01.mp3","caption":"Support requests all over the place? Fie Lith brings the team together."},
 {"label":"Team workflows","heading":"Everyday team tools","lead":"A clearer place for requests and staff work.","audio":"fylith-tiktok-02.mp3","demo":{"eyebrow":"FYLITH WORKFLOWS","panel_title":"Support your team","panel_body":"Choose the tools that fit your server.","panel_rows":[("Tickets","A clear place to ask for support."),("Applications and onboarding","Guide new teammates."),("Moderation and leave","Role-authorised staff workflows.")],"footer":"TICKETS · STAFF · SERVER TOOLS"},"caption":"Tickets, applications, onboarding, moderation, and leave requests."},
 {"label":"Community","heading":"Give members ways to join in","lead":"Create activities and make space for ideas.","audio":"fylith-tiktok-03.mp3","demo":{"eyebrow":"COMMUNITY","panel_title":"Around your server","panel_body":"Bring community activity together.","panel_rows":[("Events","Create and announce activities."),("Giveaways","Manage entries and winner workflows."),("Suggestions","Give ideas a place to be reviewed.")],"button":"Community tools"},"caption":"Events, giveaways, and suggestions keep your community involved."},
 {"label":"Server setup","heading":"Choose what fits","lead":"Your server, your team, your configuration.","audio":"fylith-tiktok-04.mp3","demo":{"eyebrow":"SERVER CONFIGURATION","panel_title":"Your team stays in control","panel_body":"Choose the tools and destinations that fit.","panel_rows":[("Roles","Set who can use each workflow."),("Permissions","Keep Discord's rules in the loop."),("Configuration","Choose tools per server.")],"footer":"FIE LITH · CONFIGURED PER SERVER"},"caption":"Choose your setup; roles and permissions keep your team in control."},
]

make_video("youtube",YT_SCENES,True,OUT/"FyLith Promo - YouTube.mp4",tempo=1.2)
make_video("tiktok",TT_SCENES,False,OUT/"FyLith Promo - TikTok Vertical.mp4",tempo=1.32)
