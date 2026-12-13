// The digest page's script. Served as a file by jobagent serve (its CSP allows no inline scripts),
// and inlined into the static digest file, which has no buttons.
function applyFilter(){
  const cards=[...document.querySelectorAll('.card[data-score]')];
  const q=document.getElementById('q').value.toLowerCase().trim(), min=+document.getElementById('min').value;
  const letter=document.getElementById('fl').checked, ref=document.getElementById('fr').checked;
  let n=0;
  cards.forEach(c=>{const ok=(!q||c.dataset.q.includes(q))&&(+c.dataset.score>=min)&&(!letter||c.dataset.letter==='1')&&(!ref||c.dataset.ref==='1');
    c.style.display=ok?'':'none'; if(ok)n++;});
  document.getElementById('count').textContent=n+' of '+cards.length+' jobs shown';
}
['q','min','fl','fr'].forEach(id=>{const el=document.getElementById(id); if(el){el.addEventListener('input',applyFilter);el.addEventListener('change',applyFilter);}});
applyFilter();

if (document.body.dataset.token) {
const TOKEN = document.body.dataset.token;
const log = document.getElementById('log');
function show(text){ log.style.display='block'; log.textContent=''; const x=document.createElement('span'); x.className='x'; x.textContent='✕'; x.addEventListener('click',()=>{log.style.display='none'}); log.appendChild(x); log.appendChild(document.createTextNode(text)); }
// Actions that submit or send for you ask first (shown only in the apply_for_me mode)
const SENDS = {submit: 'Send this application for you? The agent fills the form and submits it. At a captcha it waits for you to tick it.',
               send: 'Send this application email now?'};
async function act(action, id, extra){
  if (SENDS[action] && !confirm(SENDS[action])) return;
  const btns = document.querySelectorAll('button'); btns.forEach(b=>b.disabled=true);
  show('Running ' + action + (id ? ' ' + id : '') + ' ...');
  try{
    const r = await fetch('/action', {method:'POST', headers:{'Content-Type':'application/json','X-Jobagent-Token':TOKEN},
                                     body: JSON.stringify(Object.assign({action:action, id:id||''}, extra||{}))});
    const data = await r.json();
    show(data.output || data.error || 'Done.');
    if (action==='draft') poll();
    if (data.status && id){ const st=document.querySelector('#s-'+id); if(st) st.textContent=data.status; }
  }catch(e){ show('The local server stopped. Start it again with: jobagent serve'); }
  btns.forEach(b=>b.disabled=false);
}
let polling=false; const shown=new Set();
document.querySelectorAll('.card .ready').forEach(e=>{ const c=e.closest('.card'); if(c) shown.add(c.id); });
function setD(k,t){ const el=document.getElementById('d-'+k); if(el) el.textContent=t; }
async function showCard(k){
  try{
    const r=await fetch('/card?id='+encodeURIComponent(k),{headers:{'X-Jobagent-Token':TOKEN}});
    if(!r.ok) return;
    const old=document.getElementById(k); if(!old) return;
    const box=document.createElement('div'); box.innerHTML=await r.text();
    const card=box.firstElementChild; if(card){ old.replaceWith(card); card.classList.add('fresh'); applyFilter(); }
  }catch(e){}
}
async function poll(){
  if(polling) return; polling=true;
  try{
    while(true){
      const r=await fetch('/progress',{headers:{'X-Jobagent-Token':TOKEN}}); const p=await r.json();
      const busy=p.waiting.length+(p.current?1:0), el=document.getElementById('progress');
      let t=busy?('Generating motivation letters: '+p.done.length+' ready, '+busy+' still to write (about a minute each). '
                  +'You can keep working; finished letters appear on their cards.')
               :(p.done.length?(p.done.length+' new letter(s) ready, marked "Letter ready" on their cards.'):'');
      if(p.stopped) t='Letter writing stopped: '+p.stopped;
      el.textContent=t; el.style.display=t?'block':'none';
      p.waiting.forEach(k=>setD(k,'Letter: waiting in line')); if(p.current) setD(p.current,'Letter: writing...');
      for (const k of p.done){ if(!shown.has(k)){ shown.add(k); await showCard(k); } }
      Object.entries(p.failed).forEach(([k,m])=>setD(k,'Letter failed: '+m));
      if(!busy) break;
      await new Promise(res=>setTimeout(res,4000));
    }
  }catch(e){}
  polling=false;
}
poll();
// Buttons carry data-action / data-id; no inline handlers, so the page's CSP can forbid inline scripts
document.addEventListener('click', e=>{
  const b=e.target.closest('button[data-action]'); if(!b) return;
  if(b.dataset.action==='reload'){ location.reload(); return; }
  act(b.dataset.action, b.dataset.id||'');
});
document.addEventListener('change', e=>{
  const sel=e.target.closest('select[data-mark]'); if(!sel || !sel.value) return;
  act('mark', sel.dataset.mark, {status: sel.value}); sel.value='';
});
}
