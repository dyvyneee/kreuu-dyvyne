"""The KREUU team site: private console for the people who build KREUU.

Served only on KREUU_ADMIN_HOST (e.g. admin.kreuu.org) when that's set. Team members sign in
with a 6-digit code sent to an email on KREUU_ADMIN_EMAILS. Every action is logged.
"""

FONTS = ('<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/@fontsource-variable/unbounded/index.css">'
         '<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/@fontsource-variable/geist/index.css">')

TEAM_HTML = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex,nofollow">
<title>KREUU team</title>""" + FONTS + r"""
<style>
:root{--night:#17162F;--night2:#22204A;--ink:#17162F;--muted:#5E6656;--line:#E3EBD8;--lime:#C8F270;--leaf:#2F5D24;
  --paper:#F7FAF2;--warn:#8A4B00;--warnbg:#FFF3E0;--bad:#9B2C1F;--badbg:#FDE7E3;--okbg:#E7F6DC}
*{box-sizing:border-box}html,body{margin:0}body{background:var(--paper);color:var(--ink);font:15px/1.5 'Geist Variable',system-ui,sans-serif}
a{color:inherit}button,input,select,textarea{font:inherit}
.top{background:var(--night);color:#EDEBFF;display:flex;align-items:center;gap:14px;padding:14px clamp(14px,3vw,28px);position:sticky;top:0;z-index:5}
.top h1{font:600 1.05rem 'Unbounded Variable',sans-serif;margin:0;letter-spacing:-.01em}.top h1 b{color:var(--lime);font-weight:600}
.top .me{margin-left:auto;font-size:.85rem;color:#BDB9E6}.top button{background:transparent;color:#EDEBFF;border:1px solid #3D3A70;border-radius:10px;padding:6px 11px;cursor:pointer}
main{max-width:1280px;margin:0 auto;padding:clamp(14px,3vw,28px)}
.login{max-width:400px;margin:10vh auto;background:#fff;border-radius:22px;padding:30px;box-shadow:0 0 0 1px var(--line),0 30px 70px -45px rgba(23,22,47,.5)}
.login h2{font:600 1.3rem 'Unbounded Variable',sans-serif;margin:0 0 6px}.login p{color:var(--muted);margin:0 0 16px}
.in{width:100%;padding:12px 14px;border:1.5px solid var(--line);border-radius:12px;background:#fff}
.in:focus{outline:2px solid #7657FF;outline-offset:1px;border-color:transparent}
.code{font:600 1.4rem ui-monospace,monospace;letter-spacing:.35em;text-align:center}
.btn{display:inline-flex;align-items:center;gap:6px;border:0;border-radius:11px;padding:9px 14px;font-weight:600;cursor:pointer;background:var(--night);color:var(--lime);text-decoration:none;white-space:nowrap}
.btn.light{background:#fff;color:var(--ink);box-shadow:0 0 0 1px var(--line)}.btn.danger{background:var(--badbg);color:var(--bad)}
.btn.small{padding:6px 10px;font-size:.82rem;border-radius:9px}.btn:disabled{opacity:.5;cursor:default}
.row{display:flex;gap:8px;flex-wrap:wrap;margin-top:12px}.msg{min-height:1.4em;font-size:.9rem;color:var(--muted);margin-top:10px}.msg.err{color:var(--bad)}
.alerts{display:grid;gap:8px;margin-bottom:16px}.alert{padding:10px 14px;border-radius:12px;font-size:.9rem;background:var(--warnbg);color:var(--warn)}
.alert b{font-weight:650}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:10px;margin-bottom:18px}
.card{background:#fff;border-radius:16px;padding:14px 16px;box-shadow:0 0 0 1px var(--line);text-align:left;border:0;cursor:pointer;color:inherit}
.card b{display:block;font:600 1.6rem 'Unbounded Variable',sans-serif;line-height:1.2}.card span{color:var(--muted);font-size:.85rem}
.card.hot{box-shadow:0 0 0 2px #F0A35E}.card.hot b{color:var(--warn)}
.bar{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:10px}
.tabs{display:flex;gap:4px;flex-wrap:wrap}.tabs button{border:0;background:transparent;padding:8px 12px;border-radius:10px;cursor:pointer;color:var(--muted);font-weight:600}
.tabs button[aria-selected=true]{background:var(--night);color:var(--lime)}
.search{margin-left:auto;min-width:220px;flex:0 1 300px}
.panel{background:#fff;border-radius:16px;box-shadow:0 0 0 1px var(--line);overflow:auto}
.ph{display:flex;justify-content:space-between;align-items:center;gap:10px;padding:12px 14px;border-bottom:1px solid var(--line);flex-wrap:wrap}
.ph p{margin:0;color:var(--muted);font-size:.88rem}
table{border-collapse:collapse;width:100%;font-size:.88rem}th,td{text-align:left;padding:10px 12px;border-bottom:1px solid var(--line);vertical-align:top}
th{background:#FBFDF7;font-weight:600;position:sticky;top:0}tr:last-child td{border-bottom:0}
td.long{max-width:380px;white-space:pre-wrap;word-break:break-word}td .sub{display:block;color:var(--muted);font-size:.8rem}
.pill{display:inline-block;border-radius:999px;padding:2px 9px;font-size:.78rem;font-weight:650;background:#EEF0F7}
.pill.connected,.pill.resolved{background:var(--okbg);color:var(--leaf)}.pill.pending,.pill.open{background:var(--warnbg);color:var(--warn)}
.pill.removed,.pill.deleted{background:var(--badbg);color:var(--bad)}.pill.replaced{background:#EEF0F7;color:#555}
.acts{display:flex;gap:6px;flex-wrap:wrap}
details summary{cursor:pointer;color:#5B45D6;font-weight:600}
.toast{position:fixed;left:50%;bottom:22px;transform:translateX(-50%);background:var(--night);color:#fff;padding:10px 16px;border-radius:12px;font-size:.9rem;opacity:0;transition:.2s;pointer-events:none;max-width:90vw}
.toast.on{opacity:1}
.empty{padding:26px;color:var(--muted);text-align:center}
.linkbox{word-break:break-all;background:#F4F0FF;border-radius:10px;padding:8px 10px;font:.82rem ui-monospace,monospace;margin-top:6px}
@media (max-width:700px){.search{margin-left:0;flex:1 1 100%}.top .me{display:none}}
</style></head><body>
<div class="top"><h1>KREUU <b>team</b></h1><span class="me" id="me"></span><button id="refresh" hidden>Refresh</button><button id="out" hidden>Sign out</button></div>
<main>
  <form class="login" id="login" novalidate>
    <h2>Team sign-in</h2>
    <p id="lp">Enter your team email. We'll send you a 6-digit code.</p>
    <div id="s1"><label for="em" class="sr" hidden>Email</label><input class="in" id="em" type="email" autocomplete="email" placeholder="you@kreuu.org">
      <div class="row"><button class="btn">Send code</button></div></div>
    <div id="s2" hidden><input class="in code" id="cd" inputmode="numeric" autocomplete="one-time-code" maxlength="7" placeholder="000000">
      <div class="row"><button class="btn">Sign in</button><button class="btn light" type="button" id="back">Use another email</button></div></div>
    <div class="msg" id="lm" role="status"></div>
    <details style="margin-top:14px"><summary>Use the emergency key</summary>
      <input class="in" id="ky" type="password" placeholder="KREUU_ADMIN_KEY" style="margin-top:8px"><div class="row"><button class="btn light" type="button" id="usekey">Open</button></div></details>
  </form>
  <div id="app" hidden></div>
</main>
<div class="toast" id="toast" role="status"></div>
<script>
const $=s=>document.querySelector(s), $$=s=>[...document.querySelectorAll(s)];
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const when=t=>t?new Date(t*1000).toLocaleString(undefined,{day:'numeric',month:'short',year:'numeric',hour:'2-digit',minute:'2-digit'}):'';
const day=t=>t?new Date(t*1000).toLocaleDateString(undefined,{day:'numeric',month:'short',year:'numeric'}):'';
let TOKEN=sessionStorage.getItem('kreuu-team')||'', KEY=sessionStorage.getItem('kreuu-team-key')||'', D=null, TAB='', Q='';
function toast(t){const e=$('#toast');e.textContent=t;e.classList.add('on');clearTimeout(e._t);e._t=setTimeout(()=>e.classList.remove('on'),3200)}
function hdrs(){const h={'content-type':'application/json'}; if(TOKEN)h.authorization='Bearer '+TOKEN; else if(KEY)h['x-admin-key']=KEY; return h}
async function call(path,body){const r=await fetch(path,{method:body?'POST':'GET',headers:hdrs(),body:body?JSON.stringify(body):undefined});
  let d={};try{d=await r.json()}catch(e){} if(r.status===401){signOut(true);throw new Error(d.error||'Please sign in again.')} if(!r.ok)throw new Error(d.error||'Something went wrong.'); return d}
function signOut(quiet){TOKEN=KEY='';sessionStorage.removeItem('kreuu-team');sessionStorage.removeItem('kreuu-team-key');$('#app').hidden=true;$('#login').hidden=false;$('#out').hidden=$('#refresh').hidden=true;$('#me').textContent='';if(!quiet)toast('Signed out.')}
// ---- sign in
let EMAIL='';
$('#back').onclick=()=>{$('#s2').hidden=true;$('#s1').hidden=false;$('#lm').textContent='';$('#lp').textContent='Enter your team email. We’ll send you a 6-digit code.';$('#em').focus()};
$('#cd').oninput=e=>{if(e.target.value.replace(/\D/g,'').length===6)$('#login').requestSubmit()};
$('#login').onsubmit=async e=>{e.preventDefault();const m=$('#lm');m.className='msg';
  try{ if(!$('#s1').hidden){EMAIL=$('#em').value.trim();m.textContent='Sending…';await call('/api/v1/admin/code',{email:EMAIL});
      $('#s1').hidden=true;$('#s2').hidden=false;$('#lp').textContent='Check '+EMAIL+' for a 6-digit code (it works for 10 minutes).';m.textContent='';$('#cd').focus();}
    else{m.textContent='Checking…';const d=await call('/api/v1/admin/verify',{email:EMAIL,code:$('#cd').value});TOKEN=d.token;sessionStorage.setItem('kreuu-team',TOKEN);m.textContent='';$('#cd').value='';load();}
  }catch(ex){m.className='msg err';m.textContent=ex.message}};
$('#usekey').onclick=()=>{KEY=$('#ky').value;TOKEN='';sessionStorage.setItem('kreuu-team-key',KEY);load()};
$('#out').onclick=async()=>{try{await call('/api/v1/account/signout',{})}catch(e){} signOut()};
$('#refresh').onclick=()=>load();
// ---- load + render
async function load(){try{D=await call('/api/v1/admin/summary');}catch(ex){$('#lm').className='msg err';$('#lm').textContent=ex.message;return}
  $('#login').hidden=true;$('#app').hidden=false;$('#out').hidden=$('#refresh').hidden=false;$('#me').textContent='Signed in as '+D.me;render()}
const TABS=[['complaints','Complaints'],['groups','Groups'],['users','Users'],['reviews','Reviews'],['waitlist','Waitlist'],['partners','Partners'],['removed','Removed'],['activity','Activity'],['health','Health']];
function render(){const c=D.counts,s=D.status;
  const al=[];
  if(!/^persistent|^local/.test(s.storage))al.push('<b>Storage is temporary.</b> Sign-ups are lost on every redeploy. Add a Railway volume at /data.');
  if(!s.email)al.push('<b>Email is off.</b> People can\u2019t get sign-in codes. Set RESEND_API_KEY or BREVO_API_KEY in Railway (see ADMIN.md).');
  else if(/failed/.test(s.email_state||''))al.push('<b>Email problem:</b> '+esc(s.email_state));
  if(/^manual/.test(s.discord_connect))al.push('<b>Discord linking is manual.</b> '+esc(s.discord_connect.replace(/^manual:\s*/,''))+'. Steps are in ADMIN.md.');
  if(/error/i.test(s.telegram))al.push('<b>Telegram:</b> '+esc(s.telegram));
  if(!/online/.test(s.discord))al.push('<b>Discord bot:</b> '+esc(s.discord));
  const cards=[['complaints',c.open_complaints,'Open complaints',c.open_complaints>0],['users',c.accounts,'Verified users'],['groups',c.connected,'Groups with KREUU'],
    ['groups',c.setups-c.connected,'Set up, not added yet'],['reviews',c.feedback,'Reviews & feedback'],['waitlist',c.waitlist,'Waitlist'],['removed',c.removed,'Removed (deleting soon)']];
  if(!TAB)TAB=c.open_complaints?'complaints':'groups';
  $('#app').innerHTML=`${al.length?'<div class="alerts">'+al.map(a=>'<div class="alert">'+a+'</div>').join('')+'</div>':''}
   <div class="cards">${cards.map(([t,n,l,hot])=>`<button class="card${hot?' hot':''}" data-go="${t}"><b>${n||0}</b><span>${l}</span></button>`).join('')}</div>
   <div class="bar"><nav class="tabs" role="tablist">${TABS.map(([k,l])=>`<button role="tab" data-t="${k}" aria-selected="${k===TAB}">${l}</button>`).join('')}</nav>
   <input class="in search" id="q" type="search" placeholder="Search email, group, message…" value="${esc(Q)}"></div><div class="panel" id="p"></div>`;
  $$('[data-t]').forEach(b=>b.onclick=()=>{TAB=b.dataset.t;render()}); $$('[data-go]').forEach(b=>b.onclick=()=>{TAB=b.dataset.go;render()});
  $('#q').oninput=e=>{Q=e.target.value;show()}; show()}
const match=(...v)=>!Q||v.join(' ').toLowerCase().includes(Q.toLowerCase());
function csv(kind){return `<a class="btn light small" href="/api/v1/admin/export/${kind}.csv?${TOKEN?'token='+encodeURIComponent(TOKEN):'key='+encodeURIComponent(KEY)}">Download CSV</a>`}
function table(head,rows,empty){return rows.length?`<table><tr>${head.map(h=>`<th>${h}</th>`).join('')}</tr>${rows.join('')}</table>`:`<div class="empty">${empty}</div>`}
function show(){const p=$('#p');
 if(TAB==='complaints'){const L=D.support.filter(r=>match(r.email,r.data.last_message,r.data.transcript));
  p.innerHTML=`<div class="ph"><p>Help-chat conversations KREUU Support couldn’t solve. Reply by email, then mark them resolved.</p>${csv('support')}</div>`+
   table(['Status','From','Message','When','Actions'],L.map(r=>`<tr><td><span class="pill ${r.data.resolved?'resolved':'open'}">${r.data.resolved?'Resolved':'Open'}</span>${r.data.resolved_by?'<span class="sub">by '+esc(r.data.resolved_by)+'</span>':''}</td>
    <td>${esc(r.email)}</td><td class="long">${esc(r.data.last_message||'')}${r.data.transcript?'<details><summary>Conversation</summary>'+esc(r.data.transcript)+'</details>':''}${r.data.note?'<span class="sub">Note: '+esc(r.data.note)+'</span>':''}</td><td>${when(r.created_at)}</td>
    <td><div class="acts"><a class="btn small" href="mailto:${esc(r.email)}?subject=${encodeURIComponent('About your KREUU question')}">Reply by email</a>
    <button class="btn light small" data-resolve="${r.id}" data-to="${r.data.resolved?0:1}">${r.data.resolved?'Reopen':'Mark resolved'}</button></div></td></tr>`),'No complaints. \u{1F389}');}
 else if(TAB==='groups'){const L=D.groups.filter(g=>match(g.group_name,g.connected_to,g.owner,g.group_key,(g.installer||{}).name));
  p.innerHTML=`<div class="ph"><p>Every group set up on the website. “Added by” is the ${'Discord/Telegram'} account that actually added KREUU. Daily limit: ${D.daily_limit||'none'}.</p>${csv('setups')}</div>`+
   table(['Group','Owner (verified)','Added by','Status','Today','Created','Actions'],L.map(g=>`<tr><td><b>${esc(g.connected_to||g.group_name)}</b><span class="sub">${g.app==='telegram'?'Telegram':'Discord'}${g.connected_to&&g.connected_to!==g.group_name?' · set up as '+esc(g.group_name):''}${g.group_key?' · '+esc(g.group_key):''}</span></td>
    <td>${esc(g.owner)}</td><td>${g.installer&&g.installer.name?esc(g.installer.name)+'<span class="sub">'+esc(g.installer.platform||'')+' id '+esc(g.installer.id||'')+'</span>':'<span class="sub">unknown</span>'}</td>
    <td><span class="pill ${g.delete_after?'removed':g.status}">${g.delete_after?'Removed':esc(g.status)}</span>${g.delete_after?'<span class="sub">deletes '+day(g.delete_after)+'</span>':''}</td>
    <td>${g.used_today}${D.daily_limit?' / '+D.daily_limit:''}<span class="sub">${g.messages.toLocaleString()} msgs</span></td><td>${day(g.created_at)}</td>
    <td><div class="acts"><button class="btn small" data-link="${g.setup_id}">Dashboard link</button>${g.group_key&&g.status!=='deleted'?`<button class="btn light small" data-forget="${esc(g.group_key)}">Clear memory</button><button class="btn danger small" data-del="${esc(g.group_key)}">Delete data</button>`:''}</div><div id="l${g.setup_id}"></div></td></tr>`),'No groups yet.');}
 else if(TAB==='health'){const H=D.health_7_days||{};const NAMES={reply_discord:'Replies on Discord',reply_telegram:'Replies on Telegram',scan_ok:'Decision checks done',scan_failed:'Decision checks failed (AI error)',scan_malformed:'Decision checks with an unreadable AI answer',scan_skipped:'Decision checks skipped (daily allowance used)',proposal_shown:'Proposals shown to groups',proposal_confirmed:'Proposals confirmed',proposal_rejected:'Proposals rejected',proposal_withdrawn_after_edit:'Proposals withdrawn after an edit',candidate_one_person:'Ignored: only one person agreed',candidate_no_evidence:'Ignored: no supporting messages',candidate_bad_number:'Ignored: a number nobody typed',memory_wiped:'Memory wiped by an admin'};
  const rows=Object.keys(H).sort().map(k=>{const h=H[k];return `<tr><td><b>${esc(NAMES[k]||k)}</b></td><td>${h.count.toLocaleString()}</td><td>${h.avg_ms!=null?(h.avg_ms/1000).toFixed(1)+' s':''}</td><td>${h.max_ms?(h.max_ms/1000).toFixed(1)+' s':''}</td></tr>`});
  p.innerHTML=`<div class="ph"><p>The last 7 days, counts and timings only (no message text). Use these to check KREUU is really getting faster and keeping the record.</p></div>`+table(['What','Count','Average time','Slowest'],rows,'Nothing measured yet.');}
 else if(TAB==='users'){const L=D.accounts.filter(a=>match(a.email));
  p.innerHTML=`<div class="ph"><p>People who confirmed their email with a code. They manage their groups from “My groups”.</p></div>`+
   table(['Email','Groups','Joined','Last sign-in','Actions'],L.map(a=>`<tr><td>${esc(a.email)}</td><td>${a.groups}</td><td>${day(a.created_at)}</td><td>${when(a.last_login_at)}</td>
    <td><div class="acts"><button class="btn small" data-code="${esc(a.email)}">Send sign-in code</button><button class="btn light small" data-signout="${esc(a.email)}">Sign out everywhere</button><button class="btn light small" data-filter="${esc(a.email)}">Their groups</button></div></td></tr>`),'No verified users yet.');}
 else if(TAB==='reviews'){const L=D.feedback.filter(r=>match(r.email,r.data.message));
  p.innerHTML=`<div class="ph"><p>Reviews and suggestions from the website.</p>${csv('feedback')}</div>`+table(['Rating','From','Message','When'],L.map(r=>`<tr><td>${r.data.rating?'★'.repeat(+r.data.rating):''}</td><td>${esc(r.email)}</td><td class="long">${esc(r.data.message)}</td><td>${when(r.created_at)}</td></tr>`),'No reviews yet.');}
 else if(TAB==='waitlist'){const L=D.waitlist.filter(r=>match(r.email,r.data.name));
  p.innerHTML=`<div class="ph"><p>Waitlist sign-ups.</p>${csv('waitlist')}</div>`+table(['Email','Name','App','When'],L.map(r=>`<tr><td>${esc(r.email)}</td><td>${esc(r.data.name)}</td><td>${esc(r.data.app)}</td><td>${when(r.created_at)}</td></tr>`),'Nobody yet.');}
 else if(TAB==='partners'){const L=D.partner.filter(r=>match(r.email,r.data.name,r.data.organisation,r.data.message));
  p.innerHTML=`<div class="ph"><p>Partnership requests.</p>${csv('partner')}</div>`+table(['Email','Name','Organisation','Message','When'],L.map(r=>`<tr><td>${esc(r.email)}</td><td>${esc(r.data.name)}</td><td>${esc(r.data.organisation)}</td><td class="long">${esc(r.data.message)}</td><td>${when(r.created_at)}</td></tr>`),'None yet.');}
 else if(TAB==='removed'){p.innerHTML=`<div class="ph"><p>Groups that removed KREUU. Their data is deleted ${D.removed_days} days after removal unless KREUU is added back.</p></div>`+
   table(['Group','Removed','Data deleted on'],D.removed.filter(r=>match(r.group_key)).map(r=>`<tr><td>${esc(r.group_key)}</td><td>${when(r.removed_at)}</td><td>${day(r.delete_after)}</td></tr>`),'None. KREUU is still in every group it was added to.');}
 else if(TAB==='activity'){p.innerHTML=`<div class="ph"><p>Everything the team did on this site, newest first.</p></div>`+
   table(['Who','Did','Details','When'],D.audit.filter(a=>match(a.email,a.data.action,JSON.stringify(a.data))).map(a=>{const{action,...rest}=a.data;return `<tr><td>${esc(a.email)}</td><td>${esc(action)}</td><td class="long">${esc(Object.entries(rest).map(([k,v])=>k+': '+v).join(' · '))}</td><td>${when(a.created_at)}</td></tr>`}),'Nothing yet.');}
 wire()}
function wire(){
 $$('[data-resolve]').forEach(b=>b.onclick=async()=>{const note=b.dataset.to==='1'?prompt('Optional note (what was done):','')??'':'';try{await call('/api/v1/admin/action',{action:'resolve',signup_id:b.dataset.resolve,resolved:b.dataset.to==='1',note});toast('Updated.');load()}catch(ex){toast(ex.message)}});
 $$('[data-link]').forEach(b=>b.onclick=async()=>{try{const d=await call('/api/v1/admin/action',{action:'link',setup_id:b.dataset.link});const box=$('#l'+b.dataset.link);box.innerHTML='<div class="linkbox">'+esc(d.link)+'</div>';
   try{await navigator.clipboard.writeText(d.link);toast('Link copied. Send it only to the group’s owner.')}catch(e){toast('Copy the link below. Send it only to the group’s owner.')}}catch(ex){toast(ex.message)}});
 $$('[data-code]').forEach(b=>b.onclick=async()=>{try{await call('/api/v1/admin/action',{action:'send_code',email:b.dataset.code});toast('Sign-in code sent to '+b.dataset.code+'.')}catch(ex){toast(ex.message)}});
 $$('[data-signout]').forEach(b=>b.onclick=async()=>{if(!confirm('Sign '+b.dataset.signout+' out on every device?'))return;try{const d=await call('/api/v1/admin/action',{action:'sign_out_user',email:b.dataset.signout});toast('Ended '+d.ended+' session(s).')}catch(ex){toast(ex.message)}});
 $$('[data-filter]').forEach(b=>b.onclick=()=>{TAB='groups';Q=b.dataset.filter;render()});
 $$('[data-forget]').forEach(b=>b.onclick=async()=>{if(!confirm('Clear everything KREUU remembers about '+b.dataset.forget+'? Settings stay. This can’t be undone.'))return;try{await call('/api/v1/admin/action',{action:'forget_group',group_key:b.dataset.forget});toast('Memory cleared.');load()}catch(ex){toast(ex.message)}});
 $$('[data-del]').forEach(b=>b.onclick=async()=>{if(prompt('This deletes ALL data for '+b.dataset.del+' now. Type DELETE to confirm.')!=='DELETE')return;try{await call('/api/v1/admin/action',{action:'delete_group',group_key:b.dataset.del});toast('Group data deleted.');load()}catch(ex){toast(ex.message)}});
}
if(TOKEN||KEY)load(); else $('#em').focus();
</script></body></html>"""


def team_html() -> str:
    return TEAM_HTML
