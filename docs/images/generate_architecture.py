"""
The architecture diagrams, as one draw.io file with a page per example, drawn
with the official AWS icons of draw.io's aws4 library:

    python3 docs/images/generate_architecture.py docs/images/cactus-architecture.drawio

The PNGs next to it (cactus-developer, cactus-environments, cactus-teams) are
exported from that file, one per page: in draw.io, File > Export as > PNG; or
headless, with the draw.io viewer (viewer.diagrams.net/js/viewer-static.min.js)
rendering each page in a browser and a screenshot of it at 2x. Passing the file
to the viewer, in `data-mxgraph='{"xml": ..., "page": n}'`, the ampersands of
the XML have to be escaped once more: the HTML parser unescapes the attribute
before the viewer parses it, and a label's `&lt;br&gt;` would reach it as a tag
and cut the diagram short.

Labels are placed by hand here, so keep each one inside the box it belongs to:
the account boxes are as wide as their longest label, and an icon whose label
sits beside it is offset so that the label stays in.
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
    "org": (service("organizations", "#E7157B"), 56),
    "cfn": (service("cloudformation", "#E7157B"), 56),
    "trail": (service("cloudtrail", "#E7157B"), 56),
    "athena": (service("athena", "#8C4FFF"), 56),
    "s3": (service("s3", "#7AA116"), 56),
    "idc": (service("single_sign_on", "#DD344C"), 56),
    "ou": (resource("organizations_organizational_unit2", "#E7157B"), 48),
    "account": (resource("organizations_account", "#E7157B"), 48),
    "role": (resource("role", "#DD344C"), 48),
    "policy": (resource("policy", "#7AA116"), 40),
    "user": (resource("user", "#232F3D"), 44),
    "users": (resource("users", "#232F3D"), 44),
    "laptop": (resource("client", "#232F3D"), 48),
}
EDGE = "edgeStyle=orthogonalEdgeStyle;rounded=0;html=1;endArrow=block;endFill=1;strokeColor=#545B64;fontSize=11;fontColor=#545B64;"


class Page:
    def __init__(self, name, width, height):
        self.name, self.width, self.height = name, width, height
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
        self.cells.append(f'<mxCell id="{i}" value="{html.escape(label)}" style="{EDGE}{style}" edge="1" parent="1" '
                          f'source="{source}" target="{target}"><mxGeometry relative="1" as="geometry">'
                          f'<Array as="points">{waypoints}</Array></mxGeometry></mxCell>')
        return i

    def xml(self):
        return (f'<diagram id="{self.name.lower()}" name="{self.name}"><mxGraphModel dx="{self.width}" dy="{self.height}" '
                f'grid="1" gridSize="10" guides="1" tooltips="1" connect="1" arrows="1" fold="1" page="1" pageScale="1" '
                f'pageWidth="{self.width}" pageHeight="{self.height}" math="0" shadow="0"><root>'
                + "".join(self.cells) + "</root></mxGraphModel></diagram>")


BR = "<br>"


def developer():
    """One developer, one account, one role."""
    p = Page("Developer", 940, 400)
    user = p.icon("user", 120, 40, "Developer", at="left")
    laptop = p.icon("laptop", 120, 190, f"cactus{BR}+ dev container{BR}(Claude Code)")
    idc = p.icon("idc", 330, 184, f"IAM Identity Center{BR}permission set{BR}AdministratorAccess")
    p.box(group("group_account", "#CD2264"), 450, 20, 470, 360, "AWS account")
    p.icon("cfn", 560, 50, f"cactus setup{BR}(stack)", at="right")
    p.icon("trail", 800, 50, "CloudTrail", at="right")
    sso = p.icon("role", 530, 188, f"AWSReservedSSO_{BR}AdministratorAccess", at="top")
    role = p.icon("role", 710, 188, f"CactusAgentRole{BR}ceiling PowerUserAccess", at="top")
    policy = p.icon("policy", 860, 192, f"session policy{BR}ReadOnlyAccess")
    p.edge(user, laptop)
    p.edge(user, idc, "sign in", "exitX=1;exitY=0.5;entryX=0.5;entryY=0;")
    p.edge(idc, sso)
    p.edge(sso, role, "AssumeRole")
    p.edge(role, policy, "", "dashed=1;endArrow=none;")
    p.edge(role, laptop, "1-hour credentials", "exitX=0.5;exitY=1;entryX=1;entryY=0.5;",
           [(710, 330), (240, 330), (240, 214)])
    return p


def management(p, width, cfn_x=620):
    """The management account: Organizations, and the StackSets cactus setup deploys."""
    p.box(group("group_account", "#CD2264"), 170, 0, width, 130, "Management account")
    org = p.icon("org", 430, 45, "AWS Organizations", at="left")
    cfn = p.icon("cfn", cfn_x, 45, f"cactus setup{BR}CloudFormation StackSets", at="right")
    p.edge(cfn, org, "StackSets")
    return org


def environments():
    """One role per environment OU; the OU decides the ceiling."""
    p = Page("Environments", 1000, 640)
    org = management(p, 930)
    trail = p.icon("trail", 930, 45, f"CloudTrail{BR}organization trail", at="right")
    dev = p.icon("user", 80, 170, "Developer", at="right")
    idc = p.icon("idc", 80, 320, f"IAM Identity Center{BR}permission set Developers")
    p.edge(dev, idc)
    envs = [(260, "Prod", "CactusProdViewOnly", "ViewOnlyAccess"),
            (450, "PreProd", "CactusPreprodReadOnly", "ReadOnlyAccess"),
            (640, "Dev", "CactusDevPowerUser", "PowerUserAccess")]
    for cx, name, role_name, policy in envs:
        # Wide enough for "ceiling PowerUserAccess", the longest line inside.
        p.box("rounded=0;whiteSpace=wrap;html=1;fillColor=none;strokeColor=#879196;dashed=1;", cx - 88, 250, 176, 360)
        ou = p.icon("ou", cx, 160, name.upper(), at="right")
        p.edge(org, ou, "", "exitX=0.5;exitY=1;entryX=0.5;entryY=0;")
        p.icon("account", cx, 264, f"{name} account")
        role = p.icon("role", cx, 400, f"{role_name}{BR}ceiling {policy}")
        p.icon("policy", cx, 520, "session policy")
        p.edge(idc, role, "", "exitX=1;exitY=0.5;entryX=0.5;entryY=0;", [(160, 348), (160, 375), (cx, 375)])
    p.box(group("group_account", "#CD2264"), 780, 250, 220, 360, "Log archive")
    s3 = p.icon("s3", 930, 300, f"S3 bucket{BR}CloudTrail logs")
    athena = p.icon("athena", 930, 460, f"Athena{BR}cactus report")
    p.edge(trail, s3, "", "exitX=0.5;exitY=1;entryX=0.5;entryY=0;")
    p.edge(athena, s3, "reads", "exitX=1;exitY=0.5;entryX=1;entryY=0.5;", [(985, 488), (985, 328)])
    return p


def teams():
    """One role per team, in the foundation accounts where the team works."""
    p = Page("Teams", 960, 700)
    org = management(p, 700, cfn_x=560)
    ous = [(340, "INFRASTRUCTURE", [(220, "Network", "CactusNetworkAdmin", "NetworkAdministrator"),
                                    (460, "Shared Services", "CactusPlatformEngineer", "PowerUserAccess")]),
           (700, "SECURITY", [(700, "Security", "CactusSecurityAuditor", "SecurityAudit")])]
    roles = {}
    for ou_x, ou_name, accounts in ous:
        ou = p.icon("ou", ou_x, 160, ou_name, at="right")
        p.edge(org, ou, "", "exitX=0.5;exitY=1;entryX=0.5;entryY=0;")
        # The account boxes hold the longest label they contain (CactusPlatformEngineer),
        # so the role sits left of centre and its policy right of it, both inside.
        for cx, account, role_name, policy in accounts:
            p.box("rounded=0;whiteSpace=wrap;html=1;fillColor=none;strokeColor=#879196;dashed=1;", cx - 110, 250, 220, 280)
            p.icon("account", cx, 264, f"{account}{BR}account")
            roles[role_name] = p.icon("role", cx - 25, 440, f"{role_name}{BR}{policy}", at="top")
            p.icon("policy", cx + 55, 444, "session policy")
    for cx, team, role_name in [(195, "NetworkTeam", "CactusNetworkAdmin"), (435, "PlatformTeam", "CactusPlatformEngineer"),
                                (675, "SecurityTeam", "CactusSecurityAuditor")]:
        t = p.icon("users", cx, 600, team)
        p.edge(t, roles[role_name], "", "exitX=0.5;exitY=0;entryX=0.5;entryY=1;")
    p.icon("idc", 70, 596, "IAM Identity Center")
    return p


def main(out):
    pages = [developer(), environments(), teams()]
    with open(out, "w", encoding="utf-8") as f:
        f.write('<mxfile host="cactus">' + "".join(p.xml() for p in pages) + "</mxfile>\n")


if __name__ == "__main__":
    main(sys.argv[1])
