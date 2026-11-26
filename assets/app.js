const STATION_URL = 'data/public/station.json';
const LATEST_URL = 'data/public/latest.json';
const $ = (id) => document.getElementById(id);
const fmtDate = (value, options={}) => {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '—';
  return new Intl.DateTimeFormat(undefined,{timeZone:'UTC',dateStyle:options.dateStyle||'medium',timeStyle:options.timeStyle||'short'}).format(date)+' UTC';
};
const esc = (value) => String(value ?? '—').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const frequency = (hz) => hz == null ? '—' : (Number(hz)/1e6).toFixed(3)+' MHz';
const showToast = (message) => { const t=$('toast'); t.textContent=message; t.classList.add('show'); setTimeout(()=>t.classList.remove('show'),2200); };

async function getJSON(path) {
  const response = await fetch(path + '?v=' + Date.now(), {cache:'no-store'});
  if (!response.ok) throw new Error(`${path}: HTTP ${response.status}`);
  return response.json();
}
function renderStation(s) {
  $('station-name').textContent=s.name||'Unnamed station';
  $('station-location').textContent=s.location?.label||s.location||'Location not published';
  const status=(s.receiver?.status||'unknown').toLowerCase();
  $('receiver-status').textContent=status.toUpperCase();
  $('receiver-status').style.color=status==='online'?'var(--green)':'var(--amber)';
  $('receiver-detail').textContent=s.receiver?.detail||'Status supplied by station agent';
  $('hardware-receiver').textContent=s.hardware?.receiver||'—';
  $('hardware-antenna').textContent=s.hardware?.antenna||'—';
  $('hardware-location').textContent=s.location?.label||s.location||'—';
  $('hardware-software').textContent=s.software_version||'—';
  $('hardware-pill').textContent=status.toUpperCase();
  $('dashboard-updated').textContent=fmtDate(s.updated_at);
}
function renderLatest(data) {
  const messages=Array.isArray(data.messages)?data.messages:[];
  const events=Array.isArray(data.receptions)?data.receptions:[];
  $('message-count').textContent=Number(data.total_messages ?? messages.length).toLocaleString();
  const ids=new Set([...messages,...events].map(x=>x.satellite?.norad_id??x.norad_id).filter(x=>x!=null));
  $('satellite-count').textContent=ids.size;
  const last=[...messages,...events].map(x=>x.received_at).filter(Boolean).sort().at(-1);
  $('last-contact').textContent=last?fmtDate(last,{dateStyle:'short',timeStyle:'short'}):'—';
  $('last-contact-relative').textContent=last?'Most recent recorded reception':'No reception recorded';
  $('feed-updated').textContent='Updated '+fmtDate(data.updated_at);
  $('reception-rows').innerHTML=events.length?events.slice(0,10).map(e=>{
    const sat=e.satellite?.name||e.satellite_name||'Unknown';
    const mode=e.modulation||e.protocol||'Unknown';
    const result=e.decoded?'Decoded':(e.status||'Captured');
    const cls=e.decoded?'good':(e.status==='error'?'warn':'');
    return `<tr><td>${esc(fmtDate(e.received_at,{dateStyle:'short',timeStyle:'medium'}))}</td><td>${esc(sat)}</td><td>${esc(frequency(e.frequency_hz))}</td><td>${esc(mode)}</td><td><span class="tag ${cls}">${esc(result)}</span></td></tr>`;
  }).join(''):'<tr><td colspan="5" class="empty">No receptions recorded yet. The feed will populate when the receiver publishes data.</td></tr>';
  $('message-list').innerHTML=messages.length?messages.slice(0,8).map(m=>{
    const sat=m.satellite?.name||m.satellite_name||'Unknown satellite';
    const body=m.decoded_message??m.payload_text??m.raw_frame??'No payload text available';
    return `<article class="message-card"><div class="message-meta"><span>${esc(sat)}</span><span>${esc(fmtDate(m.received_at))}</span></div><div class="message-title">${esc(m.protocol||m.decoder_name||'Unclassified message')} · ${esc(frequency(m.frequency_hz))}</div><div class="payload">${esc(body)}</div></article>`;
  }).join(''):'<div class="empty">No decoded messages yet. This is normal for a new station.</div>';
  $('signal-list').innerHTML=events.length?events.slice(0,7).map(e=>`<div class="signal-row"><span>${esc(e.satellite?.name||e.satellite_name||'Unknown signal')} · ${esc(frequency(e.frequency_hz))}</span><span>${esc(e.snr_db==null?'SNR —':`SNR ${e.snr_db} dB`)} / ${esc(fmtDate(e.received_at,{dateStyle:'short',timeStyle:'short'}))}</span></div>`).join(''):'<div class="empty">No signal events yet.</div>';
}
async function refresh() {
  $('connection-label').textContent='Updating…';
  try {
    const [station,latest]=await Promise.all([getJSON(STATION_URL),getJSON(LATEST_URL)]);
    renderStation(station); renderLatest(latest);
    $('connection-label').textContent='JSON feed connected';
  } catch(error) {
    console.error(error);
    $('connection-label').textContent='Data unavailable';
    $('reception-rows').innerHTML='<tr><td colspan="5" class="empty">Could not load JSON data. Check the published data/public files.</td></tr>';
    showToast('Could not refresh station data');
  }
}
$('refresh-button').addEventListener('click',()=>{refresh();showToast('Refreshing data…');});
refresh();
setInterval(refresh,60000);
