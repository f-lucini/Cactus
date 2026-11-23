"""
The architecture diagrams, as one draw.io file with a page per example, drawn
with the official AWS icons of draw.io's aws4 library:

    python3 docs/images/generate_architecture.py docs/images/cactus-architecture.drawio

The PNGs next to it (cactus-session, cactus-permissions, cactus-request,
cactus-observability, cactus-governance, cactus-remote) are exported from
that file, one per page: in draw.io, File > Export as > PNG; or
headless, with the draw.io viewer (viewer.diagrams.net/js/viewer-static.min.js)
rendering each page in a browser and a screenshot of it at 2x. Passing the file
to the viewer, in `data-mxgraph='{"xml": ..., "page": n}'`, the ampersands of
the XML have to be escaped once more: the HTML parser unescapes the attribute
before the viewer parses it, and a label's `&lt;br&gt;` would reach it as a tag
and cut the diagram short. Give that element a size (min-width, min-height):
the viewer draws only an element on screen, and an empty one has none.

Labels are placed by hand here, so keep each one inside the box it belongs to:
the account boxes are as wide as their longest label, and an icon whose label
sits beside it is offset so that the label stays in.

Nothing is deployed in the session's accounts: the agent's credentials are the
user's own, scoped down by STS (GetScopedCredentials), which is what the
Session and Permissions pages show.
"""

import html
import sys

TEXT = "#232F3E"


def resource(shape, color):
    """A resource icon (role, policy, account, OU...)."""
    return (f"sketch=0;outlineConnect=0;fontColor={TEXT};gradientColor=none;fillColor={color};strokeColor=none;"
            "dashed=0;verticalLabelPosition=bottom;verticalAlign=top;align=center;html=1;fontSize=12;fontStyle=0;"
            f"aspect=fixed;pointerEvents=1;shape=mxgraph.aws4.{shape};")


def service(icon, color):
    """A service icon (the square AWS product icons)."""
    return (f"sketch=0;outlineConnect=0;fontColor={TEXT};gradientColor=none;fillColor={color};strokeColor=#ffffff;"
            "dashed=0;verticalLabelPosition=bottom;verticalAlign=top;align=center;html=1;fontSize=12;fontStyle=0;"
            f"aspect=fixed;shape=mxgraph.aws4.resourceIcon;resIcon=mxgraph.aws4.{icon};")


def group(icon, color, dashed=False):
    return (f"points=[];outlineConnect=0;gradientColor=none;html=1;whiteSpace=wrap;fontSize=12;fontStyle=1;"
            f"container=0;pointerEvents=0;collapsible=0;recursiveResize=0;shape=mxgraph.aws4.group;grIcon=mxgraph.aws4.{icon};"
            f"strokeColor={color};fillColor=none;verticalAlign=top;align=left;spacingLeft=30;fontColor={color};"
            f"dashed={1 if dashed else 0};")


ICONS = {
    "trail": (service("cloudtrail", "#E7157B"), 56),
    "idc": (service("single_sign_on", "#DD344C"), 56),
    "role": (resource("role", "#DD344C"), 48),
    "policy": (resource("policy", "#7AA116"), 40),
    "user": (resource("user", "#232F3D"), 44),
    "laptop": (resource("client", "#232F3D"), 48),
    "phone": (resource("mobile_client", "#232F3D"), 44),
    "agent": (resource("source_code", "#232F3D"), 44),
    "journal": (resource("logs", "#E7157B"), 44),
    "request": (resource("document", "#232F3D"), 40),
    "report": (resource("checklist_security", "#E7157B"), 44),
    "alert": (resource("alert", "#DD344C"), 44),
    "findings": (resource("search_documents", "#E7157B"), 44),
    "proxy": (resource("generic_firewall", "#8C4FFF"), 48),
    "internet": (resource("internet_alt1", "#232F3D"), 48),
    "refused": (resource("internet_alt1", "#DD344C"), 48),
    "tools": (resource("external_toolkit", "#232F3D"), 44),
    "git": (resource("git_repository", "#C925D1"), 44),
    "analyzer": (resource("access_analyzer", "#DD344C"), 44),
    "draft": (resource("policy", "#232F3D"), 40),
    "grant": (resource("policy", "#7AA116"), 40),
    "deny": (resource("policy", "#DD344C"), 40),
    "sts": (resource("sts", "#DD344C"), 44),
    "eice": (resource("endpoints", "#8C4FFF"), 44),
    "nat": (resource("nat_gateway", "#8C4FFF"), 44),
    "host": (resource("traditional_server", "#232F3D"), 44),
    "container": (resource("container_1", "#ED7100"), 44),
    "bedrock": (service("bedrock", "#01A88D"), 52),
    "budget": (service("budgets_2", "#7AA116"), 52),
    "kms": (service("key_management_service", "#DD344C"), 52),
}
# Plain frames: a dashed one around what belongs together, the developer's computer, the container.
DASHED = "rounded=0;whiteSpace=wrap;html=1;fillColor=none;strokeColor=#879196;dashed=1;"
FRAME = ("rounded=1;arcSize=3;whiteSpace=wrap;html=1;fillColor=none;dashed={dashed};strokeColor={color};verticalAlign=top;"
         "align=left;spacingLeft=10;spacingTop=4;fontStyle=1;fontSize=12;fontColor={color};")
COMPUTER = FRAME.format(color="#232F3E", dashed=0)
CONTAINER = FRAME.format(color="#ED7100", dashed=1)
MUTED = FRAME.format(color="#879196", dashed=1).replace("fontStyle=1", "fontStyle=0")
NOTE = "text;html=1;align=center;verticalAlign=middle;fontSize=13;fontColor=#545B64;"
EDGE = "edgeStyle=orthogonalEdgeStyle;rounded=0;html=1;endArrow=block;endFill=1;strokeColor=#545B64;fontSize=11;fontColor=#545B64;"


class Page:
    def __init__(self, name, width, height, font=12):
        # The overview diagrams are shown at the page's width: a larger font keeps their labels readable.
        self.name, self.width, self.height, self.font = name, width, height, font
        self.cells = ['<mxCell id="0"/>', '<mxCell id="1" parent="0"/>']
        self.n = 0

    def _id(self):
        self.n += 1
        return f"c{self.n}"

    LABEL = {
        "bottom": "",
        "top": "verticalLabelPosition=top;verticalAlign=bottom;",
        "left": "labelPosition=left;verticalLabelPosition=middle;align=right;verticalAlign=middle;spacingRight=6;",
        "right": "labelPosition=right;verticalLabelPosition=middle;align=left;verticalAlign=middle;spacingLeft=6;",
    }

    def icon(self, kind, cx, y, label, at="bottom"):
        """An icon centred on cx, its top at y, the label on side `at`."""
        style, size = ICONS[kind]
        style = style.replace("fontSize=12;", f"fontSize={self.font};")
        i = self._id()
        self.cells.append(f'<mxCell id="{i}" value="{html.escape(label)}" style="{style}{self.LABEL[at]}" vertex="1" parent="1">'
                          f'<mxGeometry x="{cx - size / 2}" y="{y}" width="{size}" height="{size}" as="geometry"/></mxCell>')
        return i

    def box(self, style, x, y, w, h, label=""):
        i = self._id()
        self.cells.append(f'<mxCell id="{i}" value="{html.escape(label)}" style="{style}" vertex="1" parent="1">'
                          f'<mxGeometry x="{x}" y="{y}" width="{w}" height="{h}" as="geometry"/></mxCell>')
        return i

    def edge(self, source, target, label="", style="", points=()):
        i = self._id()
        waypoints = "".join(f'<mxPoint x="{x}" y="{y}"/>' for x, y in points)
        edge = EDGE.replace("fontSize=11;", f"fontSize={self.font - 1};")
        self.cells.append(f'<mxCell id="{i}" value="{html.escape(label)}" style="{edge}{style}" edge="1" parent="1" '
                          f'source="{source}" target="{target}"><mxGeometry relative="1" as="geometry">'
                          f'<Array as="points">{waypoints}</Array></mxGeometry></mxCell>')
        return i

    def xml(self):
        return (f'<diagram id="{self.name.lower()}" name="{self.name}"><mxGraphModel dx="{self.width}" dy="{self.height}" '
                f'grid="1" gridSize="10" guides="1" tooltips="1" connect="1" arrows="1" fold="1" page="1" pageScale="1" '
                f'pageWidth="{self.width}" pageHeight="{self.height}" math="0" shadow="0"><root>'
                + "".join(self.cells) + "</root></mxGraphModel></diagram>")


BR = "<br>"


def session():
    """
    One session at a glance: who decides, where the agent runs, what reaches AWS and the internet, and the
    main features on each side: requests, guards, journal and budget on the host; git and the allowlist in
    the container. The middle of the feature row is left to the host-container edge and its label.
    """
    p = Page("Session", 1400, 640, font=15)
    p.box(COMPUTER, 160, 0, 740, 630, "Your computer")
    p.box(group("group_account", "#CD2264"), 940, 0, 440, 270, "AWS account")
    you = p.icon("user", 60, 152, f"You{BR}Web UI · IDE ·{BR}terminal · Telegram")
    host = p.icon("laptop", 530, 150, f"cactus{BR}decides access, keeps the record,{BR}reports and live alerts", at="top")
    sts = p.icon("sts", 1040, 152, f"STS{BR}GetScopedCredentials", at="top")
    policy = p.icon("policy", 1180, 154, f"guards, session policy{BR}+ grants you approve")
    trail = p.icon("trail", 1320, 146, "CloudTrail", at="top")
    p.icon("request", 255, 290, f"just-in-time requests:{BR}you approve")
    p.icon("deny", 405, 290, f"guards: escalation,{BR}deleting, data")
    p.icon("journal", 680, 288, f"journal: each call{BR}recorded first")
    p.icon("budget", 830, 284, f"budget: tokens,{BR}AWS spend")
    p.box(CONTAINER, 180, 400, 700, 210, "Container")
    agent = p.icon("agent", 530, 430, f"coding agent{BR}Claude Code · Codex", at="left")
    p.icon("git", 290, 500, f"git: scoped tokens,{BR}clone mode")
    proxy = p.icon("proxy", 760, 490, f"egress proxy{BR}allowlist")
    net = p.icon("internet", 1040, 490, "allowed hosts")
    p.edge(you, host, "approve · alerts", "startArrow=block;startFill=1;")
    p.edge(host, sts, f"your credentials, scoped down{BR}→ 30-minute credentials", "startArrow=block;startFill=1;")
    p.edge(sts, policy, "", "dashed=1;endArrow=none;")
    p.edge(agent, host, f"credentials ↓{BR}requests ↑", "exitX=0.5;exitY=0;entryX=0.5;entryY=1;startArrow=block;startFill=1;")
    p.edge(agent, proxy, "all traffic", "exitX=0.5;exitY=1;entryX=0;entryY=0.5;", [(530, 514)])
    p.edge(proxy, net, "allowed only")
    p.edge(trail, host, "the session's events → report", "exitX=0.5;exitY=1;entryX=1;entryY=0.85;",
           [(1320, 240), (610, 240), (610, 191)])
    return p


def permissions():
    """What a session can do: only the accounts chosen, your own permissions as the ceiling, the layers STS adds."""
    p = Page("Permissions", 1160, 500, font=15)
    idc = p.icon("idc", 70, 180, f"IAM Identity Center{BR}your sign-in")
    p.box(MUTED, 200, 10, 200, 120, "prod account")
    p.icon("role", 300, 50, "AdministratorAccess")
    p.box(MUTED, 200, 330, 200, 120, "sandbox account")
    p.icon("role", 300, 370, "PowerUserAccess")
    p.box(NOTE, 200, 140, 200, 40, "not in this session:<br>never reach the container")
    p.box(NOTE, 200, 290, 200, 40, "not in this session:<br>never reach the container")
    p.box(group("group_account", "#CD2264"), 440, 70, 700, 290, "dev account (-p dev=readonly)")
    sso = p.icon("role", 520, 182, f"your permission set{BR}the ceiling", at="top")
    sts = p.icon("sts", 680, 184, f"STS{BR}GetScopedCredentials", at="top")
    p.box(DASHED, 770, 150, 360, 130)
    pol = p.icon("policy", 830, 170, f"session layer{BR}readonly")
    p.icon("grant", 950, 170, f"+ grants{BR}just in time")
    p.icon("deny", 1070, 170, f"guard layer:{BR}no hopping,{BR}escalation guard")
    container = p.icon("container", 680, 420, f"container{BR}profile dev only", at="right")
    p.edge(idc, sso, "sign in")
    p.edge(sso, sts, "your credentials")
    p.edge(sts, pol, "", "dashed=1;endArrow=none;")
    p.edge(sts, container, f"30-minute credentials,{BR}delivered by cactus", "exitX=0.5;exitY=1;entryX=0.5;entryY=0;")
    return p


def request():
    """A permission request: drafted in the container, checked and approved on the host, applied by STS."""
    p = Page("Request", 1160, 210, font=15)
    p.box(CONTAINER, 10, 10, 520, 150, "Container")
    p.box(COMPUTER, 560, 10, 380, 150, "Your computer")
    p.box(group("group_account", "#CD2264"), 970, 10, 180, 150, "AWS account")
    agent = p.icon("agent", 95, 90, f"agent: denied,{BR}or about to deploy", at="top")
    draft = p.icon("draft", 270, 92, f"IAM Policy Autopilot{BR}drafts the policy", at="top")
    req = p.icon("request", 440, 92, f"cactus-perm{BR}request", at="top")
    checks = p.icon("analyzer", 660, 90, f"Access Analyzer,{BR}AI review: advice", at="top")
    you = p.icon("user", 850, 90, f"You: approve,{BR}edit or deny", at="top")
    sts = p.icon("sts", 1060, 90, f"new credentials{BR}at once", at="top")
    p.edge(agent, draft)
    p.edge(draft, req)
    p.edge(req, checks)
    p.edge(checks, you)
    p.edge(you, sts, "grant")
    p.edge(sts, agent, "within the ceiling, never past a deny", "exitX=0.5;exitY=1;entryX=0.5;entryY=1;",
           [(1060, 195), (95, 195)])
    return p


def observability():
    """Evidence the agent cannot change, read by rules and by a model with no tools: a report, live alerts."""
    p = Page("Observability", 1060, 340, font=15)
    ev = p.box(MUTED.replace("#879196", "#232F3E"), 10, 10, 330, 320, "The session's evidence")
    p.icon("journal", 90, 60, f"chat journal:{BR}each prompt and call,{BR}before it runs")
    p.icon("trail", 260, 56, f"CloudTrail: the{BR}session's own events")
    p.icon("request", 90, 200, f"permission requests{BR}and answers")
    p.icon("proxy", 260, 196, f"refused connections,{BR}git review")
    an = p.box(MUTED.replace("#879196", "#232F3E"), 400, 10, 290, 320, "Analysis")
    p.icon("findings", 545, 60, f"deterministic findings: destructive,{BR}IAM, exposure, AccessDenied, identity")
    p.icon("bedrock", 545, 186, f"AI analysis, sandboxed, no tools:{BR}asked vs done, best practices,{BR}prompt injection")
    out = p.box(MUTED.replace("#879196", "#232F3E"), 750, 10, 300, 320, "What you get")
    p.icon("report", 900, 60, f"report after the session:{BR}verdict, findings, chat")
    p.icon("alert", 900, 190, f"live alerts every N minutes:{BR}Web UI · VS Code · Telegram,{BR}with Revoke")
    p.edge(ev, an)
    p.edge(an, out)
    return p


def governance():
    """Guardrails around the container: its tools, git, budget, and the only way out."""
    p = Page("Governance", 940, 380, font=15)
    p.box(CONTAINER, 10, 10, 560, 360, "Container")
    agent = p.icon("agent", 120, 150, "coding agent")
    p.icon("budget", 300, 34, f"budget: tokens and{BR}estimated AWS spend", at="right")
    p.icon("git", 120, 270, f"git: your identity,{BR}scoped tokens, clone mode")
    p.icon("tools", 330, 270, f"allowed_tools:{BR}only listed tools and MCP")
    proxy = p.icon("proxy", 470, 150, f"egress proxy{BR}allowlist, logged")
    ok = p.icon("internet", 800, 50, f"allowed: AWS APIs, the model,{BR}editor, packages, your hosts")
    no = p.icon("refused", 800, 240, f"refused: hosts not listed,{BR}AWS names anyone can own{BR}(*.execute-api, *.elb …)")
    p.edge(agent, proxy, "all traffic")
    p.edge(proxy, ok, "allowed", "exitX=1;exitY=0.15;", [(660, 157), (660, 74)])
    p.edge(proxy, no, "403, logged", "exitX=1;exitY=0.85;dashed=1;strokeColor=#DD344C;fontColor=#DD344C;",
           [(700, 191), (700, 264)])
    return p


def remote():
    """A remote session: the whole host moves to an instance, reached only by SSH through an endpoint."""
    p = Page("Remote", 1230, 400, font=15)
    p.box(COMPUTER, 10, 60, 200, 230, "Your computer")
    laptop = p.icon("laptop", 110, 130, f"cactus: starts it,{BR}brings the work back")
    p.box(group("group_account", "#CD2264"), 250, 10, 700, 380, "AWS account (remote.profile)")
    eice = p.icon("eice", 350, 132, f"EC2 Instance Connect{BR}Endpoint: SSH only")
    ec2 = p.box(group("group_ec2_instance_contents", "#ED7100"), 450, 60, 330, 210, "EC2 instance (spot, Debian)")
    host = p.icon("host", 540, 130, f"cactus host: policies,{BR}requests, journal")
    container = p.icon("container", 690, 130, f"container{BR}coding agent")
    kms = p.icon("kms", 615, 300, "your disk key", at="right")
    nat = p.icon("nat", 870, 132, "NAT gateway")
    phone = p.icon("phone", 1100, 130, f"Telegram: replies,{BR}approvals, AWS sign-in,{BR}voice")
    p.edge(laptop, eice, "SSH")
    p.edge(eice, host)
    p.edge(host, container, "", "startArrow=block;startFill=1;")
    p.edge(kms, ec2, "encrypts its disk", "dashed=1;exitX=0.5;exitY=0;entryX=0.5;entryY=1;")
    p.edge(container, nat)
    p.edge(nat, phone, "Telegram", "startArrow=block;startFill=1;")
    return p


def main(out):
    pages = [session(), permissions(), request(), observability(), governance(), remote()]
    with open(out, "w", encoding="utf-8") as f:
        f.write('<mxfile host="cactus">' + "".join(p.xml() for p in pages) + "</mxfile>\n")


if __name__ == "__main__":
    main(sys.argv[1])
