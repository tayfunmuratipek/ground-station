const $=id=>document.getElementById(id);const esc=v=>String(v??'—').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));const date=v=>{if(!v)return '—';const d=new Date(v);return Number.isNaN(d.getTime())?'—':new Intl.DateTimeFormat(undefined,{timeZone:'UTC',dateStyle:'medium',timeStyle:'short'}).format(d)+' UTC'};const freq=v=>v==null?'—':(Number(v)/1e6).toFixed(3)+' MHz';let all=[];
async function json(p){const r=await fetch(p+'?v='+Date.now(),{cache:'no-store'});if(!r.ok)throw Error(`${p}: ${r.status}`);return r.json()}
function mediaLabel(message) {
  const labels = { image: 'Image', audio: 'Audio', video: 'Video', file: 'Attachment' };
  const kinds = new Set((Array.isArray(message.media) ? message.media : [])
    .map(item => item?.kind).filter(kind => Object.hasOwn(labels, kind)));
  return [...kinds].map(kind => labels[kind]).join(' · ');
}
function card(m){const media=mediaLabel(m);const body=m.decoded_message??m.payload_text??m.raw_frame??(media?'':'No payload text available');return `<a class="message-card message-card-link" href="message.html?id=${encodeURIComponent(m.id||'')}"><div class="message-meta"><span>${esc(m.satellite?.name||m.satellite_name||'Unknown satellite')}${m.demo?' <span class="demo-badge">Demo</span>':''}</span><span>${esc(date(m.received_at))}</span></div><div class="message-title">${esc(m.protocol||m.decoder_name||'Unclassified')} · ${esc(freq(m.frequency_hz))}</div>${body?`<div class="payload">${esc(body)}</div>`:''}${media?`<div class="message-media-label">${esc(media)}</div>`:''}<div class="card-open">View message details <span>↗</span></div></a>`}
function render(){const q=$('archive-filter').value.trim().toLowerCase();const rows=all.filter(m=>[m.id,m.satellite?.name,m.satellite_name,m.protocol,m.decoder_name,m.decoded_message,mediaLabel(m)].join(' ').toLowerCase().includes(q));$('archive-count').textContent=`${rows.length} message${rows.length===1?'':'s'}`;$('archive-list').innerHTML=rows.length?rows.map(card).join(''):'<div class="empty">No messages match this filter.</div>';}
const REFRESH_INTERVAL_MS = 30_000;
let refreshing = false;
let hasArchive = false;

async function refreshArchive() {
  if (document.hidden || refreshing) return;
  refreshing = true;
  try {
    const [latest, index] = await Promise.all([
      json('data/public/latest.json'),
      json('data/public/messages/index.json')
    ]);
    const messages = new Map((latest.messages || []).map(message => [message.id, message]));
    for (const day of index.available_days || []) {
      const archive = await json(`data/public/messages/${encodeURIComponent(day)}.json`);
      for (const message of archive.messages || []) {
        if (!messages.has(message.id)) messages.set(message.id, message);
      }
    }
    all = [...messages.values()].sort((a, b) => new Date(b.received_at || 0) - new Date(a.received_at || 0));
    hasArchive = true;
    render();
  } catch (error) {
    console.error(error);
    if (!hasArchive) {
      $('archive-count').textContent = 'Archive unavailable';
      $('archive-list').innerHTML = '<div class="empty">Could not load the public message archive.</div>';
    }
  } finally {
    refreshing = false;
  }
}

$('archive-filter').addEventListener('input', render);
document.addEventListener('visibilitychange', refreshArchive);
refreshArchive();
setInterval(refreshArchive, REFRESH_INTERVAL_MS);
