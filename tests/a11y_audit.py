import http.server, threading, functools, json, sys, pathlib
from playwright.sync_api import sync_playwright
ROOT=sys.argv[1] if len(sys.argv)>1 else "/tmp/lg/home"
AXE=pathlib.Path("/tmp/axe/node_modules/axe-core/axe.min.js").read_text()
class Q(http.server.SimpleHTTPRequestHandler):
    def log_message(*a): pass
    def do_POST(s):
        s.rfile.read(int(s.headers.get("Content-Length",0)))
        s.send_response(200); s.send_header("Content-Type","application/json"); s.end_headers(); s.wfile.write(b'{"ok":true,"next":"device"}')
srv=http.server.ThreadingHTTPServer(("127.0.0.1",0),functools.partial(Q,directory=ROOT)); threading.Thread(target=srv.serve_forever,daemon=True).start()
base=f"http://127.0.0.1:{srv.server_port}"
pages=sorted(p.name for p in pathlib.Path(ROOT).glob("*.html"))
seen={}
def run(pg,label):
    pg.add_script_tag(content=AXE)
    res=pg.evaluate("axe.run(document,{runOnly:{type:'tag',values:['wcag2a','wcag2aa','wcag21a','wcag21aa','wcag22aa','best-practice']}})")
    for v in res["violations"]:
        key=(v["id"],label)
        nodes=[n["target"][0] if n["target"] else "" for n in v["nodes"]][:3]
        print(f"{label:40} {v['impact']:9} {v['id']:28} x{len(v['nodes'])} {nodes}")
with sync_playwright() as p:
    b=p.chromium.launch()
    for theme in ("light","dark"):
        for w in (320,1280):
            ctx=b.new_context(viewport={"width":w,"height":900},bypass_csp=True); pg=ctx.new_page()
            pg.add_init_script(f"try{{localStorage.setItem('jrf-theme','{theme}')}}catch(e){{}}")
            for name in pages:
                pg.goto(f"{base}/{name}"); pg.wait_for_timeout(500)
                run(pg,f"{name} {theme} {w}")
            ctx.close()
    b.close()
print("done")
