const $=id=>document.getElementById(id);const esc=v=>String(v??'—').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));const date=v=>{if(!v)return '—';const d=new Date(v);return Number.isNaN(d.getTime())?'—':new Intl.DateTimeFormat(undefined,{timeZone:'UTC',dateStyle:'medium',timeStyle:'short'}).format(d)+' UTC'};const freq=v=>v==null?'—':(Number(v)/1e6).toFixed(3)+' MHz';let all=[];
let totalMessages=0;
async function json(p){const r=await fetch(p+'?v='+Date.now(),{cache:'no-store'});if(!r.ok)throw Error(`${p}: ${r.status}`);return r.json()}
function mediaLabel(message) {
  const labels = { image: 'Image', audio: 'Audio', video: 'Video', file: 'Attachment' };
  const kinds = new Set((Array.isArray(message.media) ? message.media : [])
    .map(item => item?.kind).filter(kind => Object.hasOwn(labels, kind)));
  return [...kinds].map(kind => labels[kind]).join(' · ');
}
function card(m){const media=mediaLabel(m);const body=m.decoded_message??m.payload_text??m.raw_frame??(media?'':'No payload text available');return `<a class="message-card message-card-link" href="message.html?id=${encodeURIComponent(m.id||'')}&page=${encodeURIComponent(m.archive_page||'')}"><div class="message-meta"><span>${esc(m.satellite?.name||m.satellite_name||'Unknown satellite')}${m.demo?' <span class="demo-badge">Demo</span>':''}</span><span>${esc(date(m.received_at))}</span></div><div class="message-title">${esc(m.protocol||m.decoder_name||'Unclassified')} · ${esc(freq(m.frequency_hz))}</div>${body?`<div class="payload">${esc(body)}</div>`:''}${media?`<div class="message-media-label">${esc(media)}</div>`:''}<div class="card-open">View message details <span>↗</span></div></a>`}
function render(){const q=$('archive-filter').value.trim().toLowerCase();const rows=all.filter(m=>[m.id,m.satellite?.name,m.satellite_name,m.protocol,m.decoder_name,m.decoded_message,mediaLabel(m)].join(' ').toLowerCase().includes(q));$('archive-count').textContent=`${rows.length} of ${totalMessages} messages`;$('archive-list').innerHTML=rows.length?rows.map(card).join(''):'<div class="empty">No loaded messages match this filter.</div>';}
const REFRESH_INTERVAL_MS = 30_000;
let refreshing = false;
let hasArchive = false;
let visiblePageCount = 1;
const pageCache = new Map();
const versionedPath = /^\d{4}-\d{2}-\d{2}\/page-\d+-[a-f0-9]{64}\.json$/;

function archivePages(index) {
  if (Array.isArray(index.pages)) {
    return index.pages.filter(page => versionedPath.test(page.path));
  }
  return (index.available_days || [])
    .filter(day => /^\d{4}-\d{2}-\d{2}$/.test(day))
    .map(day => ({path: `${day}.json`}));
}

async function refreshArchive(requestedPages = visiblePageCount) {
  if (document.hidden || refreshing) return;
  refreshing = true;
  const more = $('archive-more');
  more.disabled = true;
  try {
    const index = await json('data/public/messages/index.json');
    const pages = archivePages(index);
    const selected = pages.slice(0, requestedPages);
    const messages = new Map();
    for (const {path} of selected) {
      let archive = pageCache.get(path);
      if (!archive) {
        archive = await json(`data/public/messages/${path}`);
        if (versionedPath.test(path)) pageCache.set(path, archive);
      }
      for (const message of archive.messages || []) {
        if (!messages.has(message.id)) messages.set(message.id, {...message, archive_page: path});
      }
    }
    const selectedPaths = new Set(selected.map(page => page.path));
    for (const path of pageCache.keys()) {
      if (!selectedPaths.has(path)) pageCache.delete(path);
    }
    all = [...messages.values()].sort((a, b) => new Date(b.received_at || 0) - new Date(a.received_at || 0));
    totalMessages = pages.every(page => Number.isInteger(page.count))
      ? pages.reduce((total, page) => total + page.count, 0)
      : all.length;
    visiblePageCount = requestedPages;
    more.hidden = requestedPages >= pages.length;
    $('archive-load-status').textContent = '';
    hasArchive = true;
    render();
  } catch (error) {
    console.error(error);
    $('archive-load-status').textContent = 'Could not load archive updates. Retrying shortly.';
    if (!hasArchive) {
      $('archive-count').textContent = 'Archive unavailable';
    }
  } finally {
    more.disabled = false;
    refreshing = false;
  }
}

$('archive-filter').addEventListener('input', render);
$('archive-more').addEventListener('click', () => refreshArchive(visiblePageCount + 1));
document.addEventListener('visibilitychange', () => refreshArchive());
refreshArchive();
setInterval(() => refreshArchive(), REFRESH_INTERVAL_MS);
