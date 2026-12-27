'use strict';
const $ = id => document.getElementById(id);
const feed = 'https://raw.githubusercontent.com/tayfunmuratipek/ground-station/live-journal/journal.json';
const esc = v => String(v ?? '—').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const mhz = hz => hz ? (hz / 1e6).toFixed(6) + ' MHz' : '—';
const duration = s => s >= 3600 ? Math.floor(s/3600)+'h '+Math.floor(s%3600/60)+'m' : s >= 60 ? Math.floor(s/60)+'m '+s%60+'s' : Math.max(0,s)+'s';
const badge = (text,color='') => '<span class="badge '+color+'">'+esc(text)+'</span>';
const color = s => ['completed','decoded','confirmed','online'].includes(s)?'ok':
  ['failed','offline','retrying'].includes(s)?'bad':['processing','capturing','reserved','waiting'].includes(s)?'blue':
  ['partial','degraded','retry','cancelled','expired'].includes(s)?'gold':'';
const states = {partial:'No accepted output',candidate:'Candidate',completed:'Recorded',capturing:'Capturing',waiting:'Reserved',confirmed:'Published'};
const label = s => states[s] || s;
const tags = obj => Object.entries(obj).map(([k,v])=>v+' '+esc(k)).join(' · ');
const unique = a => [...new Set(a)];
const names = s => unique(s.targets.map(t=>t.name)).join(', ') || 'Receiver window';
const queueJob = j => j.status==='pending'||j.status==='processing'||!!j.retry;
const frequencies = r => r.frequencies?.length>1 ? r.frequencies.map(mhz).join(', ') : mhz(r.hz);
function diagnosticLines(job) {
  const values = job.counts || {};
  const lines = Object.entries(values).filter(([k])=>!k.startsWith('rf_'))
    .map(([k,v])=>k.replaceAll('_',' ')+' · '+v);
  if(job.status==='partial') lines.push('Decoder finished without an accepted product. A signal may still have been present.');
  if(Number.isFinite(values.rf_median_db10) && Number.isFinite(values.rf_peak_db10)){
    lines.push('Channel vs adjacent bands · median '+(values.rf_median_db10/10).toFixed(1)+
      ' dB · peak '+(values.rf_peak_db10/10).toFixed(1)+' dB · '+values.rf_windows+' spot checks'+
      (values.rf_checked_ms ? ' covering '+values.rf_checked_ms+' ms' : '')+' (uncalibrated)');
  }
  if(Number.isFinite(values.rf_rail_ppm)) lines.push('Samples at digital limits · '+(values.rf_rail_ppm/10000).toFixed(3)+'%');
  return lines;
}
function groupPasses(candidates, sessions) {
  const groups = new Map(), reservations = new Map();
  const key = t => [t.norad,t.set,t.hz<2e8].join(':');
  for(const s of sessions) for(const t of s.targets) reservations.set(key(t),s);
  for(const t of candidates){
    const reservation=reservations.get(key(t));
    if(reservation){
      const line=t.name+' · Alternative frequency (not reserved) · '+mhz(t.hz);
      if(!reservation.lines.includes(line)) reservation.lines.push(line);
      continue;
    }
    const id=key(t)+':'+t.rise;
    if(!groups.has(id)) groups.set(id,{...t,frequencies:[]});
    const group=groups.get(id);
    if(!group.frequencies.includes(t.hz)) group.frequencies.push(t.hz);
  }
  return [...groups.values()].map(t=>({...t,frequencies:t.frequencies.sort((a,b)=>a-b)}));
}
const views = {history:'Last 24h', soon:'Next 2h', day:'Next 24h', queue:'Queue', jobs:'Decode jobs', results:'Results', errors:'Errors'};
let data, lists, view='history', limit=20, local=false, loading=false, offline=false;
let formatter, dayFormat;
function setTime(){
  const timeZone=local?undefined:'UTC';
  formatter=new Intl.DateTimeFormat('en-GB',{timeZone,hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});
  dayFormat=new Intl.DateTimeFormat('en-GB',{timeZone,day:'2-digit',month:'short'});
  $('zone').textContent=local?'Local time':'UTC';
  $('zone').title=local?'Switch to UTC':'Switch to local time';
}
const clock = t => t ? formatter.format(t*1000) : '—';
const stamp = t => t ? dayFormat.format(t*1000)+' · '+clock(t) : '—';
const utcPassTime = value => {
  const time = Date.parse(value);
  return Number.isFinite(time) ? new Date(time).toISOString().replace('T',' ').replace('Z',' UTC') : '—';
};
const resultPassLine = pass => pass
  ? (pass.from && pass.to ? 'From '+pass.from+' to '+pass.to : 'Direction unavailable')+
    ' - Arrival '+utcPassTime(pass.arrival)+
    ' - Peak '+(Number.isFinite(pass.peak)?pass.peak.toFixed(1)+'°':'—')+
    ' - Departure '+utcPassTime(pass.departure)
  : 'Direction unavailable - Arrival — - Peak — - Departure —';
function sync(){
  if(!data) return;
  const age=Math.floor(Date.now()/1000)-data.generated;
  const stale=age>180||age < -90||offline;
  $('warning').hidden=!stale;
  $('warning').textContent=stale?'Showing the last snapshot. Activity may have changed since '+stamp(data.generated)+'.':'';
  $('sync').textContent='Snapshot '+stamp(data.generated)+' '+(local?formatter.resolvedOptions().timeZone:'UTC')+' · '+duration(age)+' ago · Checks every minute';
}
function cards(active,reserved,queue){
  const job=queue.find(j=>j.status==='processing');
  const next=reserved[0];
  const published=data.results.filter(r=>r.publication==='confirmed').length;
  function card(title,flag,heading,detail,meta){
    return '<article class="panel"><div class="eyebrow">'+title+flag+'</div><h2>'+esc(heading)+'</h2><p>'+esc(detail)+'</p><div class="meta">'+esc(meta)+'</div></article>';
  }
  $('now').innerHTML=card('RECEIVER',badge(data.receiver,color(data.receiver)),
    active?names(active):data.receiver==='online'?'Between recordings':'Receiver unavailable',
    active?mhz(active.hz)+' · Ends '+clock(active.end):next?'Reserved · '+names(next):'No reserved window',
    active?'Session #'+active.id+' · '+(active.recording.length?'Recording #'+active.recording.join(', #'):'Waiting for samples'):
    next?stamp(next.start)+' – '+clock(next.end):'Monitoring the schedule')+
    card('DECODER',badge(job?'Processing':'Idle',job?'blue':''),
      job?job.name:queue.length?'Waiting for a job':'Queue clear',
      job?'Job #'+job.id+' · '+job.decoder+' · '+duration(data.generated-job.started)+' elapsed':'No job in progress',
      queue.filter(j=>j.status==='pending').length+' pending · '+queue.filter(j=>j.retry).length+' retries · '+data.sessions.reduce((n,s)=>n+s.dispatch,0)+' awaiting dispatch')+
    card('PUBLICATION · 24H',badge(published+' confirmed',published?'ok':''),
      data.results.length+' decoder outputs',
      data.results.filter(r=>['queued','retrying'].includes(r.publication)).length+' awaiting Pages · '+data.results.filter(r=>!['queued','retrying','confirmed'].includes(r.publication)).length+' unapproved',
      published?'Last confirmed '+stamp(Math.max(...data.results.map(r=>r.confirmed||0))):'No publication confirmed in this window');
}
function timeline(){
  const rows=lists.soon;
  $('legend').innerHTML=badge('Reserved / active','ok')+badge('Candidate','blue');
  const start=data.generated;
  $('plot').innerHTML=[['VHF',true],['UHF',false]].map(([band,vhf])=>{
    const ends=[];
    const bars=rows.map((r,i)=>{
      if((r.hz<2e8)!==vhf) return '';
      const x=Math.max(0,(r.start-start)/72), w=Math.min(100-x,Math.max(1,(r.end-start)/72-x));
      let lane=ends.findIndex(e=>e<=x);
      if(lane<0)lane=ends.length;
      ends[lane]=x+w+.3;
      const title=esc(r.name+' · '+frequencies(r)+' · '+clock(r.start)+' – '+clock(r.end));
      return '<button class="pass '+(r.status!=='candidate'?'fixed':'')+'" data-index="'+i+'" title="'+title+'" aria-label="'+title+'" style="top:'+(lane*26+6)+'px;left:'+x+'%;width:'+w+'%">'+esc(r.name)+'</button>';
    }).join('');
    return '<div class="track"><div class="lane" style="height:'+(Math.max(1,ends.length)*26+12)+'px"><strong>'+band+'</strong>'+bars+'</div></div>';
  }).join('')+'<div class="axis">'+[0,1,2,3,4].map(i=>'<span>'+clock(start+i*1800).slice(0,5)+'</span>').join('')+'</div>';
}
const jobStatus=j=>j.retry?'retry':j.decoder==='cw'&&(j.status==='decoded'||j.error==='Unverified Morse candidate')?'candidate':j.status;
const jobLine=j=>'Job #'+j.id+' · IQ #'+j.segment+' · '+j.name+' · '+mhz(j.hz)+' · '+[j.fallback ? j.decoder+" → "+(j.fallback==="multimon-ng"?"multimon-ng":"Dire Wolf") : j.decoder,j.modulation,j.protocol,j.baud?j.baud+' baud':''].filter(Boolean).join(' / ')+' · '+label(jobStatus(j))+(j.error?' · '+j.error:'');
const outputLine=r=>'#'+r.id+' · '+label(r.publication)+' · '+(r.summary||'No approved public summary');
function build(){
  const active=data.sessions.find(s=>s.status==='capturing');
  const reserved=data.sessions.filter(s=>s.status==='waiting'&&s.end>data.generated).sort((a,b)=>a.start-b.start);
  const queue=data.jobs.filter(queueJob).sort((a,b)=>Number(b.status==='processing')-Number(a.status==='processing')||a.queued-b.queued);
  cards(active,reserved,queue);
  decoderReport(data.decoders);
  healthReport(data.system_health);
  const sessions=data.sessions.map(s=>{
    const jobs=data.jobs.filter(j=>j.session===s.id);
    const results=data.results.filter(r=>r.session===s.id);
    const completed=s.segments.completed||0;
    const issues=Object.entries(s.issues).map(([k,v])=>v+' × '+k);
    const lines=[
      'Planned '+stamp(s.start)+' – '+stamp(s.end)+' · Actual '+stamp(s.actual)+' – '+stamp(s.finished),
      'IQ segments · '+(tags(s.segments)||'None')+' · '+(s.rate?s.rate.toLocaleString('en-US')+' S/s · ':'')+(s.retained/1048576).toFixed(1)+' MiB retained · '+s.dispatch+' waiting for dispatch',
      ...s.targets.map(t=>t.name+' · NORAD '+t.norad+' · '+mhz(t.hz)+' · '+clock(t.rise)+' – '+clock(t.set)),
      ...issues,...jobs.map(jobLine),...results.map(outputLine)];
    if(s.error)lines.unshift(s.error);
    return {...s,key:'s'+s.id,name:names(s),sub:'Session #'+s.id+' · '+s.attempts+(s.attempts===1?' attempt':' attempts'),
      detail:s.error||((s.status==='waiting'?s.segments.planned||0:completed)+' IQ · '+jobs.length+' jobs'),
      extra:results.length?results.length+' outputs':issues[0]|| (jobs.some(j=>j.status==='partial')?'No valid frame':''),
      start:s.actual||s.start,end:s.finished||s.end,lines};
  });
  const upcoming=sessions.filter(s=>['capturing','waiting'].includes(s.status)&&s.end>data.generated);
  groupPasses(data.candidates,upcoming).forEach((t,i)=>upcoming.push({...t,key:'c'+i,start:t.rise,end:t.set,
    status:'candidate',sub:'NORAD '+t.norad,detail:t.original_rise!=null?'Final 10 min':t.peak==null?'Predicted pass':'Peak '+t.peak.toFixed(1)+'°',
    extra:duration(t.set-t.rise),lines:['Predicted pass · '+stamp(t.original_rise??t.rise)+' – '+stamp(t.set),
    ...(t.original_rise!=null?['Long pass · final 10 minutes eligible from '+stamp(t.rise)]:[]),
    'Candidate frequencies · '+frequencies(t),
    'A compatible decoder is installed. Actual selection depends on timing, receiver availability and RF bandwidth.']}));
  upcoming.sort((a,b)=>a.start-b.start);
  const jobRow=j=>({...j,key:'j'+j.id,status:jobStatus(j),sub:'Job #'+j.id+' · IQ #'+j.segment,
    start:j.started||j.queued,end:j.done,detail:j.error||j.decoder,extra:[j.modulation,j.protocol,j.baud?j.baud+' baud':''].filter(Boolean).join(' · '),
    lines:[jobLine(j),...diagnosticLines(j),'NORAD '+j.norad+' · Session #'+j.session+' · Attempts '+j.attempts,
    'Queued '+stamp(j.queued)+' · Started '+stamp(j.started)+' · Finished '+stamp(j.done)+(j.retry?' · Retry '+stamp(j.retry):''),
    ...data.results.filter(r=>r.segment===j.segment&&r.norad===j.norad).map(outputLine)]});
  const jobs=data.jobs.map(jobRow).sort((a,b)=>b.start-a.start);
  const history=sessions.filter(s=>s.status!=='waiting').sort((a,b)=>b.start-a.start);
  lists={history,soon:upcoming.filter(r=>r.start<data.generated+7200),day:upcoming,queue:queue.map(jobRow),jobs,
    results:data.results.map(r=>({...r,key:'r'+r.id,start:r.decoded,end:null,status:r.publication,
      sub:'Message #'+r.id+' · Target NORAD '+r.norad,detail:r.summary||'No approved summary',extra:'IQ #'+r.segment,
      lines:[outputLine(r),'Received '+stamp(r.time)+' · Decoded '+stamp(r.decoded)+' · Pages confirmed '+stamp(r.confirmed),
      'Session #'+r.session+' · IQ #'+r.segment,resultPassLine(r.pass)]})),
    errors:[...history.filter(s=>s.error||Object.keys(s.issues).length||['failed','expired','cancelled'].includes(s.status)),
      ...jobs.filter(j=>!j.retry && j.error!=='Audio review disabled' && ['failed','unsupported'].includes(j.status))].sort((a,b)=>b.start-a.start)};
  timeline();
  tabs();
}
function tabs(){
  $('views').innerHTML=Object.entries(views).map(([key,title])=>'<button data-view="'+key+'" aria-pressed="'+(view===key)+'">'+title+' <b>'+lists[key].length+'</b></button>').join('');
  const prior=$('filter').value;
  $('filter').replaceChildren(new Option('All statuses',''),...unique(lists[view].map(r=>r.status)).sort().map(v=>new Option(label(v),v)));
  if([...$('filter').options].some(o=>o.value===prior))$('filter').value=prior;
  render();
}
function render(){
  const q=$('search').value.toLowerCase().trim(), filter=$('filter').value;
  const all=lists[view].filter(r=>(!filter||r.status===filter)&&(!q||[r.name,r.sub,mhz(r.hz),r.detail,r.extra,...r.lines].join(' ').toLowerCase().includes(q)));
  const open=new Set([...$('rows').querySelectorAll('details[open]')].map(e=>e.id));
  const history=lists.history;
  const tip={history:history.filter(s=>s.segments.completed).length+' sessions with IQ · '+history.filter(s=>s.status==='failed').length+' failed sessions',
    queue:'Processing first, then queued time. Retry times appear in details.',
    jobs:'Started or queued time · Morse and audio candidates remain unverified. Eligible recordings may be published.',
    errors:'Session and job errors · Expand for causes',
    results:'Decoded time · Satellite names identify recording targets. See the archived message for transmitter identity.'}[view]||'Predicted passes and reserved windows · Select a bar to inspect';
  $('heading').textContent=({history:'Recording history',jobs:'Decoder activity',errors:'Errors & skipped segments',results:'Decoded output',queue:'Decoder queue'})[view]||'Listening schedule';
  $('info').innerHTML='<span>'+esc(tip)+'</span><span>'+all.length+' entries · '+(local?'Local':'UTC')+'</span>';
  $('rows').innerHTML=all.slice(0,limit).map(r=>'<details id="'+r.key+'" '+(open.has(r.key)?'open':'')+'><summary>'+
     '<span>'+clock(r.start)+'<small>'+dayFormat.format(r.start*1000)+(r.end?' → '+clock(r.end):'')+'</small></span>'+
     '<strong>'+esc(r.name)+'<small>'+esc(r.sub)+'</small></strong><span>'+(r.frequencies?.length>1?r.frequencies.length+' frequencies':mhz(r.hz))+'</span>'+
     '<span>'+esc(r.detail)+'<small>'+esc(r.extra||'')+'</small></span>'+badge(r.status==='candidate'&&r.decoder==='cw'?'Morse candidate':label(r.status),color(r.status))+
     '</summary><div class="expansion">'+r.lines.map(l=>'<p>'+esc(l)+'</p>').join('')+
     (r.publication==='confirmed'?'<a href="message.html?id=msg-'+Number(r.id)+'">View archived message →</a>':'')+
     '</div></details>').join('')||'<div class="empty">'+(q||filter?'No matching entries.':view==='queue'?'No pending or running decoder jobs.':'No entries in this window.')+'</div>';
  $('more').hidden=all.length<=limit;
}
function change(v){
  view=v;limit=20;$('filter').value='';$('search').value='';tabs();
}
$('plot').onclick=e=>{
  const bar=e.target.closest('button');
  if(!bar)return;
  const i=Number(bar.dataset.index);
  change('soon');limit=Math.max(20,i+1);render();
  const row=$(lists.soon[i].key);
  row.open=true;row.scrollIntoView({block:'center'});
};
$('views').onclick=e=>{const b=e.target.closest('button');if(b)change(b.dataset.view);};
$('search').oninput=$('filter').onchange=()=>{limit=20;render();};
$('more').onclick=()=>{limit+=30;render();};
$('zone').onclick=()=>{local=!local;setTime();if(data){build();sync();}};
async function refresh(){
  if(loading)return;
  loading=true;$('refresh').disabled=true;
  try{
    const res=await fetch(feed+'?at='+Date.now(),{cache:'no-store',signal:AbortSignal.timeout(18000)});
    if(!res.ok)throw Error('Feed unavailable');
    let next=await res.json();

    if(Date.now()/1000-next.generated>120){
      try{
        const head=await fetch(
          'https://api.github.com/repos/tayfunmuratipek/ground-station/git/ref/heads/live-journal',
          {cache:'no-store',signal:AbortSignal.timeout(10000)}
        );

        if(head.ok){
          const ref=await head.json();
          const sha=ref.object.sha;
          const fresh=await fetch(
            feed.replace('/live-journal/','/'+sha+'/'),
            {cache:'no-store',signal:AbortSignal.timeout(18000)}
          );

          if(fresh.ok){
            const latest=await fresh.json();
            if(latest.generated>next.generated)next=latest;
          }
        }
      }catch(error){
        console.warn('Journal fallback failed',error);
      }
    }
    if(next.version!==1||!Number.isFinite(next.generated)||!['sessions','jobs','results','candidates'].every(k=>Array.isArray(next[k])))throw Error('Invalid snapshot');
    if(!data||next.generated>=data.generated){data=next;build();}
    $('content').hidden=false;offline=false;
  }catch(err){
    console.warn('Journal refresh failed',err);
    offline=true;
    if(!data)$('sync').textContent='Journal unavailable. Retrying in one minute.';
  }finally{
    loading=false;$('refresh').disabled=false;sync();
  }
}
setTime();$('refresh').onclick=refresh;refresh();
setInterval(()=>{if(!document.hidden)refresh();},60000);
setInterval(sync,10000);
document.addEventListener('visibilitychange',()=>{if(!document.hidden)refresh();});

function decoderReport(metrics) {
  $('decoder-report').hidden = !metrics;
  if (!metrics) return;
  const titles = {orbcomm:'ORBCOMM','gr-satellites':'gr-satellites',direwolf:'Dire Wolf',
                  satdump:'SatDump',lora:'LoRa',cw:'CW',sstv:'SSTV'};
  $('decoder-list').innerHTML = Object.entries(metrics)
    .sort((a,b)=>b[1].finished-a[1].finished)
    .map(([name,item])=>{
      const pct = Number.isFinite(item.percent) ? Math.min(100,Math.max(0,item.percent)) : null;
      const reasons = Object.entries(item.reasons||{}).sort((a,b)=>b[1]-a[1])
        .map(([label,n])=>esc(n)+' × '+esc(label)).join(' · ');
      return '<div class="decoder-row"><strong>'+esc(titles[name]||name)+'</strong>'+
        '<div class="decoder-rate"><span>'+(pct===null?'—':pct+'%')+'</span>'+
        '<progress aria-label="Success rate" max="100" value="'+(pct||0)+'"></progress></div>'+
        '<div class="meta">'+(pct===null?'No finished jobs':esc(item.decoded)+' of '+esc(item.finished)+' decoded')+
        ' · '+esc(item.open)+' open</div><div class="decoder-causes">'+(reasons||'—')+'</div></div>';
    }).join('');
}


function healthReport(health) {
  const grid = $('health-grid');
  const note = $('health-note');
  if (!grid || !note) return;

  if (!health) {
    grid.innerHTML = '';
    note.textContent = 'System measurements unavailable.';
    return;
  }

  const valid = Number.isFinite;
  const gb = n => valid(n) ? (n / 1e9).toFixed(1) + ' GB' : 'Unavailable';
  const pct = n => valid(n) ? Math.min(100, Math.max(0, n)) : null;
  const percent = n => pct(n) === null ? 'Unavailable' : pct(n).toFixed(1) + '%';

  function card(name, value, detail='', usage=null, level='') {
    const p = pct(usage);
    const tone = p !== null && p >= 90 ? 'critical' :
                 p !== null && p >= 75 ? 'caution' : '';
    return '<article class="health-card '+level+'">'+
      '<div class="health-label">'+esc(name)+'</div>'+
      '<div class="health-value">'+esc(value)+'</div>'+
      (p === null ? '' :
        '<progress class="'+tone+'" aria-label="'+esc(name)+
        '" max="100" value="'+p+'"></progress>')+
      '<div class="health-detail">'+esc(detail)+'</div></article>';
  }

  const temp = health.cpu_temperature_c;
  const tempLevel = !valid(temp) ? '' :
                    temp >= 80 ? 'critical' :
                    temp >= 70 ? 'caution' : '';

  const mem = health.memory;
  const power = health.power;
  const up = health.uptime_seconds;
  const uptimeText = valid(up) ?
    Math.floor(up/86400)+'d '+Math.floor(up%86400/3600)+'h '+
    Math.floor(up%3600/60)+'m' : 'Unavailable';

  const load = health.load_average;
  const cards = [
    card('CPU usage', percent(health.cpu_percent),
      valid(health.cpu_cores) ? health.cpu_cores+' CPU cores' : '',
      health.cpu_percent),

    card('CPU temperature',
      valid(temp) ? temp.toFixed(1)+'°C' : 'Unavailable',
      !valid(temp) ? '' : temp >= 80 ? 'High temperature' :
      temp >= 70 ? 'Elevated temperature' : 'Normal temperature',
      null, tempLevel),

    card('RAM usage',
      mem ? gb(mem.used_bytes)+' / '+gb(mem.total_bytes) : 'Unavailable',
      mem ? gb(mem.available_bytes)+' available · '+percent(mem.percent) : '',
      mem?.percent),

    ...((Array.isArray(health.storage) ? health.storage : []).map(d =>
      card(d.label, gb(d.available_bytes)+' free',
        gb(d.total_bytes)+' total · '+percent(d.percent)+' occupied',
        d.percent))),

    card('System uptime', uptimeText),

    card('CPU load',
      Array.isArray(load) && load.length === 3 && load.every(valid) ?
        load.map(v=>v.toFixed(2)).join(' / ') : 'Unavailable',
      '1 / 5 / 15 minute averages'),

    card('Power supply',
      !power ? 'Unavailable' : power.undervoltage ? 'Undervoltage' : 'Normal',
      power?.historical_undervoltage ? 'Undervoltage recorded since boot' : '',
      null, power?.undervoltage ? 'critical' : ''),

    card('CPU throttling',
      !power ? 'Unavailable' :
        power.throttled || power.frequency_capped || power.thermal_limit ?
        'Active' : 'Not detected',
      power?.historical_throttling ? 'Throttling recorded since boot' : '',
      null, power && (power.throttled || power.frequency_capped ||
        power.thermal_limit) ? 'caution' : '')
  ];

  grid.innerHTML = cards.join('');
  note.textContent = valid(health.measured_at) ?
    'Latest measurement · '+stamp(health.measured_at)+
    ' · Updated with the station journal' :
    'Updated with the station journal';
}
