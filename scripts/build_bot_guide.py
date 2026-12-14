"""Render docs/BOT-GUIDE.md to PDF. Requires reportlab and DejaVu Sans fonts."""
from pathlib import Path
import html
import re
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, KeepTogether

ROOT = Path(__file__).resolve().parents[1]
FONT = Path('/usr/share/fonts/truetype/dejavu')
pdfmetrics.registerFont(TTFont('DejaVu', str(FONT / 'DejaVuSans.ttf')))
pdfmetrics.registerFont(TTFont('DejaVu-Bold', str(FONT / 'DejaVuSans-Bold.ttf')))
pdfmetrics.registerFontFamily('DejaVu', normal='DejaVu', bold='DejaVu-Bold', italic='DejaVu', boldItalic='DejaVu-Bold')
styles = getSampleStyleSheet()
styles.add(ParagraphStyle(name='GuideTitle', fontName='DejaVu-Bold', fontSize=20, leading=27, textColor=colors.HexColor('#183153'), spaceAfter=14))
styles.add(ParagraphStyle(name='GuideHeading', fontName='DejaVu-Bold', fontSize=13, leading=18, textColor=colors.HexColor('#183153'), spaceBefore=13, spaceAfter=7, keepWithNext=True))
styles.add(ParagraphStyle(name='GuideBody', fontName='DejaVu', fontSize=9, leading=14, spaceAfter=8))
styles.add(ParagraphStyle(name='GuideBullet', parent=styles['GuideBody'], leftIndent=14, firstLineIndent=-9))

def markup(text):
    text = html.escape(text)
    text = re.sub(r'\*\*(.+?)\*\*', r'<b>\1</b>', text)
    return re.sub(r'`([^`]+)`', r'<font color="#315b85">\1</font>', text)

story=[]
for raw in (ROOT/'docs/BOT-GUIDE.md').read_text(encoding='utf-8').splitlines():
    line=raw.strip()
    if not line: continue
    if line.startswith('# '): story.append(Paragraph(markup(line[2:]),styles['GuideTitle']))
    elif line.startswith('## '): story.append(Paragraph(markup(line[3:]),styles['GuideHeading']))
    elif line.startswith('- '): story.append(Paragraph('•  '+markup(line[2:]),styles['GuideBullet']))
    else: story.append(Paragraph(markup(line),styles['GuideBody']))

def footer(canvas, doc):
    canvas.setFont('DejaVu',8);canvas.setFillColor(colors.HexColor('#617086'))
    canvas.drawString(18*mm,12*mm,'FyLith project guide · local source · live status unverified')
    canvas.drawRightString(192*mm,12*mm,str(doc.page))

SimpleDocTemplate(str(ROOT/'docs/BOT-GUIDE.pdf'),pagesize=(210*mm,297*mm),leftMargin=18*mm,rightMargin=18*mm,topMargin=18*mm,bottomMargin=19*mm,title='FyLith (pronounced Fy-Lith) — project guide',author='FyLith project documentation').build(story,onFirstPage=footer,onLaterPages=footer)
