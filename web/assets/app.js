const STATION_URL='data/public/station.json', LATEST_URL='data/public/latest.json';
const $=id=>document.getElementById(id);
const esc=v=>String(v??'—').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmtDate=(v,opts={})=>{if(!v)return '—';const d=new Date(v);return Number.isNaN(d.getTime())?'—':new Intl.DateTimeFormat(undefined,{timeZone:'UTC',dateStyle:opts.dateStyle||'medium',timeStyle:opts.timeStyle||'short'}).format(d)+' UTC'};
const frequency=hz=>hz==null?'—':(Number(hz)/1e6).toFixed(3)+' MHz';
const showToast=m=>{const t=$('toast');if(!t)return;t.textContent=m;t.classList.add('show');setTimeout(()=>t.classList.remove('show'),2200)};
async function getJSON(path){const r=await fetch(path+'?v='+Date.now(),{cache:'no-store'});if(!r.ok)throw Error(`${path}: HTTP ${r.status}`);return r.json()}
function renderStation(station) {
  const receiver = station.receiver || {};
  const age = Date.now() - Date.parse(receiver.checked_at);
  const fresh = age >= -60000 && age <= 30 * 60 * 1000;
  const status = fresh && ['online', 'offline', 'degraded'].includes(receiver.status)
    ? receiver.status : 'offline';
  $('station-name').textContent = station.name || 'Unnamed station';
  $('station-location').textContent = station.location?.label || station.location || 'Location not published';
  $('receiver-status').textContent = status.toUpperCase();
  $('receiver-status').style.color = status === 'online' ? 'var(--green)' : 'var(--amber)';
  $('receiver-detail').textContent = fresh ? receiver.detail || 'Station health report' : 'No recent station health report';
  $('hardware-receiver').textContent = station.hardware?.receiver || '—';
  $('hardware-antenna').textContent = station.hardware?.antenna || '—';
  $('hardware-location').textContent = station.location?.label || station.location || '—';
  $('hardware-software').textContent = station.software_version || '—';
  $('hardware-pill').textContent = status.toUpperCase();
  $('dashboard-updated').textContent = fmtDate(station.updated_at);
}
function mediaLabel(message) {
  const labels = { image: 'Image', audio: 'Audio', video: 'Video', file: 'Attachment' };
  const kinds = new Set((Array.isArray(message.media) ? message.media : [])
    .map(item => item?.kind).filter(kind => Object.hasOwn(labels, kind)));
  return [...kinds].map(kind => labels[kind]).join(' · ');
}
function messageCard(m){const sat=m.satellite?.name||m.satellite_name||'Unknown satellite';const media=mediaLabel(m);const body=m.decoded_message??m.payload_text??m.raw_frame??(media?'':'No payload text available');return `<a class="message-card message-card-link" href="message.html?id=${encodeURIComponent(m.id||'')}&page=${encodeURIComponent(m.archive_page||'')}"><div class="message-meta"><span>${esc(sat)}${m.demo?' <span class="demo-badge">Demo</span>':''}</span><span>${esc(fmtDate(m.received_at))}</span></div><div class="message-title">${esc(m.protocol||m.decoder_name||'Unclassified message')} · ${esc(frequency(m.frequency_hz))}</div>${body?`<div class="payload">${esc(body)}</div>`:''}${media?`<div class="message-media-label">${esc(media)}</div>`:''}<div class="card-open">View message details <span>↗</span></div></a>`}
function renderPasses(data, messages) {
  const list = $('message-list');
  const groups = data.latest_passes;
  if (!groups?.length) {
    delete list.dataset.version;
    list.innerHTML = messages.length ? messages.slice(0,10).map(messageCard).join('') :
      '<div class="empty">No decoded messages yet.</div>';
    return;
  }
  const version = JSON.stringify(groups);
  if (list.dataset.version === version) return;
  const html = groups.map(group => {
    const items = group.items;
    const latest = items[0], first = items.at(-1);
    const satellite = {name:group.name};
    if (items.length === 1) return messageCard({...latest,satellite});
    const time = m => new Date(m.received_at).toISOString().slice(11,19);
    const date = m => m.received_at.slice(0,10);
    const range = date(first)+' · '+time(first)+' – '+
      (date(first)===date(latest)?'':date(latest)+' · ')+time(latest)+' UTC';
    const key = esc(group.identity+'-'+group.start);
    const rows = items.map(m => {
      const url = 'message.html?id='+encodeURIComponent(m.id)+'&page='+encodeURIComponent(m.archive_page||'');
      return `<a href="${url}" class="pass-item"><time>${time(m)}</time><span>${esc(m.decoded_message||mediaLabel(m)||m.protocol||m.id)}</span><span aria-hidden="true">↗</span></a>`;
    }).join('');
    return `<details class="message-card pass-card" data-pass="${key}">
      <summary><span class="pass-name">${esc(group.name)}<span class="pass-count">${items.length} messages</span></span>
      <span class="pass-date">${esc(range)}</span>
      <span class="message-title">${esc(latest.protocol||latest.decoder_name)} · ${esc(frequency(latest.frequency_hz))}</span>
      <span class="payload">${esc(latest.decoded_message||mediaLabel(latest)||'')}</span>
      <span class="card-open"><span class="expand-label">Show all messages</span><span class="collapse-label">Hide messages</span><span aria-hidden="true">⌄</span></span></summary>
      <div class="pass-items">${rows}</div></details>`;
  }).join('');
  const opened = new Map([...list.querySelectorAll('details[open]')].map(el=>
    [el.dataset.pass, el.querySelector('.pass-items').scrollTop]));
  list.innerHTML = html;
  list.dataset.version = version;
  for (const card of list.querySelectorAll('details')) {
    if (!opened.has(card.dataset.pass)) continue;
    card.open = true;
    card.querySelector('.pass-items').scrollTop = opened.get(card.dataset.pass);
  }
}

function renderLatest(data){const messages=Array.isArray(data.messages)?data.messages:[],events=Array.isArray(data.receptions)?data.receptions:[];$('message-count').textContent=Number(data.total_messages??messages.length).toLocaleString();const ids=new Set([...messages,...events].map(x=>x.satellite?.norad_id??x.norad_id).filter(x=>x!=null));$('satellite-count').textContent=ids.size;const last=[...messages,...events].map(x=>x.received_at).filter(Boolean).sort().at(-1);$('last-contact').textContent=last?fmtDate(last,{dateStyle:'short',timeStyle:'short'}):'—';$('last-contact-relative').textContent=last?(data.demo?'Most recent simulated reception':'Most recent recorded reception'):'No reception recorded';$('feed-updated').textContent='Updated '+fmtDate(data.updated_at);$('reception-rows').innerHTML=events.length?events.slice(0,10).map(e=>{const sat=e.satellite?.name||e.satellite_name||'Unknown',mode=e.modulation||e.protocol||'Unknown',result=e.demo?'Demo':(e.decoded?'Decoded':(e.status||'Captured')),cls=e.demo?'warn':(e.decoded?'good':(e.status==='error'?'warn':''));return `<tr><td>${esc(fmtDate(e.received_at,{dateStyle:'short',timeStyle:'medium'}))}</td><td>${esc(sat)}</td><td>${esc(frequency(e.frequency_hz))}</td><td>${esc(mode)}</td><td><span class="tag ${cls}">${esc(result)}</span></td></tr>`}).join(''):'<tr><td colspan="5" class="empty">No receptions recorded yet.</td></tr>';renderPasses(data,messages);$('signal-list').innerHTML=events.length?events.slice(0,7).map(e=>`<div class="signal-row"><span>${esc(e.satellite?.name||e.satellite_name||'Unknown signal')} · ${esc(frequency(e.frequency_hz))}</span><span>${esc(e.snr_db==null?'SNR —':`SNR ${e.snr_db} dB`)} / ${esc(fmtDate(e.received_at,{dateStyle:'short',timeStyle:'short'}))}</span></div>`).join(''):'<div class="empty">No signal events yet.</div>'}
const REFRESH_INTERVAL_MS = 30_000;
let refreshing = false;
let hasFeed = false;
let lastStation;

async function refresh() {
  if (refreshing) return;
  refreshing = true;
  const label = $('connection-label');
  const button = $('refresh-button');
  button.disabled = true;
  label.textContent = 'Updating…';
  try {
    const [station, latest] = await Promise.all([getJSON(STATION_URL), getJSON(LATEST_URL)]);
    lastStation = station;
    renderStation(station);
    renderLatest(latest);
    hasFeed = true;
    label.textContent = latest.demo ? 'Demo feed · simulated receptions' : 'JSON feed connected';
  } catch (error) {
    console.error(error);
    if (lastStation) renderStation(lastStation);
    label.textContent = hasFeed ? 'Refresh failed · showing last update' : 'Data unavailable';
    if (!hasFeed) {
      $('reception-rows').innerHTML = '<tr><td colspan="5" class="empty">Could not load JSON data.</td></tr>';
    }
  } finally {
    button.disabled = false;
    refreshing = false;
  }
}

if ($('connection-label')) {
  const refreshWhenVisible = () => {
    if (!document.hidden) refresh();
  };
  $('refresh-button').addEventListener('click', refresh);
  document.addEventListener('visibilitychange', refreshWhenVisible);
  refreshWhenVisible();
  setInterval(refreshWhenVisible, REFRESH_INTERVAL_MS);
}
