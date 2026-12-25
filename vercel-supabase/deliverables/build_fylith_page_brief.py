from pathlib import Path
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import (
    BaseDocTemplate, Frame, PageTemplate, Flowable, Paragraph, Spacer,
    PageBreak, KeepTogether, Table, TableStyle, Image,
)
from reportlab.pdfbase.pdfmetrics import stringWidth

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "deliverables" / "FyLith Website Brief.pdf"
BANNER = ROOT / "assets" / "fylith-banner.png"
LOGO = ROOT / "assets" / "fylith-logo.png"
OUT.parent.mkdir(parents=True, exist_ok=True)

PAGE_W, PAGE_H = letter
INK = colors.HexColor("#1b1028")
DEEP = colors.HexColor("#160c24")
PURPLE = colors.HexColor("#7541a6")
PINK = colors.HexColor("#d889c8")
PALE = colors.HexColor("#f8f3fb")
GOLD = colors.HexColor("#e9c76b")
MUTED = colors.HexColor("#665b70")
WHITE = colors.white

styles = getSampleStyleSheet()
styles.add(ParagraphStyle(name="DocTitle", parent=styles["Title"], fontName="Helvetica-Bold", fontSize=24, leading=29, textColor=INK, spaceAfter=8))
styles.add(ParagraphStyle(name="Deck", parent=styles["Normal"], fontName="Helvetica", fontSize=10.5, leading=15, textColor=MUTED, spaceAfter=14))
styles.add(ParagraphStyle(name="H1x", parent=styles["Heading1"], fontName="Helvetica-Bold", fontSize=18, leading=22, textColor=INK, spaceBefore=1, spaceAfter=10, keepWithNext=True))
styles.add(ParagraphStyle(name="H2x", parent=styles["Heading2"], fontName="Helvetica-Bold", fontSize=11, leading=14, textColor=PURPLE, spaceBefore=8, spaceAfter=4, keepWithNext=True))
styles.add(ParagraphStyle(name="Bodyx", parent=styles["BodyText"], fontName="Helvetica", fontSize=9.25, leading=13.2, textColor=INK, spaceAfter=6))
styles.add(ParagraphStyle(name="Smallx", parent=styles["BodyText"], fontName="Helvetica", fontSize=8, leading=10.5, textColor=MUTED, spaceAfter=3))
styles.add(ParagraphStyle(name="Bulletx", parent=styles["BodyText"], fontName="Helvetica", fontSize=9, leading=12.5, textColor=INK, leftIndent=12, firstLineIndent=-8, bulletIndent=0, spaceAfter=3))
styles.add(ParagraphStyle(name="CardTitle", parent=styles["BodyText"], fontName="Helvetica-Bold", fontSize=10, leading=13, textColor=PURPLE, spaceAfter=3))
styles.add(ParagraphStyle(name="CardBody", parent=styles["BodyText"], fontName="Helvetica", fontSize=8.6, leading=12, textColor=INK))
styles.add(ParagraphStyle(name="Prompt", parent=styles["BodyText"], fontName="Courier", fontSize=7.6, leading=10.3, textColor=INK, spaceAfter=4))
styles.add(ParagraphStyle(name="CoverTitlex", parent=styles["Title"], fontName="Helvetica-Bold", fontSize=29, leading=34, textColor=WHITE, alignment=TA_LEFT))
styles.add(ParagraphStyle(name="CoverSubx", parent=styles["Normal"], fontName="Helvetica", fontSize=12, leading=17, textColor=colors.HexColor("#f1d9f2")))


def para(text, style="Bodyx"):
    return Paragraph(text, styles[style])


def bullets(items):
    return [Paragraph("• " + item, styles["Bulletx"]) for item in items]


def card(title, text, width=250):
    data = [[para(title, "CardTitle")], [para(text, "CardBody")]]
    t = Table(data, colWidths=[width])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0,0),(-1,-1), PALE),
        ("BOX", (0,0),(-1,-1), 0.6, colors.HexColor("#e5d7ed")),
        ("LINEBEFORE", (0,0),(0,-1), 3, PINK),
        ("LEFTPADDING", (0,0),(-1,-1), 10), ("RIGHTPADDING", (0,0),(-1,-1), 9),
        ("TOPPADDING", (0,0),(-1,0), 9), ("BOTTOMPADDING", (0,0),(-1,0), 1),
        ("TOPPADDING", (0,1),(-1,1), 2), ("BOTTOMPADDING", (0,1),(-1,1), 9),
    ]))
    return t


class Cover(Flowable):
    def __init__(self, doc):
        super().__init__()
        self.width = doc.width
        self.height = doc.height
        self.doc = doc

    def draw(self):
        c = self.canv
        m = self.doc.leftMargin
        # Full-bleed dark cover and blossom banner.
        c.saveState()
        c.translate(-m, -self.doc.bottomMargin)
        c.setFillColor(DEEP)
        c.rect(0, 0, PAGE_W, PAGE_H, fill=1, stroke=0)
        banner_h = PAGE_W * 720 / 1280
        c.drawImage(str(BANNER), 0, PAGE_H - banner_h, width=PAGE_W, height=banner_h,
                    preserveAspectRatio=False, mask="auto")
        c.setFillAlpha(0.13)
        c.setFillColor(DEEP)
        c.rect(0, PAGE_H-banner_h, PAGE_W, banner_h, fill=1, stroke=0)
        c.setFillAlpha(1)
        # Brand image is included visibly as well as embedded in the reference PDF.
        logo_size = 1.18*inch
        c.drawImage(str(LOGO), PAGE_W-logo_size-42, 0.68*inch,
                    width=logo_size, height=logo_size, preserveAspectRatio=True, mask="auto")
        c.setFillColor(GOLD)
        c.roundRect(48, 2.68*inch, 2.55*inch, 0.28*inch, 6, fill=1, stroke=0)
        c.setFillColor(DEEP)
        c.setFont("Helvetica-Bold", 8)
        c.drawString(59, 2.78*inch, "HANDOVER BRIEF  ·  VERSION 1.0")
        c.setFillColor(WHITE)
        c.setFont("Helvetica-Bold", 29)
        c.drawString(48, 2.0*inch, "FyLith website brief")
        c.setFillColor(colors.HexColor("#f1d9f2"))
        c.setFont("Helvetica", 12)
        c.drawString(49, 1.68*inch, "A public GitHub Pages presence, with the bot source kept private.")
        c.setFillColor(colors.HexColor("#c9b9d1"))
        c.setFont("Helvetica", 9)
        c.drawString(49, 1.28*inch, "Prepared to hand to another Arena chat for implementation planning and build.")
        c.setStrokeColor(colors.HexColor("#4b355d"))
        c.line(49, 1.05*inch, PAGE_W-49, 1.05*inch)
        c.setFont("Helvetica", 8)
        c.setFillColor(colors.HexColor("#c9b9d1"))
        c.drawString(49, 0.82*inch, "Brand references included: FyLith blossom banner and logo")
        c.restoreState()


def page_chrome(canvas, doc):
    canvas.saveState()
    canvas.setFillColor(DEEP)
    canvas.rect(0, PAGE_H-0.16*inch, PAGE_W, 0.16*inch, fill=1, stroke=0)
    if doc.page > 1:
        canvas.setFont("Helvetica-Bold", 8)
        canvas.setFillColor(PURPLE)
        canvas.drawString(48, PAGE_H-0.39*inch, "FyLith  /  WEBSITE HANDOVER")
        canvas.setStrokeColor(colors.HexColor("#e8deed"))
        canvas.line(48, 0.48*inch, PAGE_W-48, 0.48*inch)
        canvas.setFont("Helvetica", 7.5)
        canvas.setFillColor(MUTED)
        canvas.drawString(48, 0.31*inch, "Public-facing site brief  •  Keep bot implementation and operations private")
        canvas.drawRightString(PAGE_W-48, 0.31*inch, f"{doc.page}")
    canvas.restoreState()


class BriefDoc(BaseDocTemplate):
    def __init__(self, filename):
        super().__init__(filename, pagesize=letter, leftMargin=48, rightMargin=48, topMargin=56, bottomMargin=54,
                         title="FyLith Website Brief", author="FyLith project")
        frame = Frame(self.leftMargin, self.bottomMargin, self.width, self.height, id="main", leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
        self.addPageTemplates([PageTemplate(id="brief", frames=[frame], onPage=page_chrome)])


doc = BriefDoc(str(OUT))
story = [Cover(doc), PageBreak()]

# Page 2 — brand, purpose and factual guardrails.
story += [
    para("Purpose and brand", "H1x"),
    para("Build a clear, trustworthy public landing page for FyLith: a self-hosted Discord bot for staff operations, moderation, support and community management. The site is for server owners and staff leads deciding whether FyLith fits their community, and for operators who need a safe, high-level starting point.", "Deck"),
]
logo = Image(str(LOGO), width=1.05*inch, height=1.05*inch)
brand_copy = [para("Brand character", "H2x"), para("Calm, capable, privacy-aware and approachable. Lead with practical value and clear controls—not hype, pressure, or claims that the bot is hands-off or universally safe.", "Bodyx"), para("Pronunciation", "H2x"), para("FyLith is pronounced <b>Fy-Lith</b>.", "Bodyx")]
brand_table = Table([[logo, brand_copy]], colWidths=[1.25*inch, 4.65*inch])
brand_table.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,-1),PALE),("BOX",(0,0),(-1,-1),0.5,colors.HexColor("#e5d7ed")),("VALIGN",(0,0),(-1,-1),"MIDDLE"),("LEFTPADDING",(0,0),(-1,-1),10),("RIGHTPADDING",(0,0),(-1,-1),10),("TOPPADDING",(0,0),(-1,-1),9),("BOTTOMPADDING",(0,0),(-1,-1),7)]))
story += [brand_table, Spacer(1, 9), para("What the product does", "H2x")]
story += bullets([
    "Configurable support tickets, forms and staff assistance workflows.",
    "Staff applications and onboarding, with private review/resources and manager controls.",
    "Moderation, leave requests, events, giveaways, suggestions and community participation tools.",
    "Configuration checks, explicit permissions, auditability and recovery/status tooling for uncertain operations.",
])
story += [para("Truthful positioning", "H2x")]
story += bullets([
    "Describe FyLith as self-hosted and configurable; do not describe it as a hosted SaaS or promise one-click setup.",
    "The repository README labels the current release v28.29-rc1 and says staging/production certification has not been completed. Do not claim production-ready, live-tested, or guaranteed uptime.",
    "Feature availability depends on each server's configuration, Discord permissions and role hierarchy.",
    "Do not invent an invite URL, support server, pricing, customer logos, uptime figures, security certifications, or public roadmap dates. Use only confirmed links and approved claims.",
])
story += [PageBreak()]

# Page 3 — website structure/content.
story += [
    para("Recommended site structure", "H1x"),
    para("Keep the first release lightweight: one polished, responsive landing page with short sections and clear navigation. Add separate documentation pages only when approved, public-safe material is ready.", "Deck"),
]
nav_cards = [
    card("01 · Hero", "FyLith headline and a one-sentence explanation. Primary action: Explore features. Secondary action: Self-hosting overview. Use the supplied banner; keep the blossom logo visible."),
    card("02 · Why FyLith", "Explain the value: recurring staff work in one configurable Discord bot, with permission checks and inspectable workflows."),
    card("03 · Capabilities", "Group tickets/support; applications/onboarding; moderation/leave; events/giveaways; suggestions/community; configuration/diagnostics."),
    card("04 · How it works", "A simple three-step overview: self-host the bot, configure the server, then use role-gated slash commands and interactive panels."),
    card("05 · Privacy & control", "Explain private destinations, per-server configuration and manager/operator boundaries at a high level. State that Discord administrators can bypass normal channel restrictions."),
    card("06 · Getting started / FAQ", "Set expectations: a Discord application, host, Python environment, protected configuration and staging guild are needed. Link only to verified public documentation."),
]
rows = [[nav_cards[0], nav_cards[1]], [nav_cards[2], nav_cards[3]], [nav_cards[4], nav_cards[5]]]
grid = Table(rows, colWidths=[252,252], hAlign="LEFT")
grid.setStyle(TableStyle([("VALIGN",(0,0),(-1,-1),"TOP"),("LEFTPADDING",(0,0),(-1,-1),0),("RIGHTPADDING",(0,0),(-1,-1),8),("TOPPADDING",(0,0),(-1,-1),0),("BOTTOMPADDING",(0,0),(-1,-1),9)]))
story += [grid, para("Calls to action", "H2x"), para("Use informational calls to action until the owner supplies real destinations: “Explore features”, “Read setup guide”, and “View source” only if a public website repository or public documentation location is intentionally provided. Do not point a public source link at the private bot repository.", "Bodyx"), para("Suggested hero copy (draft)", "H2x"), card("Headline", "Staff operations, thoughtfully brought together.", width=500), Spacer(1,5), para("FyLith is a self-hosted Discord bot for support, staff workflows and community management—with configurable tools and clear permission boundaries.", "Bodyx"), PageBreak()]

# Page 4 — design, accessibility, technical guardrails.
story += [
    para("Visual and technical direction", "H1x"),
    para("Use the included FyLith artwork as the primary source of visual direction. The banner is 1280 × 720 and the logo is 1024 × 1024. Preserve aspect ratios; do not stretch, recolor, crop away the blossom identity, or redraw the logo.", "Deck"),
    para("Approximate palette sampled from the artwork", "H2x"),
]
palette = Table([["Deep plum", "Blossom pink", "Violet", "Warm gold"], ["#160C24", "#D889C8", "#7541A6", "#E9C76B"]], colWidths=[126]*4)
palette.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),PALE),("TEXTCOLOR",(0,0),(-1,0),INK),("FONTNAME",(0,0),(-1,-1),"Helvetica-Bold"),("FONTSIZE",(0,0),(-1,-1),8),("ALIGN",(0,0),(-1,-1),"CENTER"),("BACKGROUND",(0,1),(0,1),DEEP),("TEXTCOLOR",(0,1),(0,1),WHITE),("BACKGROUND",(1,1),(1,1),PINK),("TEXTCOLOR",(1,1),(1,1),INK),("BACKGROUND",(2,1),(2,1),PURPLE),("TEXTCOLOR",(2,1),(2,1),WHITE),("BACKGROUND",(3,1),(3,1),GOLD),("TEXTCOLOR",(3,1),(3,1),INK),("BOX",(0,0),(-1,-1),0.5,colors.HexColor("#e2d6e8")),("TOPPADDING",(0,0),(-1,-1),8),("BOTTOMPADDING",(0,0),(-1,-1),8)]))
story += [palette, para("Interface requirements", "H2x")]
story += bullets([
    "Mobile-first responsive layout; navigation and primary actions must work on keyboard and touch.",
    "Accessible contrast, visible focus, semantic headings, descriptive link text, useful alt text, and reduced-motion support.",
    "Fast static pages with optimized image dimensions, no unnecessary animation, trackers, or third-party embeds.",
    "Use consistent spacing, restrained blossom motifs, clean typography and generous negative space; ensure text is readable over any image.",
])
story += [para("Keep the bot source private", "H2x"), para("Recommended publishing arrangement: leave the existing FyLith bot repository private. Create a separate, dedicated public repository containing only the approved static website (for example, a public <b>fylith-site</b> repository) and enable GitHub Pages there. A public website does not require the bot repository to be public. If automation is proposed between repositories, publish only reviewed static website output; never copy bot source, tests, workflows, runtime configuration or private docs into the public repo. Verify the account's GitHub Pages plan/settings before choosing a different arrangement.", "Bodyx")]
story += bullets([
    "Never publish .env files, tokens, secrets, database files, transcripts, member/staff data, private server IDs, private operational runbooks, or source files from the bot repository.",
    "Keep deployment credentials in GitHub Actions secrets only when needed; use least privilege. Do not print secrets in logs or include them in the site bundle.",
    "Before enabling public Pages, inspect the generated site and public repository contents for private data and confirm the owner-approved copy and links.",
])
story += [PageBreak()]

# Page 5 — copyable prompt for another chat.
story += [
    para("Brief for the next Arena chat", "H1x"),
    para("Give the next chat this PDF plus the supplied logo and banner. This ready-to-paste instruction gives it the product context and publishing boundary.", "Deck"),
]
prompt = (
    "Build a polished, accessible GitHub Pages website for FyLith using the attached FyLith banner and blossom logo. "
    "FyLith is pronounced Fy-Lith and is a self-hosted Discord bot for staff operations, moderation, support and community management. "
    "It includes configurable tickets, applications/onboarding, moderation, leave, events/giveaways, suggestions and configuration/readiness tools. "
    "Use the supplied brief as the source of truth; keep claims accurate and do not imply hosted SaaS, production certification, uptime guarantees, or an invite link that has not been provided.\n\n"
    "PRIVACY / REPOSITORY BOUNDARY: keep the existing FyLith bot source repository private and untouched. Use a separate public site repository that contains only approved static website assets and content, then enable GitHub Pages for that repository after confirming the correct GitHub account and repo. Never copy bot source, tests, private docs, runtime files, .env values, credentials, database/transcript/member data, or private server identifiers to the public repository or build output. Do not change visibility of the bot repository.\n\n"
    "Build a responsive landing page with: hero; product benefits; grouped feature catalogue; how it works; privacy/control explanation; self-hosting prerequisites; FAQ; and footer. Use the dark plum, blossom pink, violet and warm-gold visual direction, maintain readable contrast and aspect ratios, and provide keyboard navigation, focus styles, semantic headings, alt text and reduced-motion support. Keep the site static, fast, and free of unnecessary trackers. Use placeholder destinations only where required and clearly flag them for owner confirmation; do not invent URLs, pricing, testimonials or claims.\n\n"
    "Before publishing, verify the target GitHub identity/repository, confirm all public links and content with me, inspect the entire public build/repository for private material, and give me the preview URL plus exact deployment steps. Do not expose or alter the private bot source."
)
for line in prompt.split("\n"):
    story.append(para(line.replace("&", "&amp;"), "Prompt") if line else Spacer(1,4))
story += [Spacer(1, 9), para("Assets included in the matching Drive folder", "H2x"), para("FyLith Website Brief.pdf  ·  fylith-banner.png  ·  fylith-logo.png", "Bodyx"), para("These assets are supplied for the public FyLith website. Confirm any ownership/licensing or public-use questions with the project owner before publication.", "Smallx")]

doc.build(story)
print(OUT)
print(OUT.stat().st_size)
