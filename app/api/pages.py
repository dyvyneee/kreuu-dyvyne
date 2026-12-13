"""Branded pages served by the API: the connect page and simple result pages."""
from __future__ import annotations

import html
import json

FONTS = ('<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/@fontsource-variable/unbounded/index.css">'
         '<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/@fontsource-variable/geist/index.css">')

BASE_CSS = """
:root{--night:#100F2A;--ink:#F3F0FF;--muted:#A9A5D6;--lime:#B8F34A;--card:rgba(255,255,255,.06);
--line:rgba(255,255,255,.12);--ai:linear-gradient(120deg,#35C8FF,#7657FF 55%,#D94BFF)}
*{box-sizing:border-box}html,body{margin:0;min-height:100%;background:var(--night);color:var(--ink);
font:16px/1.6 'Geist Variable',system-ui,sans-serif}
body{min-height:100vh;display:grid;place-items:center;padding:28px 18px;overflow-x:hidden}
canvas.sky{position:fixed;inset:0;z-index:0;pointer-events:none}
.glow{position:fixed;width:620px;height:620px;border-radius:50%;filter:blur(120px);opacity:.35;z-index:0;pointer-events:none}
.g1{background:#7657FF;top:-220px;left:-160px}.g2{background:#0E6B4A;bottom:-260px;right:-180px}
main{position:relative;z-index:1;width:100%;max-width:560px}
.brand{display:flex;align-items:center;gap:10px;font:600 20px 'Unbounded Variable',sans-serif;letter-spacing:.04em;margin-bottom:26px}
.brand i{width:12px;height:12px;border-radius:4px;background:var(--ai);box-shadow:0 0 18px #7657FF}
h1{font:500 clamp(1.7rem,6vw,2.4rem)/1.1 'Unbounded Variable',sans-serif;letter-spacing:-.03em;margin:0 0 10px}
p{margin:0 0 14px;color:var(--muted)}
.card{background:var(--card);border:1px solid var(--line);border-radius:24px;padding:22px;backdrop-filter:blur(14px)}
a{color:inherit}:focus-visible{outline:3px solid var(--lime);outline-offset:3px;border-radius:10px}
"""

STARS_JS = """
(()=>{const c=document.querySelector('canvas.sky');if(!c)return;const x=c.getContext('2d');let w,h,s=[];
const reduce=matchMedia('(prefers-reduced-motion: reduce)').matches;
function size(){w=c.width=innerWidth*devicePixelRatio;h=c.height=innerHeight*devicePixelRatio;
s=Array.from({length:140},()=>({x:Math.random()*w,y:Math.random()*h,r:Math.random()*1.4+.3,t:Math.random()*6}))}
function draw(t){x.clearRect(0,0,w,h);for(const p of s){const a=.35+.35*Math.sin(t/900+p.t);
x.fillStyle=`rgba(230,228,255,${a})`;x.beginPath();x.arc(p.x,p.y,p.r*devicePixelRatio,0,7);x.fill()}
if(!reduce)requestAnimationFrame(draw)}addEventListener('resize',size);size();requestAnimationFrame(draw)})();
"""


def connect_page(view: dict, api_base: str = "") -> str:
    v = json.dumps(view)
    p = view["persona"]
    group = html.escape(view.get("group_name") or "your group")
    primary = view.get("platform", "discord")
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Add KREUU to {group}</title>
<meta property="og:title" content="Add KREUU to {group}">
<meta property="og:description" content="{html.escape(p['emoji'] + ' ' + p['name'] + ': ' + p['tagline'])}">
<meta property="og:image" content="{api_base}/static/avatars/{p['key']}.png">
<meta name="theme-color" content="#100F2A">{FONTS}
<style>{BASE_CSS}
.persona{{display:flex;gap:16px;align-items:center;margin:20px 0 18px}}
.persona img{{width:78px;height:78px;border-radius:22px;box-shadow:0 12px 40px -10px {p['colour'][1]}}}
.persona b{{display:block;font:600 1.15rem 'Unbounded Variable',sans-serif}}
.persona span{{color:var(--muted);font-size:.95rem}}
.chips{{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 20px;padding:0;list-style:none}}
.chips li{{font-size:.82rem;padding:5px 11px;border-radius:99px;border:1px solid var(--line);color:#DCD8FF}}
.btns{{display:grid;gap:12px}}
.btn{{display:flex;align-items:center;justify-content:center;gap:10px;padding:15px 18px;border-radius:16px;
font-weight:600;text-decoration:none;font-size:1.02rem;transition:transform .15s,box-shadow .15s}}
.btn:hover{{transform:translateY(-1px)}}
.btn svg{{width:22px;height:22px}}
.discord{{background:#5865F2;color:#fff;box-shadow:0 14px 34px -14px #5865F2}}
.telegram{{background:#229ED9;color:#fff;box-shadow:0 14px 34px -14px #229ED9}}
.secondary{{background:transparent;border:1px solid var(--line);box-shadow:none;color:var(--ink)}}
.off{{opacity:.45;pointer-events:none}}
.status{{display:flex;align-items:center;gap:10px;margin:18px 0 0;padding:12px 14px;border-radius:14px;background:rgba(0,0,0,.25);font-size:.95rem}}
.dot{{width:10px;height:10px;border-radius:50%;background:#FFC857;box-shadow:0 0 0 0 #FFC857;animation:pulse 1.6s infinite}}
.ok .dot{{background:var(--lime);animation:none;box-shadow:0 0 14px var(--lime)}}
@keyframes pulse{{70%{{box-shadow:0 0 0 10px transparent}}}}
.alt{{display:grid;grid-template-columns:1fr auto;gap:18px;align-items:center;margin-top:18px}}
.code{{display:flex;gap:8px;align-items:center;margin-top:6px}}
code{{font:600 1rem ui-monospace,monospace;background:rgba(255,255,255,.08);padding:8px 12px;border-radius:10px;letter-spacing:.06em}}
button{{font:inherit;cursor:pointer;border:1px solid var(--line);background:transparent;color:var(--ink);padding:8px 12px;border-radius:10px}}
#qr{{background:#fff;padding:8px;border-radius:14px;width:112px;height:112px}}
#qr img,#qr canvas{{width:96px!important;height:96px!important}}
small{{color:var(--muted);font-size:.82rem}}
.done h1{{background:var(--ai);-webkit-background-clip:text;background-clip:text;color:transparent}}
@media(max-width:480px){{.alt{{grid-template-columns:1fr}}#qr{{display:none}}}}
</style></head><body>
<canvas class="sky" aria-hidden="true"></canvas><div class="glow g1"></div><div class="glow g2"></div>
<main><div class="brand"><i></i>KREUU</div>
<section class="card" id="card">
  <h1 id="title">Your KREUU is ready</h1>
  <p id="sub">Add it to <b style="color:var(--ink)">{group}</b>. It takes about 20 seconds.</p>
  <div class="persona"><img src="/static/avatars/{p['key']}.png" alt="">
    <div><b>{html.escape(p['emoji'] + ' ' + p['name'])}</b><span>{html.escape(p['tagline'])}</span></div></div>
  <ul class="chips" id="chips"></ul>
  <div class="btns" id="btns"></div>
  <div class="status" id="status" role="status" aria-live="polite"><span class="dot"></span><span id="statusText">Waiting for KREUU to join your group…</span></div>
  <div class="alt">
    <div><small>Already added KREUU? Type this in your group:</small>
      <div class="code"><code id="code">@KREUU connect {html.escape(view['setup_id'])}</code><button type="button" id="copy">Copy</button></div>
      <small id="scan" style="display:block;margin-top:10px">On your phone? Scan to open this page there.</small></div>
    <div id="qr" aria-label="QR code for this page"></div>
  </div>
</section>
<p style="text-align:center;margin-top:18px"><small>Your group's memory stays inside your group. <a href="https://kreuu.org/#/privacy">Privacy</a></small></p>
</main>
<script src="https://cdnjs.cloudflare.com/ajax/libs/qrcodejs/1.0.0/qrcode.min.js"></script>
<script>
const V={v};
{STARS_JS}
const ICON={{discord:'<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M20.3 4.4A19.8 19.8 0 0 0 15.4 3l-.6 1.3a18.4 18.4 0 0 0-5.6 0L8.6 3a19.7 19.7 0 0 0-4.9 1.5C.5 9.2-.3 13.8.1 18.3a19.9 19.9 0 0 0 6 3l1.3-2.1a12.9 12.9 0 0 1-2-1l.5-.4a14.2 14.2 0 0 0 12.2 0l.5.4c-.6.4-1.3.7-2 1l1.3 2.1a19.8 19.8 0 0 0 6-3c.5-5.2-.8-9.7-3.6-13.9ZM8.5 15.6c-1.2 0-2.2-1.1-2.2-2.4s1-2.4 2.2-2.4 2.2 1.1 2.2 2.4-1 2.4-2.2 2.4Zm7 0c-1.2 0-2.2-1.1-2.2-2.4s1-2.4 2.2-2.4 2.2 1.1 2.2 2.4-1 2.4-2.2 2.4Z"/></svg>',
telegram:'<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M21.9 4.3 18.7 19.5c-.2 1-.9 1.3-1.7.8l-4.9-3.6-2.4 2.3c-.3.3-.5.5-1 .5l.3-5 9.2-8.3c.4-.4-.1-.6-.6-.2L6.2 13.2l-4.9-1.5c-1-.3-1.1-1 .2-1.5L20.6 2.8c.9-.3 1.6.2 1.3 1.5Z"/></svg>'}};
const btn=(app,label,url)=>{{const ok=!/not-configured/.test(url);return '<a class="btn '+app+(ok?'':' off')+'" href="'+(ok?'/go/'+V.setup_id+'/'+app:'#')+'" rel="noopener">'+ICON[app]+label+(ok?'':' (coming soon)')+'</a>'}};
const apps=V.platform==='telegram'?['telegram','discord']:['discord','telegram'];
document.getElementById('btns').innerHTML=apps.map((a,i)=>btn(a,(i?'Or add to ':'Add to ')+(a==='discord'?'Discord':'Telegram'),V[a+'_url']).replace(i?'class="btn ':'class="btn ',i?'class="btn secondary ':'class="btn ')).join('');
const speak={{smart:'Joins in when useful',mention:'Speaks when mentioned',decisions:'Offers to log decisions',always:'Chatty'}}[V.speak]||'Joins in when useful';
document.getElementById('chips').innerHTML=['🧠 '+speak, V.memory?'🔒 Memory: this group only':'🙈 Memory off'].map(t=>'<li>'+t+'</li>').join('');
document.getElementById('copy').onclick=async e=>{{try{{await navigator.clipboard.writeText(document.getElementById('code').textContent);e.target.textContent='Copied ✓'}}catch(_){{e.target.textContent='Select & copy'}}}};
try{{new QRCode(document.getElementById('qr'),{{text:location.href.split('?')[0],width:96,height:96,colorDark:'#100F2A',colorLight:'#ffffff'}})}}catch(_){{document.getElementById('qr').remove();document.getElementById('scan').remove()}}
function done(s,party){{const st=document.getElementById('status');st.classList.add('ok');
document.querySelector('.alt').hidden=true;
document.getElementById('btns').innerHTML=s.open_url?'<a class="btn '+(s.platform==='telegram'?'telegram':'discord')+'" href="'+s.open_url+'">'+ICON[s.platform==='telegram'?'telegram':'discord']+'Open your group</a>':'';
document.getElementById('statusText').textContent='Connected'+(s.connected_to?' to '+s.connected_to:'')+'. Say “@KREUU help” in your group to start.';
document.getElementById('card').classList.add('done');document.getElementById('title').textContent='KREUU is in 🎉';
document.getElementById('sub').innerHTML='Go back to your group and mention <b style="color:var(--ink)">@KREUU</b>. It already knows your settings.';if(party)burst()}}
function burst(){{if(matchMedia('(prefers-reduced-motion: reduce)').matches)return;const c=document.createElement('canvas');c.className='sky';c.style.zIndex=5;document.body.append(c);
const x=c.getContext('2d');c.width=innerWidth;c.height=innerHeight;const cols=['#35C8FF','#7657FF','#D94BFF','#B8F34A','#FFC857'];
const P=Array.from({{length:120}},()=>({{x:innerWidth/2,y:innerHeight/2.6,vx:(Math.random()-.5)*12,vy:Math.random()*-12-2,c:cols[Math.random()*5|0],r:Math.random()*4+2}}));let f=0;
(function t(){{x.clearRect(0,0,c.width,c.height);for(const p of P){{p.x+=p.vx;p.y+=p.vy;p.vy+=.35;x.fillStyle=p.c;x.fillRect(p.x,p.y,p.r,p.r*1.6)}}if(++f<110)requestAnimationFrame(t);else c.remove()}})()}}
let n=0;async function poll(){{try{{const r=await fetch('/api/v1/setups/'+V.setup_id);const s=await r.json();if(s.status==='connected'){{done(s,true);return}}}}catch(_){{}}
if(++n<400)setTimeout(poll,n<40?3000:8000)}}
V.status==='connected'?done(V,/connected=1/.test(location.search)):poll();
</script></body></html>"""


def message_page(title: str, text: str, ok: bool = True) -> str:
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{html.escape(title)}</title>{FONTS}
<style>{BASE_CSS}</style></head><body><canvas class="sky" aria-hidden="true"></canvas>
<div class="glow g1"></div><div class="glow g2"></div>
<main style="text-align:center"><div class="brand" style="justify-content:center"><i></i>KREUU</div>
<div class="card"><h1>{html.escape(title)}</h1><p>{text}</p>
<p><a href="https://kreuu.org/#/get-started" style="color:var(--lime)">{'Back to KREUU' if ok else 'Get a new link'}</a></p></div></main>
<script>{STARS_JS}</script></body></html>"""


def admin_html() -> str:
    """Private dashboard: everyone who signed up, set up a group, gave feedback or needs support."""
    return """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">
<title>KREUU admin</title>""" + FONTS + """
<style>
:root{--ink:#17162F;--muted:#5A6450;--line:#E1ECD3;--lime:#E2F7B5;--bg:#F6FBEF}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 'Geist Variable',system-ui,sans-serif}
header{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:18px 24px;background:#fff;border-bottom:1px solid var(--line)}
h1{font:600 1.15rem 'Unbounded Variable',sans-serif;margin:0}
main{max-width:1200px;margin:0 auto;padding:24px}
.login{max-width:380px;margin:12vh auto;background:#fff;border-radius:20px;padding:28px;box-shadow:0 0 0 1px var(--line)}
input{font:inherit;width:100%;padding:12px 14px;border:1.5px solid var(--line);border-radius:12px;margin:10px 0}
button,.btn{font:inherit;font-weight:600;cursor:pointer;border:0;border-radius:12px;padding:10px 16px;background:var(--ink);color:var(--lime);text-decoration:none;display:inline-block}
.btn.light{background:#fff;color:var(--ink);box-shadow:0 0 0 1px var(--line)}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:12px;margin-bottom:18px}
.card{background:#fff;border-radius:16px;padding:16px;box-shadow:0 0 0 1px var(--line)}
.card b{display:block;font:600 1.7rem 'Unbounded Variable',sans-serif}.card span{color:var(--muted);font-size:.88rem}
.note{padding:12px 16px;border-radius:12px;margin-bottom:12px;font-size:.92rem}.warn{background:#FFF4E5;color:#7A4A00}.ok{background:#E9F8E1;color:#2F5D24}
nav.tabs{display:flex;flex-wrap:wrap;gap:6px;margin:8px 0 14px}
nav.tabs button{background:#fff;color:var(--ink);box-shadow:0 0 0 1px var(--line)}nav.tabs button[aria-selected=true]{background:var(--ink);color:var(--lime)}
.panel{background:#fff;border-radius:16px;box-shadow:0 0 0 1px var(--line);overflow:auto}
table{border-collapse:collapse;width:100%;font-size:.9rem}th,td{text-align:left;padding:10px 12px;border-bottom:1px solid var(--line);vertical-align:top}
th{position:sticky;top:0;background:#FBFEF6;font-weight:600}td.long{max-width:420px;white-space:pre-wrap}
.bar{display:flex;justify-content:space-between;align-items:center;gap:10px;padding:12px;border-bottom:1px solid var(--line)}
.err{color:#B42318}
</style></head><body>
<header><h1>KREUU admin</h1><div><button class="light" id="refresh" hidden>Refresh</button> <button class="light" id="out" hidden>Sign out</button></div></header>
<div id="login" class="login"><h2 style="margin:0 0 6px;font:600 1.1rem 'Unbounded Variable',sans-serif">Sign in</h2>
<p style="color:#5A6450;margin:0">Enter the admin password (KREUU_ADMIN_KEY in Railway).</p>
<form id="f"><input id="k" type="password" autocomplete="current-password" placeholder="Admin password" required><button>Open dashboard</button></form>
<p class="err" id="e" role="alert"></p></div>
<main id="app" hidden></main>
<script>
const $=s=>document.querySelector(s); let KEY=sessionStorage.getItem('kreuu-admin')||'';
const esc=v=>String(v??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const when=t=>t?new Date(t*1000).toLocaleString('en-GB',{day:'2-digit',month:'short',hour:'2-digit',minute:'2-digit'}):'';
async function load(){ const r=await fetch('/api/v1/admin/summary',{headers:{'x-admin-key':KEY}}); const d=await r.json();
  if(!r.ok){ $('#e').textContent=d.error||'Could not sign in.'; sessionStorage.removeItem('kreuu-admin'); $('#login').hidden=false; $('#app').hidden=true; return; }
  sessionStorage.setItem('kreuu-admin',KEY); $('#login').hidden=true; $('#app').hidden=false; $('#refresh').hidden=$('#out').hidden=false; render(d); }
const TABS=[['waitlist','Waitlist',r=>[r.email,r.data.name,r.data.app,r.data.source,when(r.created_at)],['Email','Name','App','From','When']],
 ['setups','Group setups',r=>[r.email,r.group_name,r.platform,r.persona,r.status+(r.group_key?' ('+r.group_key+')':''),when(r.created_at)],['Email','Group','App','Personality','Status','When']],
 ['feedback','Feedback & reviews',r=>[r.email,r.data.rating,r.data.message,when(r.created_at)],['Email','Rating','Message','When']],
 ['support','Support escalations',r=>[r.email,r.data.last_message,r.data.transcript,when(r.created_at)],['Email','Last message','Conversation','When']],
 ['partner','Partners',r=>[r.email,r.data.name,r.data.organisation,r.data.message,when(r.created_at)],['Email','Name','Organisation','Message','When']],
 ['users','Accounts',r=>[r.email,r.name,when(r.created_at)],['Email','Name','When']]];
function render(d){ const c=d.counts;
  const store=d.storage.startsWith('persistent')||d.storage==='local'?'':`<div class="note warn">⚠️ Storage is ${esc(d.storage)}</div>`;
  const alerts=`<div class="note ${d.alerts.email&&d.alerts.sheet?'ok':'warn'}">Alerts: email to hello@kreuu.org is <b>${d.alerts.email?'on':'off'}</b> · Google Sheet is <b>${d.alerts.sheet?'on':'off'}</b>${d.alerts.email&&d.alerts.sheet?'':' (see ADMIN.md to switch on)'}</div>`;
  $('#app').innerHTML=store+alerts+`<div class="cards">${[['waitlist','On the waitlist'],['setups','Groups set up'],['groups','Groups connected'],['feedback','Feedback & reviews'],['support','Support escalations'],['partner','Partner requests'],['users','Accounts']].map(([k,l])=>`<div class="card"><b>${c[k]||0}</b><span>${l}</span></div>`).join('')}</div>
  <nav class="tabs" role="tablist">${TABS.map(([k,l],i)=>`<button role="tab" data-t="${k}" aria-selected="${i?'false':'true'}">${l}</button>`).join('')}<button role="tab" data-t="usage" aria-selected="false">Groups & today's usage</button><button role="tab" data-t="removed" aria-selected="false">Removed groups (${(d.removed||[]).length})</button></nav><div class="panel" id="p"></div>`;
  const show=k=>{ document.querySelectorAll('[role=tab]').forEach(b=>b.setAttribute('aria-selected',b.dataset.t===k));
    if(k==='removed'){ const day=t=>new Date(t*1000).toLocaleDateString();
      $('#p').innerHTML=`<div class="bar"><b>Groups that removed KREUU</b><span>All their data is deleted ${d.removed_days} days after removal, unless KREUU is added back.</span></div><table><tr><th>Group</th><th>Removed</th><th>Data deleted on</th></tr>${(d.removed||[]).map(r=>`<tr><td>${esc(r.group_key)}</td><td>${day(r.removed_at)}</td><td>${day(r.delete_after)}</td></tr>`).join('')||'<tr><td colspan=3>None. KREUU is in every group it was added to.</td></tr>'}</table>`; return; }
    if(k==='usage'){ const used=Object.fromEntries(d.usage_today);
      $('#p').innerHTML=`<div class="bar"><b>Groups</b><span>Daily limit: ${d.daily_limit||'none'} AI replies per group</span></div><table><tr><th>Group</th><th>Name</th><th>Personality</th><th>Mode</th><th>Used today</th></tr>${d.groups.map(g=>`<tr><td>${esc(g.group_key)}</td><td>${esc(g.name)}</td><td>${esc(g.personality)}</td><td>${esc(g.mode)}</td><td>${used[g.group_key]||0}</td></tr>`).join('')||'<tr><td colspan=5>No groups yet.</td></tr>'}</table>`; return; }
    const [key,label,row,head]=TABS.find(t=>t[0]===k); const list=d[key]||[];
    $('#p').innerHTML=`<div class="bar"><b>${label} (${list.length})</b><a class="btn light" href="/api/v1/admin/export/${key}.csv?key=${encodeURIComponent(KEY)}">Download CSV</a></div>
      <table><tr>${head.map(h=>`<th>${h}</th>`).join('')}</tr>${list.map(r=>`<tr>${row(r).map((v,i)=>`<td class="${String(v).length>60?'long':''}">${esc(v)}</td>`).join('')}</tr>`).join('')||`<tr><td colspan=${head.length}>Nothing yet.</td></tr>`}</table>`; };
  document.querySelectorAll('[role=tab]').forEach(b=>b.onclick=()=>show(b.dataset.t)); show('waitlist'); }
$('#f').onsubmit=e=>{e.preventDefault(); KEY=$('#k').value; $('#e').textContent=''; load();};
$('#refresh').onclick=load; $('#out').onclick=()=>{sessionStorage.removeItem('kreuu-admin'); location.reload();};
if(KEY) load();
</script></body></html>"""
