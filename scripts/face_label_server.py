"""A small label page for Echo's faces: a text box next to every face (Echo face recognition, 2026-11-18).

    .venv-watch/bin/python scripts/face_label_server.py     then open http://127.0.0.1:8790

Local only: it listens on 127.0.0.1, refuses requests from any other page or host name, and shows faces from data/faces and the photo copies on the
Samsung drive. Type a name and press Enter (or Tab): it is saved at once. "stranger" = someone Echo should never name. A blank box = undo.
Faces Echo matched on its own show a green "Echo thinks: <name>" button: one click confirms it. The page regroups after every few labels.
"""
from __future__ import annotations

import json
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import face_scan as F  # noqa: E402

PORT = 8790
HOST = f"127.0.0.1:{PORT}"
CROP = re.compile(r"^(?:[0-9a-f]{16}-\d{1,2}|(?:cam|pet)-[A-Za-z0-9_-]{1,80})\.jpg$")
SHA = re.compile(r"^[0-9a-f]{16}$")

PAGE = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>Who is who</title>
<style>
:root{color-scheme:dark light;--bg:#14161a;--fg:#eceff4;--mut:#9aa3b2;--card:#1f232b;--ok:#2e7d4f;--line:#2f3541;--acc:#7cc4ff}
@media (prefers-color-scheme:light){:root{--bg:#f6f7f9;--fg:#1b1f27;--mut:#5b6472;--card:#fff;--ok:#2e7d4f;--line:#d9dde3;--acc:#0b63c5}}
body{margin:0;background:var(--bg);color:var(--fg);font:16px system-ui,sans-serif}
header{position:sticky;top:0;background:var(--bg);border-bottom:1px solid var(--line);padding:12px 16px;z-index:2}
h1{font-size:20px;margin:0 0 6px}.bar{display:flex;flex-wrap:wrap;gap:8px 16px;color:var(--mut);font-size:14px}
.pill{background:var(--card);border:1px solid var(--line);border-radius:999px;padding:2px 10px}
main{padding:8px 16px 60px;max-width:1200px;margin:auto}
section{margin:22px 0}.gh{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-bottom:8px}.gh h2{font-size:17px;margin:0}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:12px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:8px}
.card.done{border-color:var(--ok)}.card img{width:100%;aspect-ratio:1;object-fit:cover;border-radius:8px;display:block;cursor:zoom-in}
input{width:100%;box-sizing:border-box;margin-top:6px;padding:8px;border-radius:8px;border:1px solid var(--line);background:var(--bg);color:var(--fg);font-size:16px}
button{padding:7px 10px;border-radius:8px;border:1px solid var(--line);background:var(--card);color:var(--fg);font-size:14px;cursor:pointer}
button.guess{width:100%;margin-top:6px;border-color:var(--ok);color:var(--fg)}.mut{color:var(--mut);font-size:13px}
.group input{max-width:240px;margin:0}#big{position:fixed;inset:0;background:#000d;display:none;align-items:center;justify-content:center;z-index:5}#big img{max-width:92vw;max-height:92vh;border-radius:8px}
</style>
<header><h1>Who is who <button onclick="tab('face')">People</button> <button onclick="tab('pet')">Cats &amp; pets (camera + photos)</button></h1><div class=bar id=bar></div></header><main id=main>Loading...</main><div id=big onclick="this.style.display='none'"><img id=bigimg></div>
<datalist id=names></datalist>
<script>
const $=s=>document.querySelector(s);let S=null,dirty=0,FAM=location.hash==='#pets'?'pet':'face';
const api=(p,b)=>fetch(p,b?{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify(b)}:{}).then(r=>r.json());
const esc=t=>String(t).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
async function load(){S=await api('/api/state'+(FAM==='pet'?'?fam=pet':''));draw()}
function tab(f){FAM=f;location.hash=f==='pet'?'pets':'faces';load()}
function card(f,gname){const g=(f.by!=='owner'&&gname)?`<button class=guess data-n="${esc(gname)}" onclick="save(${f.id},this.dataset.n,this)">Echo thinks: ${esc(gname)} &#10003;</button>`:'';
 return `<div class="card ${f.by==='owner'?'done':''}" id=c${f.id}><img src="/crops/${f.crop}" onclick="zoom('${f.photo}')" title="Click to see the whole photo">${g}
 <input list=names placeholder="${f.by==='owner'?'':'who is this?'}" value="${f.by==='owner'?esc(f.label||''):''}" onkeydown="if(event.key==='Enter'){save(${f.id},this.value,this);this.blur()}" onchange="save(${f.id},this.value,this)"></div>`}
function draw(){
 $('#names').innerHTML=S.names.map(x=>`<option value="${esc(x.n)}" label="${esc(x.n+(x.r?' - '+x.r:''))}">`).join('')+'<option value="stranger" label="stranger - someone Echo should not name">';
 $('#bar').innerHTML=`<span class=pill>${S.total} faces in ${S.photos} photos</span><span class=pill>${S.labelled} named by you</span><span class=pill>${S.guessed} matched by Echo (please confirm)</span><span class=pill>${S.unknown} unknown</span>`+
  S.people.map(p=>`<span class=pill>${esc(p.name)}: ${p.faces}</span>`).join('')+'<span class=pill>Not seen yet: '+S.names.filter(x=>!S.people.some(p=>p.name===x.n)).map(x=>esc(x.n)).join(', ')+'</span>';
 let h='';
 for(const g of S.groups){const nm=g.name,un=g.faces.filter(f=>f.by!=='owner').length;
  h+=`<section class=group><div class=gh><h2>${nm?esc(nm)+(S.relation[nm]?' <span class=mut>('+esc(S.relation[nm])+')</span>':''):'Not named yet (group '+g.id+')'}</h2><span class=mut>${g.faces.length} face${g.faces.length>1?'s':''}${un?`, ${un} to confirm`:' - all confirmed'}</span>`+
  (un&&!nm?`<input list=names placeholder="name this whole group" onkeydown="if(event.key==='Enter'){saveGroup(${g.id},this.value)}">`:'')+
  (un&&nm?`<button data-n="${esc(nm)}" onclick="saveGroup(${g.id},this.dataset.n)">Confirm all as ${esc(nm)}</button>`:'')+`</div><div class=grid>${g.faces.map(f=>card(f,nm)).join('')}</div></section>`}
 $('#main').innerHTML=h}
async function save(id,name,el){await api('/api/label',{face:id,name});dirty++;const c=$('#c'+id);if(c){c.classList.toggle('done',!!name.trim());}
 if(dirty>=5){dirty=0;await api('/api/regroup'+(FAM==='pet'?'?fam=pet':''),{})}; await load()}
async function saveGroup(id,name){await api('/api/label_group',{group:id,name});dirty=0;await api('/api/regroup'+(FAM==='pet'?'?fam=pet':''),{});await load()}
function zoom(sha){$('#bigimg').src='/photo/'+sha;$('#big').style.display='flex'}
load();
</script>"""


def state(fam: str = "face") -> dict:
    c = F.db()
    people = {r[0]: (r[1], r[2]) for r in c.execute("SELECT id, name, kind FROM people")}
    relation = {r[0]: r[1] for r in c.execute("SELECT name, relation FROM people WHERE name IS NOT NULL AND relation IS NOT NULL")}
    srcs = [x for x in F.FAMILIES[fam] if not x.startswith("seed")]
    faces = c.execute(f"SELECT id, photo, crop, person, sim, by FROM faces WHERE source IN ({','.join('?' * len(srcs))}) ORDER BY score*w DESC", srcs).fetchall()
    groups: dict[int, dict] = {}
    for fid, photo, crop, pid, sim, by in faces:
        name, kind = people.get(pid, (None, "unknown"))
        g = groups.setdefault(pid or 0, {"id": pid or 0, "name": name, "kind": kind, "faces": []})
        g["faces"].append({"id": fid, "photo": photo[:16], "crop": crop, "by": by, "sim": sim, "label": name or ("stranger" if kind == "stranger" else "")})
    ordered = sorted(groups.values(), key=lambda g: (g["name"] is None, -sum(1 for f in g["faces"] if f["by"] != "owner"), -len(g["faces"])))
    # a group that is entirely named and confirmed goes last, the ones needing a look first
    ordered.sort(key=lambda g: all(f["by"] == "owner" for f in g["faces"]))
    return {"total": len(faces), "photos": len({f[1] for f in faces}),
            "labelled": sum(1 for f in faces if f[5] == "owner"),
            "guessed": sum(1 for f in faces if f[5] != "owner" and people.get(f[3], (None,))[0]),
            "unknown": sum(1 for f in faces if f[5] != "owner" and not people.get(f[3], (None,))[0]),
            "names": [{"n": n, "r": relation.get(n, "")} for n in sorted({n for n, _ in people.values() if n})],
            "people": [{"name": n, "faces": sum(1 for f in faces if f[3] == i)} for i, (n, k) in people.items() if n and any(f[3] == i for f in faces)],
            "relation": relation, "groups": ordered}


class H(BaseHTTPRequestHandler):
    def _ok(self) -> bool:
        origin = self.headers.get("Origin")
        if self.headers.get("Host") != HOST or (origin and origin != f"http://{HOST}"):
            self.send_error(403)
            return False
        return True

    def _send(self, body: bytes, ctype: str = "application/json") -> None:
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        if not self._ok():
            return
        if self.path == "/":
            return self._send(PAGE.encode(), "text/html; charset=utf-8")
        if self.path == "/api/state":
            return self._send(json.dumps(state()).encode())
        if self.path == "/api/state?fam=pet":
            return self._send(json.dumps(state("pet")).encode())
        if m := re.fullmatch(r"/crops/([^/]+)", self.path):
            f = F.OUT / "crops" / m.group(1)
            if CROP.match(m.group(1)) and f.is_file():
                return self._send(f.read_bytes(), "image/jpeg")
        if m := re.fullmatch(r"/photo/([0-9a-f]{16})", self.path):
            f = next(iter((F.DATA / "derived" / "photos" / "view-v1").glob(f"{m.group(1)}.*")), None)
            if f and SHA.match(m.group(1)):
                return self._send(f.read_bytes(), "image/jpeg")
        self.send_error(404)

    def do_POST(self):  # noqa: N802
        if not self._ok():
            return
        try:
            body = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 4096)) or b"{}")
            c = F.db()
            if self.path == "/api/label":
                F.label_face(c, int(body["face"]), str(body.get("name", "")))
            elif self.path == "/api/label_group":
                F.name_group(c, int(body["group"]), str(body.get("name", "")).strip()[:60])
            elif self.path in ("/api/regroup", "/api/regroup?fam=pet"):
                F.regroup(c, "pet" if "pet" in self.path else "face")
            else:
                return self.send_error(404)
            self._send(b'{"ok":true}')
        except (ValueError, KeyError, TypeError):
            self.send_error(400)

    def log_message(self, *a):  # quiet
        pass


if __name__ == "__main__":
    print(f"Face label page: http://{HOST}  (Ctrl+C to stop)")
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
