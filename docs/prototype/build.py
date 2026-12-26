"""Build a standalone offline review copy from the checked-out CloudDeploy frontend."""
from base64 import b64encode
from pathlib import Path
import re

here = Path(__file__).resolve().parent
root = here.parent.parent / "frontend"


def read(name):
    return (root / name).read_text(encoding="utf-8")


def script(match):
    name = match[1]
    code = (here / "offline.js").read_text(encoding="utf-8") if name == "transport.js" else read(name)
    if name == "transport.js":
        code = code.replace("EMAIL_LAYOUTS", read("email_layouts.json"))
    return '<script>\n' + code.replace('</script', r'<\/script') + '\n</script>'


html = read("index.html")
policy = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; font-src data:; connect-src 'none'; frame-src blob:; form-action 'none'; base-uri 'none'"
html = html.replace('<title>CloudDeploy Pro</title>', f'<meta http-equiv="Content-Security-Policy" content="{policy}"><title>CloudDeploy Pro · 离线原型</title>')
html = re.sub(r'<link rel="stylesheet" href="([\w./-]+)">', lambda m: '<style>\n'+read(m[1])+'\n</style>', html)
html = re.sub(r'<script src="([\w./-]+)"(?: defer)?></script>', script, html)
for name in ["logo.ico", "lib/login/clouddeploy-scene.png", "lib/login/clouddeploy-mark.png"]:
    mime = "image/png" if name.endswith(".png") else "image/x-icon"
    uri = "data:" + mime + ";base64," + b64encode((root / name).read_bytes()).decode()
    html = html.replace('="'+name+'"', '="'+uri+'"')
assert 'window.cdpWebRpcWithSignal = rpc' in html and 'src="transport.js"' not in html
from review import adapt
html = adapt(html, here)
(here.parent / "CloudDeploy-prototype.html").write_text(html, encoding="utf-8")

