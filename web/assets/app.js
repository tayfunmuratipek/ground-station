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
function passEvents(groups, receptions) {
  return groups.map(group => {
    const newest = group.items[0], oldest = group.items.at(-1);
    const query = new URLSearchParams({pass:group.identity, start:group.start, end:group.end,
      id:oldest.id, page:oldest.archive_page});
    const range = oldest.received_at.slice(0,10)+' · '+oldest.received_at.slice(11,19)+
      (newest===oldest?'':' – '+(newest.received_at.slice(0,10)===oldest.received_at.slice(0,10)?
        '':newest.received_at.slice(0,10)+' ')+newest.received_at.slice(11,19))+' UTC';
    const reception = receptions?.find(r=>r.id===newest.id);
    return {...newest, name:group.name, range, url:'message.html?'+query,
      mode:reception?.modulation || newest.protocol, snr:reception?.snr_db};
  });
}
function packetVerificationLabel(item) {
  const status = item.verification?.publication_status;
  if (status === 'morse_eligible')
    return 'UNVERIFIED · PARTIAL';
  if (status === 'audio_eligible')
    return 'UNVERIFIED · AUDIO';
  if (status === 'raw_transport_eligible')
    return 'UNVERIFIED · RAW TRANSPORT';
  if (status === 'unverified_eligible')
    return 'UNVERIFIED';
  return '';
}

function passCards(events) {
  return events.map(e=>`
    <a class="message-card message-card-link pass-card" href="${esc(e.url)}">
      <strong>${esc(e.name)}</strong><span class="pass-date">${esc(e.range)}</span>
      <span class="message-title">${esc(e.protocol||e.decoder_name)} · ${esc(frequency(e.frequency_hz))}</span>
      <span class="payload">${packetVerificationLabel(e) ? esc(packetVerificationLabel(e)) + ' · ' : ''}${esc(e.decoded_message||mediaLabel(e)||'')}</span>
      <span class="card-open">View message details <span>→</span></span>
    </a>`).join('');
}
async function archiveGroups(feed) {
  const {passes} = await getJSON('data/public/passes.json');
  if (passes.reduce((n,g)=>n+g.items.length,0) !== feed.total_messages)
    throw Error('Archive publication in progress');
  return passes;
}
async function archiveTotals(feed) {
  if (Number.isInteger(feed.total_passes) && Number.isInteger(feed.total_satellites)) return feed;
  const passes = await archiveGroups(feed);
  return {...feed,total_passes:passes.length,total_satellites:new Set(passes.map(g=>g.identity)).size};
}
function renderLatest(data, highlights) {
  const groups = (data.latest_passes || []).slice(0, 3);
  const events = passEvents(groups, data.receptions);
  $('message-count').textContent = data.total_passes ?? '—';
  $('satellite-count').textContent = data.total_satellites ?? '—';
  const last = events[0]?.received_at;
  $('last-contact').textContent = last ? fmtDate(last,{dateStyle:'short',timeStyle:'short'}) : '—';
  $('last-contact-relative').textContent = last?'Most recent recorded reception':'No reception recorded';
  $('feed-updated').textContent = 'Updated '+fmtDate(data.updated_at);
  $('reception-rows').innerHTML = events.map(e=>`<tr>
    <td>${esc(fmtDate(e.received_at,{dateStyle:'short',timeStyle:'medium'}))}</td>
    <td>${esc(e.name)}</td><td>${esc(frequency(e.frequency_hz))}</td>
    <td>${esc(e.mode)}</td><td><span class="tag ${packetVerificationLabel(e) ? '' : 'good'}">${esc(packetVerificationLabel(e) || 'Decoded')}</span></td></tr>`).join('') ||
    '<tr><td colspan="5" class="empty">No receptions recorded yet.</td></tr>';
  $('message-list').innerHTML = passCards(highlights ?? events) || '<div class="empty">No science or media receptions yet.</div>';
  $('signal-list').innerHTML = events.map(e=>`<div class="signal-row">
    <span>${esc(e.name)} · ${esc(frequency(e.frequency_hz))}</span>
    <span>${esc(e.snr==null?'SNR —':'SNR '+e.snr+' dB')} / ${esc(fmtDate(e.received_at,{dateStyle:'short',timeStyle:'short'}))}</span>
    </div>`).join('') || '<div class="empty">No signal events yet.</div>';
}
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
    const totals = await archiveTotals(latest);
    if (typeof showObservations==='function') {
      const [all,hidden]=await Promise.all([archiveGroups(latest),getJSON('assets/dark-lrpt.json')]);
      const rows=observations(all,new Set(hidden));
      renderLatest(totals,featured(rows));
      showObservations(rows);
    } else renderLatest(totals);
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
