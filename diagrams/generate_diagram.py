#!/usr/bin/env python3
"""Generate diagrams/architecture.png (2400x1350) for the Two Brains guide.

Uses official AWS Architecture Icons from /workspace/aws_icons when available
(override with AWS_ICONS_DIR); otherwise draws labelled rounded squares.

Run:  python3 diagrams/generate_diagram.py
"""
import os

from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "architecture.png")
W, H = 2400, 1350

ICON_ROOT = os.environ.get("AWS_ICONS_DIR", "/workspace/aws_icons")
SVC = os.path.join(ICON_ROOT, "Architecture-Service-Icons_07312026")
GRP = os.path.join(ICON_ROOT, "Architecture-Group-Icons_07312026")
ICONS = {
    "quick": os.path.join(SVC, "Arch_Business-Applications/64/Arch_Amazon-Quick_64@5x.png"),
    "apigw": os.path.join(SVC, "Arch_Networking-Content-Delivery/64/Arch_Amazon-API-Gateway_64@5x.png"),
    "lambda": os.path.join(SVC, "Arch_Compute/64/Arch_AWS-Lambda_64@5x.png"),
    "bedrock": os.path.join(SVC, "Arch_Artificial-Intelligence/64/Arch_Amazon-Bedrock_64@5x.png"),
    "s3": os.path.join(SVC, "Arch_Storage/64/Arch_Amazon-Simple-Storage-Service_64@5x.png"),
    "ddb": os.path.join(SVC, "Arch_Databases/64/Arch_Amazon-DynamoDB_64@5x.png"),
    "cw": os.path.join(SVC, "Arch_Management-Tools/64/Arch_Amazon-CloudWatch_64@5x.png"),
    "iam": os.path.join(SVC, "Arch_Security-Identity/64/Arch_AWS-Identity-and-Access-Management_64@5x.png"),
    "cloud": os.path.join(GRP, "AWS-Cloud_32.png"),
}

FONT_DIR = "/usr/share/fonts/truetype"


def font(size, bold=False):
    candidates = [
        os.path.join(FONT_DIR, "dejavu", "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"),
        os.path.join(FONT_DIR, "liberation", "LiberationSans-Bold.ttf" if bold else "LiberationSans.ttf"),
    ]
    for c in candidates:
        if os.path.exists(c):
            return ImageFont.truetype(c, size)
    return ImageFont.load_default()


F_TITLE = font(58, True)
F_SUB = font(32)
F_GROUP = font(34, True)
F_BOX = font(30, True)
F_TEXT = font(25)
F_SMALL = font(22)
F_LABEL = font(26, True)
F_MONO = ImageFont.truetype(os.path.join(FONT_DIR, "dejavu", "DejaVuSansMono.ttf"), 23) \
    if os.path.exists(os.path.join(FONT_DIR, "dejavu", "DejaVuSansMono.ttf")) else font(23)

NAVY = (22, 40, 74)
INK = (35, 47, 62)
MUTED = (90, 104, 120)
PURPLE = (125, 60, 190)
TEAL = (1, 130, 140)
ORANGE = (237, 113, 0)
GREEN = (29, 129, 62)
BLUE = (35, 95, 190)
RED = (190, 50, 50)

img = Image.new("RGB", (W, H), "white")
d = ImageDraw.Draw(img)


def text_center(cx, y, s, f, fill=INK):
    w = d.textlength(s, font=f)
    d.text((cx - w / 2, y), s, font=f, fill=fill)


def rounded(box, radius, fill, outline, width=3):
    d.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=width)


def dashed_round(box, radius, outline, width=4, dash=22, gap=14):
    # draw dashed rectangle (square corners approximation for group border)
    x0, y0, x1, y1 = box
    def seg_h(xa, xb, y):
        x = xa
        while x < xb:
            d.line([(x, y), (min(x + dash, xb), y)], fill=outline, width=width)
            x += dash + gap
    def seg_v(ya, yb, x):
        y = ya
        while y < yb:
            d.line([(x, y), (x, min(y + dash, yb))], fill=outline, width=width)
            y += dash + gap
    seg_h(x0, x1, y0)
    seg_h(x0, x1, y1)
    seg_v(y0, y1, x0)
    seg_v(y0, y1, x1)


def paste_icon(key, x, y, size):
    path = ICONS.get(key)
    if path and os.path.exists(path):
        ic = Image.open(path).convert("RGBA").resize((size, size), Image.LANCZOS)
        img.paste(ic, (int(x), int(y)), ic)
        return True
    d.rounded_rectangle([x, y, x + size, y + size], radius=12, fill=(230, 236, 245), outline=NAVY, width=3)
    return False


def arrow(p0, p1, color, width=6, head=22, dashed=False):
    import math
    x0, y0 = p0
    x1, y1 = p1
    ang = math.atan2(y1 - y0, x1 - x0)
    # shorten line so it ends at arrow head base
    bx = x1 - head * math.cos(ang)
    by = y1 - head * math.sin(ang)
    if dashed:
        length = math.hypot(bx - x0, by - y0)
        n = max(1, int(length // 26))
        for i in range(n):
            a = i / n
            b = min(1, a + 0.55 / n)
            d.line([(x0 + (bx - x0) * a, y0 + (by - y0) * a), (x0 + (bx - x0) * b, y0 + (by - y0) * b)],
                   fill=color, width=width)
    else:
        d.line([(x0, y0), (bx, by)], fill=color, width=width)
    left = (x1 - head * math.cos(ang - 0.45), y1 - head * math.sin(ang - 0.45))
    right = (x1 - head * math.cos(ang + 0.45), y1 - head * math.sin(ang + 0.45))
    d.polygon([(x1, y1), left, right], fill=color)


def double_arrow(p0, p1, color, width=6, head=22):
    import math
    x0, y0 = p0
    x1, y1 = p1
    ang = math.atan2(y1 - y0, x1 - x0)
    sx = x0 + head * math.cos(ang)
    sy = y0 + head * math.sin(ang)
    arrow((sx, sy), (x1, y1), color, width, head)
    left = (x0 + head * math.cos(ang - 0.45), y0 + head * math.sin(ang - 0.45))
    right = (x0 + head * math.cos(ang + 0.45), y0 + head * math.sin(ang + 0.45))
    d.polygon([(x0, y0), left, right], fill=color)


# ---------------------------------------------------------------- title
text_center(W / 2, 34, "Two Brains in One Workspace", F_TITLE, NAVY)
text_center(W / 2, 108, "Amazon Ergo (us.amazon.ergo-1.0) as a specialist reasoning agent inside AWS Quick, connected over Streamable HTTP MCP",
            F_SUB, MUTED)

TOP = 190
BOTTOM = 1230

# ---------------------------------------------------------------- Brain 1
B1 = (50, TOP, 760, BOTTOM)
rounded(B1, 28, (246, 241, 253), PURPLE, 5)
paste_icon("quick", 84, TOP + 26, 84)
d.text((186, TOP + 30), "BRAIN 1", font=F_LABEL, fill=PURPLE)
d.text((186, TOP + 64), "AWS Quick", font=font(44, True), fill=NAVY)
d.text((84, TOP + 126), "Workspace knowledge + chat", font=F_TEXT, fill=MUTED)

cards = [
    ("Spaces", ["Release Readiness Brief (uploaded)", "\"p99 = 42 ms, errors 0.01%,", "zero PII, approved for cutover\""]),
    ("Quick Chat", ["\"Verify the v2.4 release brief", "against raw production logs\"", "Orchestrates tool calls"]),
    ("Custom MCP Connector", ["Model Context Protocol (MCP)", "Public network, no auth", "3 tools registered as actions"]),
    ("Quick response", ["Merged answer with citations:", "brief claim vs. Ergo evidence"]),
]
y = TOP + 180
for title, lines in cards:
    h = 70 + 36 * len(lines)
    rounded((84, y, 726, y + h), 18, "white", PURPLE, 3)
    d.text((110, y + 18), title, font=F_BOX, fill=PURPLE)
    for i, ln in enumerate(lines):
        d.text((110, y + 66 + 36 * i), ln, font=F_TEXT, fill=INK)
    y += h + 28

# ---------------------------------------------------------------- connector column
CX0, CX1 = 780, 1010
mid_y = 690
double_arrow((766, mid_y), (1062, mid_y), ORANGE, 8, 26)
# label box above the arrow
rounded((CX0 - 12, 470, CX1 + 12, 660), 18, (255, 247, 237), ORANGE, 3)
text_center((CX0 + CX1) / 2, 484, "Streamable HTTP", F_LABEL, ORANGE)
text_center((CX0 + CX1) / 2, 520, "MCP", F_LABEL, ORANGE)
text_center((CX0 + CX1) / 2, 562, "POST /mcp", F_MONO, INK)
text_center((CX0 + CX1) / 2, 596, "JSON-RPC 2.0", F_MONO, INK)
text_center((CX0 + CX1) / 2, 626, "tools/list, tools/call", F_SMALL, MUTED)

# ---------------------------------------------------------------- Brain 2 AWS Cloud
B2 = (1070, TOP, 2350, BOTTOM)
rounded(B2, 28, (250, 251, 253), (110, 120, 135), 5)
paste_icon("cloud", 1100, TOP + 26, 70)
d.text((1186, TOP + 22), "BRAIN 2  -  AWS Cloud (us-east-1)", font=font(42, True), fill=NAVY)
d.text((1186, TOP + 76), "Ergo forensics MCP server: raw production evidence + guardrails + telemetry", font=F_TEXT, fill=MUTED)

# API Gateway
AG = (1105, 420, 1365, 700)
rounded(AG, 20, "white", BLUE, 3)
paste_icon("apigw", 1175, 445, 120)
text_center(1235, 580, "Amazon API", F_BOX, INK)
text_center(1235, 616, "Gateway", F_BOX, INK)
text_center(1235, 654, "HTTP API", F_TEXT, MUTED)

# Lambda
LM = (1445, 400, 1745, 720)
rounded(LM, 20, "white", ORANGE, 3)
paste_icon("lambda", 1535, 420, 120)
text_center(1595, 552, "AWS Lambda", F_BOX, INK)
text_center(1595, 588, "ergo-quick-", F_TEXT, MUTED)
text_center(1595, 616, "forensics-mcp", F_TEXT, MUTED)
text_center(1595, 656, "MCP JSON-RPC server", F_SMALL, INK)
text_center(1595, 684, "Python 3.12", F_SMALL, MUTED)

arrow((1365, 560), (1445, 560), BLUE, 6)

# IAM role (under API GW)
rounded((1105, 790, 1365, 960), 18, "white", RED, 3)
paste_icon("iam", 1127, 812, 70)
d.text((1209, 826), "IAM role", font=F_BOX, fill=INK)
d.text((1127, 892), "Least-privilege Lambda", font=F_SMALL, fill=MUTED)
d.text((1127, 920), "execution role", font=F_SMALL, fill=MUTED)
arrow((1235, 790), (1235, 704), RED, 4, 18, dashed=True)

# Right column components
RX0, RX1 = 1865, 2320
comps = [
    ("bedrock", 330, 560, "Amazon Bedrock", ["Amazon Ergo 1.0", "Explicit prompt cache", "Guardrails"]),
    ("s3", 590, 780, "Amazon S3", ["Raw production logs,", "manifest, SLO policy"]),
    ("ddb", 810, 1000, "Amazon DynamoDB", ["Telemetry + action", "audit trail"]),
    ("cw", 1030, 1200, "Amazon CloudWatch", ["Structured JSON logs"]),
]
for key, y0, y1, title, lines in comps:
    rounded((RX0, y0, RX1, y1), 18, "white", GREEN if key != "bedrock" else TEAL, 3)
    paste_icon(key, RX0 + 18, y0 + 18, 72)
    d.text((RX0 + 104, y0 + 34), title, font=font(27, True), fill=INK)
    for i, ln in enumerate(lines):
        d.text((RX0 + 22, y0 + 104 + 32 * i), ln, font=F_TEXT, fill=MUTED)

# Lambda -> right components (orthogonal elbow connectors in the gap)
def elbow(y_from, y_to, color):
    bus = 1805
    d.line([(1745, y_from), (bus, y_from)], fill=color, width=5)
    d.line([(bus, y_from), (bus, y_to)], fill=color, width=5)
    arrow((bus, y_to), (1865, y_to), color, 5, 18)

elbow(470, 445, TEAL)
elbow(560, 685, GREEN)
elbow(620, 905, GREEN)
elbow(690, 1115, GREEN)

# ---------------------------------------------------------------- legend / footer
FY = 1250
rounded((50, FY, 2350, FY + 78), 16, (244, 247, 251), (200, 208, 220), 2)
d.text((80, FY + 12), "Experiment A (split brain):", font=F_LABEL, fill=NAVY)
d.text((470, FY + 14), "Quick Space brief says the release is healthy; Ergo checks S3 logs and finds p99 1,840 ms, 4.7% 504s, and PII in DEBUG logs.",
       font=F_TEXT, fill=INK)
d.text((80, FY + 44), "Experiment B (action gate):", font=F_LABEL, fill=NAVY)
d.text((470, FY + 46), "A rollback / log-export request is checked by Bedrock Guardrails + the server policy gate and recorded as BLOCKED.",
       font=F_TEXT, fill=INK)

img.save(OUT, "PNG", optimize=True)
print("wrote", OUT, img.size)
