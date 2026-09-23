"""Generate docs/images/cactus-architecture.{svg,drawio} from one model: python3 docs/images/generate_architecture.py docs/images/cactus-architecture"""
import html
import sys

OUT = sys.argv[1]
W, H = 1240, 880
FONT = "Helvetica, Arial, sans-serif"

C = {  # stroke, fill
    "host": ("#232F3E", "#F2F4F7"),
    "mgmt": ("#E7157B", "#FDE7F2"),
    "idc": ("#DD344C", "#FCE8EB"),
    "role": ("#DD344C", "#FFFFFF"),
    "deny": ("#B0084D", "#FBE3EC"),
    "sess": ("#7AA116", "#EEF6E1"),
    "log": ("#8C4FFF", "#F1EAFF"),
    "store": ("#7AA116", "#FFFFFF"),
    "ou": ("#E7157B", "#FFFFFF"),
    "note": ("#5F6B7A", "#FFFFFF"),
}

boxes = []   # (id, x, y, w, h, lines, kind, opts)
zones = []   # (id, x, y, w, h, title, kind)
edges = []   # (id, points, label, label_xy, dashed)


def box(i, x, y, w, h, lines, kind, bold_first=True, size=12):
    boxes.append((i, x, y, w, h, lines, kind, {"bold": bold_first, "size": size}))


def zone(i, x, y, w, h, title, kind):
    zones.append((i, x, y, w, h, title, kind))


def edge(i, points, label=None, at=None, dashed=False):
    edges.append((i, points, label, at, dashed))


# --- model ------------------------------------------------------------------
zone("z-host", 20, 60, 240, 560, "Your machine", "host")
box("user", 40, 92, 200, 48, ["Developer", "Identity Center user"], "host")
box("cactus", 40, 170, 200, 70, ["cactus", "CLI · Web UI · VS Code", "setup · start · report"], "host")
box("container", 40, 285, 200, 96, ["Dev container", "Claude Code · AWS CLI", "~/.aws read-only", "1-hour credentials"], "host")
box("perm", 40, 410, 200, 64, ["cactus-perm", "you approve, take back", "or revoke"], "host")
box("orgfile", 40, 505, 200, 64, ["~/.cactus/orgs/acme.yaml", "role per profile, policies,", "logging account"], "host")

box("mgmt", 290, 60, 300, 110, ["Management account", "CloudFormation StackSets", "service-managed, one per role", "auto-deploys to new accounts"], "mgmt")
box("idc", 620, 60, 300, 110, ["IAM Identity Center", "permission set Developers", "+ cactus user policy", "(assume Cactus*, revoke)"], "idc")

zone("z-org", 290, 200, 630, 420, "AWS Organization", "ou")
ous = [
    ("dev", "OU dev", "dev-*", "CactusDevPowerUser", "PowerUserAccess", "guard low", "PowerUserAccess"),
    ("pre", "OU preprod", "preprod-*", "CactusPreprodReadOnly", "ReadOnlyAccess", "guard low", "ReadOnlyAccess"),
    ("prod", "OU prod", "prod-*", "CactusProdViewOnly", "ViewOnlyAccess", "guard medium", "ViewOnlyAccess"),
]
for n, (key, ou, accounts, role, ceiling, guard, session) in enumerate(ous):
    x = 305 + n * 205
    zone(f"z-{key}", x, 235, 190, 370, f"{ou} · {accounts}", "ou")
    box(f"sso-{key}", x + 12, 275, 166, 48, ["AWSReservedSSO_", "Developers_*"], "idc", bold_first=False, size=11)
    box(f"role-{key}", x + 12, 370, 166, 66, [role, f"ceiling {ceiling}", "(policy + boundary)"], "role", size=11)
    box(f"deny-{key}", x + 12, 448, 166, 36, [f"denies · {guard}"], "deny", bold_first=False, size=11)
    box(f"sess-{key}", x + 12, 496, 166, 48, ["∩ session policy", session], "sess", bold_first=False, size=11)
    box(f"eff-{key}", x + 12, 556, 166, 34, ["= what the session can do"], "note", bold_first=False, size=10)
    edge(f"e-assume-{key}", [(x + 95, 323), (x + 95, 370)], "AssumeRole", (x + 101, 350))

zone("z-log", 950, 200, 270, 420, "Log archive account", "log")
box("trail", 965, 240, 240, 56, ["Organization trail", "S3 bucket (landing zone)"], "store")
box("athena", 965, 340, 240, 70, ["Athena", "cactus_cloudtrail_db.cloudtrail_logs", "workgroup cactus-audit"], "log", size=11)
box("bedrock", 965, 440, 240, 50, ["Bedrock (optional)", "cheap second opinion"], "log", size=11)

# ① setup: StackSets from the management account
edge("e1", [(240, 190), (266, 190), (266, 115), (290, 115)], "1", (266, 150))
# ② the StackSets create the roles in the OUs
edge("e2", [(440, 170), (440, 235)], "2", (440, 202))
# ③ sign-in through Identity Center, permission set assigned to the accounts
edge("e3a", [(140, 92), (140, 45), (770, 45), (770, 60)], "3", (455, 45))
edge("e3b", [(770, 170), (770, 235)], "3", (770, 202))
# ④ start: AssumeRole from the SSO role into the OU's role
edge("e4", [(240, 215), (275, 215), (275, 299), (317, 299)], "4", (275, 257))
# ⑤ the container gets the session's credentials
edge("e5a", [(140, 240), (140, 285)], "5", (140, 262))
edge("e5b", [(140, 381), (140, 410)])
# ⑥ activity: organization trail -> Athena; report queries it; setup deploys the table
edge("e6a", [(920, 420), (935, 420), (935, 268), (965, 268)], "6", (935, 344), dashed=True)
edge("e6b", [(1085, 296), (1085, 340)])
edge("e6c", [(1085, 410), (1085, 440)])
edge("e6e", [(140, 620), (140, 645), (1085, 645), (1085, 620)], "1 · 6", (612, 645))

STEPS = [
    ("1", "cactus setup environments.yaml deploys one StackSet per role from the management account,",
          "the Athena table into the log archive account, and writes the client settings (acme.yaml)."),
    ("2", "Each OU gets its role: the ceiling policy (also the permissions boundary) and the escalation",
          "denies as managed policies, trusting only the Developers permission set, sessions claude-*."),
    ("3", "Users sign in with IAM Identity Center; their permission set carries the cactus user policy."),
    ("4", "cactus start assumes the OU's role from your SSO role: session claude-<id>, your source identity,",
          "and the session policy for that profile (-p, or the rules in acme.yaml)."),
    ("5", "The container gets 1-hour credentials, renewed by the host. cactus-perm asks for more; you",
          "approve, take a grant back, or revoke the AWS session (older credentials are denied on the role)."),
    ("6", "CloudTrail records everything in the organization trail; cactus report queries it with Athena",
          "(one query for every account), optionally cross-checked by Bedrock."),
]
LEGEND_Y = 668


# --- SVG --------------------------------------------------------------------
def esc(t):
    return html.escape(t, quote=True)


def svg():
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" '
           f'font-family="{FONT}">',
           '<defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
           'orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="#3B4552"/></marker></defs>',
           f'<rect width="{W}" height="{H}" fill="#FFFFFF"/>',
           f'<text x="20" y="32" font-size="18" font-weight="700" fill="#232F3E">Cactus on AWS Organizations: '
           f'what cactus setup deploys, and how a session uses it</text>']
    for _i, x, y, w, h, title, kind in zones:
        stroke, fill = C[kind]
        out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="10" fill="{fill if kind != "ou" else "none"}" '
                   f'stroke="{stroke}" stroke-width="1.5" stroke-dasharray="7 5"/>')
        out.append(f'<text x="{x + 10}" y="{y + 20}" font-size="12" font-weight="700" fill="{stroke}">{esc(title)}</text>')
    for _i, x, y, w, h, lines, kind, o in boxes:
        stroke, fill = C[kind]
        out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="6" fill="{fill}" stroke="{stroke}" stroke-width="1.5"/>')
        size = o["size"]
        lh = size + 3
        top = y + h / 2 - (len(lines) - 1) * lh / 2 + size * 0.35
        for n, line in enumerate(lines):
            weight = "700" if (n == 0 and o["bold"]) else "400"
            out.append(f'<text x="{x + w / 2}" y="{top + n * lh:.1f}" font-size="{size}" font-weight="{weight}" '
                       f'text-anchor="middle" fill="#232F3E">{esc(line)}</text>')
    for _i, points, label, at, dashed in edges:
        d = " ".join(f"{px},{py}" for px, py in points)
        dash = ' stroke-dasharray="5 4"' if dashed else ""
        out.append(f'<polyline points="{d}" fill="none" stroke="#3B4552" stroke-width="1.6"{dash} marker-end="url(#arrow)"/>')
        if label:
            lx, ly = at
            if label.isdigit() or "·" in label:
                r = 10 if label.isdigit() else 18
                out.append(f'<rect x="{lx - r}" y="{ly - 10}" width="{2 * r}" height="20" rx="10" fill="#232F3E"/>')
                out.append(f'<text x="{lx}" y="{ly + 4}" font-size="11" font-weight="700" text-anchor="middle" fill="#FFFFFF">{esc(label)}</text>')
            else:
                out.append(f'<text x="{lx}" y="{ly + 4}" font-size="10" fill="#5F6B7A">{esc(label)}</text>')
    # legend
    y = LEGEND_Y
    out.append(f'<rect x="20" y="{y - 6}" width="{W - 40}" height="{H - y - 10}" rx="8" fill="#F7F8FA" stroke="#D5DBE1"/>')
    y += 16
    for num, *lines in STEPS:
        out.append(f'<circle cx="42" cy="{y - 4}" r="9" fill="#232F3E"/>')
        out.append(f'<text x="42" y="{y}" font-size="11" font-weight="700" text-anchor="middle" fill="#FFFFFF">{num}</text>')
        for line in lines:
            out.append(f'<text x="60" y="{y}" font-size="12" fill="#232F3E">{esc(line)}</text>')
            y += 16
        y += 2
    fx = 860
    out.append(f'<rect x="{fx}" y="{LEGEND_Y + 8}" width="340" height="96" rx="6" fill="#FFFFFF" stroke="#7AA116"/>')
    for n, (t, bold) in enumerate([("Effective permissions", True),
                                   ("role ceiling ∩ session policy", False),
                                   ("− role denies (escalation guard)", False),
                                   ("− deny sts:AssumeRole* (always, inline)", False),
                                   ("− revoked older credentials", False)]):
        out.append(f'<text x="{fx + 14}" y="{LEGEND_Y + 28 + n * 16}" font-size="12" font-weight="{700 if bold else 400}" '
                   f'fill="#232F3E">{esc(t)}</text>')
    out.append("</svg>")
    return "\n".join(out)


# --- draw.io ------------------------------------------------------------------
def drawio():
    cells = ['<mxCell id="0"/>', '<mxCell id="1" parent="0"/>']

    def cell(i, value, style, x, y, w, h):
        cells.append(f'<mxCell id="{i}" value="{esc(value)}" style="{style}" vertex="1" parent="1">'
                     f'<mxGeometry x="{x}" y="{y}" width="{w}" height="{h}" as="geometry"/></mxCell>')

    cell("title", "<b>Cactus on AWS Organizations: what cactus setup deploys, and how a session uses it</b>",
         "text;html=1;align=left;verticalAlign=middle;fontSize=18;fontColor=#232F3E;", 20, 14, 900, 30)
    for i, x, y, w, h, title, kind in zones:
        stroke, fill = C[kind]
        cell(i, f"<b>{esc(title)}</b>", f"rounded=1;arcSize=3;whiteSpace=wrap;html=1;dashed=1;dashPattern=7 5;"
             f"fillColor={'none' if kind == 'ou' else fill};strokeColor={stroke};strokeWidth=1.5;align=left;"
             f"verticalAlign=top;spacingLeft=8;spacingTop=2;fontSize=12;fontColor={stroke};", x, y, w, h)
    for i, x, y, w, h, lines, kind, o in boxes:
        stroke, fill = C[kind]
        parts = [esc(l) for l in lines]
        if o["bold"]:
            parts[0] = f"<b>{parts[0]}</b>"
        cell(i, "<br>".join(parts), f"rounded=1;arcSize=8;whiteSpace=wrap;html=1;fillColor={fill};strokeColor={stroke};"
             f"strokeWidth=1.5;fontSize={o['size']};fontColor=#232F3E;", x, y, w, h)
    for i, points, label, at, dashed in edges:
        (sx, sy), (tx, ty) = points[0], points[-1]
        mids = "".join(f'<mxPoint x="{px}" y="{py}"/>' for px, py in points[1:-1])
        style = ("endArrow=block;endFill=1;html=1;rounded=0;strokeColor=#3B4552;strokeWidth=1.6;"
                 + ("dashed=1;" if dashed else "") + "edgeStyle=none;")
        cells.append(f'<mxCell id="{i}" style="{style}" edge="1" parent="1"><mxGeometry relative="1" as="geometry">'
                     f'<mxPoint x="{sx}" y="{sy}" as="sourcePoint"/><mxPoint x="{tx}" y="{ty}" as="targetPoint"/>'
                     f'<Array as="points">{mids}</Array></mxGeometry></mxCell>')
        if label:
            lx, ly = at
            if label.isdigit() or "·" in label:
                r = 10 if label.isdigit() else 18
                cell(f"{i}-n", f"<b>{esc(label)}</b>", "rounded=1;arcSize=50;html=1;fillColor=#232F3E;strokeColor=none;"
                     "fontColor=#FFFFFF;fontSize=11;", lx - r, ly - 10, 2 * r, 20)
            else:
                cell(f"{i}-l", esc(label), "text;html=1;align=left;fontSize=10;fontColor=#5F6B7A;", lx, ly - 8, 80, 16)
    legend = "<br>".join(f"<b>{n}</b>&nbsp; " + " ".join(esc(l) for l in lines) for n, *lines in STEPS)
    cell("legend", legend, "rounded=1;arcSize=3;whiteSpace=wrap;html=1;fillColor=#F7F8FA;strokeColor=#D5DBE1;align=left;"
         "verticalAlign=top;spacingLeft=10;spacingTop=6;fontSize=12;fontColor=#232F3E;", 20, LEGEND_Y - 6, 820, H - LEGEND_Y - 4)
    cell("formula", "<b>Effective permissions</b><br>role ceiling ∩ session policy<br>− role denies (escalation guard)"
         "<br>− deny sts:AssumeRole* (always, inline)<br>− revoked older credentials",
         "rounded=1;arcSize=6;whiteSpace=wrap;html=1;fillColor=#FFFFFF;strokeColor=#7AA116;align=left;spacingLeft=12;"
         "fontSize=12;fontColor=#232F3E;", 860, LEGEND_Y + 8, 340, 96)
    model = (f'<mxGraphModel dx="1240" dy="880" grid="1" gridSize="10" guides="1" tooltips="1" connect="1" arrows="1" '
             f'fold="1" page="1" pageScale="1" pageWidth="{W}" pageHeight="{H}" math="0" shadow="0"><root>'
             + "".join(cells) + "</root></mxGraphModel>")
    return ('<mxfile host="cactus" type="device"><diagram id="cactus-architecture" name="Architecture">'
            + model + "</diagram></mxfile>\n")


open(f"{OUT}.svg", "w").write(svg() + "\n")
open(f"{OUT}.drawio", "w").write(drawio())
print("ok")
