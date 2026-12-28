
const $ = id => document.getElementById(id);

const esc = value =>
  String(value ?? 'Not available').replace(/[&<>"']/g, char => ({
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    '"': '&quot;',
    "'": '&#39;'
  }[char]));

const val = value =>
  value === undefined || value === null || value === ''
    ? 'Not available'
    : value;

const date = value => {
  if (!value) return 'Not available';

  const parsed = new Date(value);

  return Number.isNaN(parsed.getTime())
    ? 'Not available'
    : parsed.toISOString().replace('T', ' ').replace('Z', ' UTC');
};

const freq = value =>
  value == null
    ? 'Not available'
    : (Number(value) / 1e6).toFixed(6) + ' MHz';

const row = (key, value) =>
  `<div><dt>${esc(key)}</dt><dd>${esc(val(value))}</dd></div>`;

async function json(path) {
  const response = await fetch(path + '?v=' + Date.now(), {
    cache: 'no-store'
  });

  if (!response.ok) {
    throw Error(`${path}: ${response.status}`);
  }

  return response.json();
}

async function findMessage(id, pageHint) {
  const validPath = /^\d{4}-\d{2}-\d{2}(\/page-\d+-[a-f0-9]{64})?\.json$/;
  async function findOnPage(path) {
    if (!validPath.test(path)) return null;
    const archive = await json(`data/public/messages/${path}`).catch(() => null);
    return (archive?.messages || []).find(message => message.id === id);
  }

  if (pageHint) {
    const message = await findOnPage(pageHint);
    if (message) return message;
  }

  const latest = await json('data/public/latest.json').catch(() => null);
  const recent = (latest?.messages || []).find(message => message.id === id);
  if (recent) return recent;

  const index = await json('data/public/messages/index.json').catch(() => ({}));
  const paths = Array.isArray(index.pages)
    ? index.pages.map(page => page.path)
    : (index.available_days || []).map(day => `${day}.json`);
  if (pageHint && validPath.test(pageHint)) {
    const day = pageHint.slice(0, 10);
    paths.sort((left, right) => Number(right.startsWith(day)) - Number(left.startsWith(day)));
  }
  for (const path of paths) {
    if (path === pageHint) continue;
    const message = await findOnPage(path);
    if (message) return message;
  }
  return null;
}

const pngPreviewPath = /^media\/[a-f0-9]{64}\.png$/;
const mediaPath = /^media\/[a-f0-9]{64}\.([a-z0-9]+)$/;
const mediaTypes = {
  png: 'image', jpg: 'image', jpeg: 'image', webp: 'image', gif: 'image',
  tif: 'tiff', tiff: 'tiff',
  wav: 'audio', mp3: 'audio', ogg: 'audio', flac: 'audio', m4a: 'audio',
  mp4: 'video', webm: 'video',
  txt: 'text', csv: 'text', json: 'text', bin: 'text'
};

function mediaType(item) {
  const match = mediaPath.exec(item?.path ?? '');
  return match && Object.hasOwn(mediaTypes, match[1]) ? mediaTypes[match[1]] : null;
}

async function readMediaPrefix(path, limit) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 8000);
  const bytes = new Uint8Array(limit + 1);
  let length = 0;
  let reader;
  try {
    const response = await fetch(`data/public/${path}`, {signal: controller.signal});
    if (!response.ok || !response.body) throw Error(`HTTP ${response.status}`);
    reader = response.body.getReader();
    while (length < bytes.length) {
      const {done, value} = await reader.read();
      if (done) break;
      const chunk = value.subarray(0, bytes.length - length);
      bytes.set(chunk, length);
      length += chunk.length;
    }
  } finally {
    clearTimeout(timeout);
    if (reader) await reader.cancel().catch(() => {});
  }
  return {bytes: bytes.subarray(0, Math.min(length, limit)), truncated: length > limit};
}

function hexDump(bytes) {
  const lines = [];
  for (let offset = 0; offset < bytes.length; offset += 16) {
    const line = Array.from(bytes.subarray(offset, offset + 16));
    const hex = line.map(byte => byte.toString(16).padStart(2, '0')).join(' ');
    const ascii = line.map(byte => byte >= 32 && byte < 127 ? String.fromCharCode(byte) : '.').join('');
    lines.push(`${offset.toString(16).padStart(8, '0')}  ${hex.padEnd(47)}  |${ascii}|`);
  }
  return lines.join('\n');
}

async function loadTextMediaPreviews() {
  await Promise.all(Array.from(document.querySelectorAll('[data-text-preview]'), async preview => {
    const path = preview.dataset.textPreview;
    const binary = path.endsWith('.bin');
    const limit = binary ? 512 : 32 * 1024;
    try {
      const {bytes, truncated} = await readMediaPrefix(path, limit);
      let value = binary ? hexDump(bytes) : new TextDecoder().decode(bytes);
      if (path.endsWith('.json') && !truncated) {
        try {
          value = JSON.stringify(JSON.parse(value), null, 2);
        } catch {
          // A malformed JSON file still has a useful plain-text preview.
        }
      }
      const clipped = !binary && value.length > limit;
      preview.textContent = (clipped ? value.slice(0, limit) : value) +
        (truncated || clipped ? '\n… Preview truncated. Download the file for the full contents.' : '');
    } catch {
      preview.textContent = 'Preview unavailable. Download the file to open it.';
    }
  }));
}

function instrumentPanel(t) {
  if (t?.type !== 'satellite_measurements') return '';
  const groups = new Map();
  for (const [path, value] of Object.entries(t)) {
    if (path === 'type' || !['boolean','number'].includes(typeof value)) continue;
    const label = path.replace(/([a-z])([A-Z])/g,'$1 $2').replaceAll('_',' ').replaceAll('.', ' / ');
    const title = /gps|latitude|longitude|altitude|gnss/i.test(path) ? 'Navigation' :
      /temp|thermal/i.test(path) ? 'Thermal' :
      /volt|solar|current|batt|power|panel|vbat|ibus/i.test(path) ? 'Power' :
      /gyro|magnet|attitude|adcs|accel|bdot/i.test(path) ? 'Attitude' :
      /uptime|boot|reset|status|fault|health|mode|valid|error/i.test(path) ? 'System health' : 'Instruments & sensors';
    if (!groups.has(title)) groups.set(title,[]);
    groups.get(title).push(row(label, typeof value==='boolean' ? (value?'True':'False') : value));
  }
  return '<div class="instrument-panel">'+Array.from(groups,([title,fields])=>
    '<section><h3>'+esc(title)+'</h3><dl class="details telemetry-grid">'+fields.join('')+'</dl></section>'
    ).join('')+'<p class="panel-note">Values follow the spacecraft decoder. Units are shown only when supplied in the field name.</p></div>';
}

function renderMedia(items, previewIndex = {}, message = {}) {
  if (!Array.isArray(items)) return '';
  const tiles = items.flatMap(item => {
    const type = mediaType(item);
    if (!type) return [];
    const source = `data/public/${item.path}`;
    const label = esc(item.label || 'Attachment');
    const download = `<a class="media-download" href="${source}" download>Download file</a>`;
    let preview = '';
    if (type === 'image') {
      preview = `<img src="${source}" alt="${label}" loading="lazy" decoding="async">`;
    } else if (type === 'audio') {
      preview = `<audio src="${source}" controls preload="metadata" aria-label="${label}"></audio>`;
    } else if (type === 'video') {
      preview = `<video src="${source}" controls playsinline preload="metadata" aria-label="${label}"></video>`;
    } else if (type === 'tiff') {
      const inlinePath = item.preview?.path;
      const path = pngPreviewPath.test(inlinePath) ? inlinePath : previewIndex?.[item.path]?.path;
      preview = pngPreviewPath.test(path)
        ? `<img src="data/public/${path}" alt="${label}" decoding="async">`
        : '<p class="media-preview-note">TIFF preview unavailable. Download the original file.</p>';
    } else if (type === 'text') {
      preview = `<pre class="media-text-preview" data-text-preview="${item.path}" aria-label="${label}" tabindex="0">Loading preview…</pre>`;
    }
    return `<figure class="media-tile">${preview}
      <figcaption><span>${label}</span>${download}</figcaption></figure>`;
  });
  return tiles.length
    ? `<article class="panel span-two"><h2>Received media</h2>${renderMorseCard(message)}
        <div class="received-media">${tiles.join('')}</div></article>`
    : '';
}

async function addPayload(message) {
  const id = message.id;
    if (!message.payload_hex && /^msg-[0-9]+$/.test(id)) {
      const supplement = await json(`data/public/payloads/${id}.json`).catch(() => null);
      if (supplement?.id === id && supplement.received_at === message.received_at &&
          typeof supplement.payload_hex === 'string' && /^(?:[0-9a-f]{2})+$/i.test(supplement.payload_hex) &&
          (message.telemetry?.type === 'aprs_telemetry'
            ? supplement.payload_hex.length <= 1024
            : supplement.payload_hex.length === 2 * (message.packet_length_bytes ?? (message.telemetry?.type === 'orbcomm_ephemeris' ? 24 : NaN)))) {
        message.payload_hex = supplement.payload_hex;
      }
    }
}


function formatTinyGSValue(rawHex, encoding, repeated = false) {
  let value = '0x' + rawHex;

  if (typeof rawHex === 'string' &&
      /^[0-9a-f]{8}$/i.test(rawHex)) {

    const bytes = Uint8Array.from(
      rawHex.match(/../g),
      byte => parseInt(byte, 16)
    );

    const view = new DataView(bytes.buffer);

    if (encoding === 'float32_le') {
      const number = view.getFloat32(0, true);

      if (Number.isFinite(number)) {
        value = number.toFixed(6);
      }
    } else if (encoding === 'uint32_le') {
      value = String(view.getUint32(0, true));
    } else if (rawHex === '00000000') {
      value = '0';
    }
  }

  return value + (repeated ? ' (repeated)' : '');
}

function kowsarPanel(m, compact = false) {
  const app = m.application_telemetry;

  if (app?.decoder === 'kowsar_tinygs_f2' &&
      Array.isArray(app.records) && app.records.length) return compact ? applicationTelemetryPanel(m) : '';

  const t = m.telemetry;
  if (m.satellite?.norad_id !== 67264 || m.crc_valid !== true ||
      m.decoder_name !== 'lora' || m.protocol !== 'LORA' || t?.type !== 'lora_frame' ||
      t.sf !== 8 || t.bandwidth_hz !== 125000 || t.length !== 87 ||
      m.packet_length_bytes !== 87 || typeof m.payload_hex !== 'string' ||
      !/^54494e594753f2[0-9a-f]{160}$/i.test(m.payload_hex)) return '';
  const seen = new Map(), records = [];
  for (const word of m.payload_hex.toUpperCase().slice(14).match(/.{20}/g)) {
    const extended = /^88066018570[12]/.test(word);
    if (!extended && !/^060660(15430[123]|30430[12]|314301|114301)/.test(word)) return '';
    const key = word.slice(6,8)+' / '+word.slice(10,12);
    const value = word.slice(12);
    const group = word.slice(6, 8);
    const encoding =
      group === '15' || group === '11' ? 'float32_le' :
      extended || group === '31' ? 'uint32_le' :
      'undetermined';

    records.push(row(
      'Channel ' + key,
      formatTinyGSValue(value, encoding, seen.get(key) === value) + (extended ? ' · raw ' + value : '')
    ));
    seen.set(key,value);
  }
  return '<h3>TinyGS · F2</h3><p>8 records across '+seen.size+
    ' channels. Values are shown in transmission order. Sensor names, units and numeric encodings are unconfirmed.</p>'+
    '<dl class="details telemetry-grid">'+records.join('')+'</dl>';
}


async function addReceptionMetadata(message) {
  if (!/^msg-[0-9]+$/.test(message.id)) return;

  try {
    const extra = await json(
      `data/public/metadata/${message.id}.json`
    );

    if (extra.id !== message.id ||
        Date.parse(extra.received_at) !==
        Date.parse(message.received_at)) return;

    function missing(value) {
      return value == null ||
        value === '' ||
        value === 'unknown' ||
        value === 'Not available';
    }

    for (const key of [
      'satellite', 'satellite_position', 'rf'
    ]) {
      if (!extra[key] ||
          typeof extra[key] !== 'object') continue;

      message[key] ||= {};

      for (const [field, value] of
           Object.entries(extra[key])) {
        if (missing(message[key][field]) ||
            (key === 'satellite' && field === 'name' &&
             /^ORBCOMM \(RF ID 0x[0-9A-F]{2}\)$/.test(message[key][field]) &&
             /^ORBCOMM FM\d+$/.test(value))) {
          message[key][field] = value;
        }
      }
    }

    for (const key of [
      'station_name', 'receiver', 'antenna',
      'decoder_version', 'packet_length_bytes',
      'crc_valid', 'iq_verified',
      'protocol_analysis', 'application_telemetry',
      'pass_track'
    ]) {
      if (missing(message[key]) &&
          extra[key] != null) {
        message[key] = extra[key];
      }
    }
    if (
      (!Array.isArray(message.media) || !message.media.length) &&
      Array.isArray(extra.media) &&
      extra.media.length &&
      extra.telemetry?.type === 'satellite_media' &&
      extra.media.every(item =>
        item &&
        /^media\/[a-f0-9]{64}\.(png|jpe?g)$/.test(item.path) &&
        Number.isSafeInteger(item.size_bytes) &&
        item.size_bytes > 0 &&
        item.size_bytes <= (
          message.protocol === 'LRPT' ? 8 : 4
        ) * 1024 * 1024
      )
    ) {
      message.media = extra.media;
      message.telemetry = extra.telemetry;

      for (const key of ['image_product', 'image_optimization']) {
        if (extra[key] != null) message[key] = extra[key];
      }
    }

    if (extra.application_telemetry?.decoder === 'funcube_1') {
      message.application_telemetry = extra.application_telemetry;

      if (extra.funcube_whole_orbit?.decoder === 'funcube_1') {
        message.funcube_whole_orbit = extra.funcube_whole_orbit;
      } else {
        delete message.funcube_whole_orbit;
      }
    }

  } catch {
    // Older records remain readable without enrichment.
  }
}


function protocolAnalysisPanel(message) {
  const protocol = message.protocol_analysis;

  if (!protocol || typeof protocol !== 'object') return '';

  function callsign(address) {
    if (!address?.callsign) return undefined;

    return address.ssid
      ? `${address.callsign}-${address.ssid}`
      : address.callsign;
  }

  if (protocol.structure_valid === false) {
    return `
      <div style="margin-top:20px">
        <h3>Protocol analysis</h3>
        <dl class="details telemetry-grid">
          ${row('Structure', 'Invalid AX25 structure')}
          ${row('Reason', protocol.reason)}
        </dl>
        <p class="panel-note">
          Historical decoder output. Original payload preserved.
          The recorded protocol structure could not be validated.
        </p>
      </div>`;
  }

  if (protocol.structure_valid !== true) return '';

  const fields = [
    ['Structure', 'Valid AX25 address structure'],
    ['Source', callsign(protocol.source)],
    ['Destination', callsign(protocol.destination)],
    ['Frame type', protocol.frame_type],
    ['Control', protocol.control],
    ['PID', protocol.pid],
    ['Header bytes', protocol.header_bytes],
    ['Application payload bytes', protocol.information_bytes],
    ['Content type', protocol.content_type]
  ];

  if (Array.isArray(protocol.digipeaters) &&
      protocol.digipeaters.length) {
    fields.push([
      'Digipeaters',
      protocol.digipeaters.map(callsign).join(', ')
    ]);
  }

  return `
    <div style="margin-top:20px">
      <h3>Protocol analysis</h3>
      <dl class="details telemetry-grid">
        ${fields
          .filter(([, value]) => value != null)
          .map(([key, value]) => row(key, value))
          .join('')}
      </dl>
      <p class="panel-note">
        Structural validation is not independent CRC verification.
      </p>
    </div>`;
}




function funcubeThermalChart(records, component) {
  if (!Array.isArray(records)) return '';
  if (!['panel', 'chassis'].includes(component)) return '';

  const samples = new Map();

  for (const record of records.slice(0, 104)) {
    const index = record?.sample_index;

    if (!Number.isInteger(index) || index < 0 || index >= 104)
      continue;

    if (!samples.has(index)) samples.set(index, record);
  }

  const series = [
    {
      label: 'Black ' + component,
      field: 'black_' + component + '_temperature_c',
      color: '#57b9ff'
    },
    {
      label: 'Silver ' + component,
      field: 'silver_' + component + '_temperature_c',
      color: '#f5bc65'
    }
  ].map(s => ({
    ...s,
    points: [...samples.entries()]
      .filter(([, r]) => Number.isFinite(r[s.field]))
      .map(([index, r]) => ({index, value: r[s.field]}))
      .sort((a, b) => a.index - b.index)
  }));

  const values = series.flatMap(s => s.points.map(p => p.value));

  if (!values.length) return '';

  let min = Math.min(...values);
  let max = Math.max(...values);

  const padding = Math.max(0.5, (max - min) * 0.1);

  min -= padding;
  max += padding;

  const x = index => 52 + 640 * index / 103;
  const y = value => 170 - 145 * (value - min) / (max - min);

  const grid = Array.from({length: 5}, (_, i) => {
    const value = min + (max - min) * i / 4;

    return `<line x1="52" x2="692" y1="${y(value)}"
      y2="${y(value)}" stroke="currentColor" opacity=".15"/>
      <text x="44" y="${y(value) + 4}" text-anchor="end"
      fill="currentColor" font-size="10">${value.toFixed(1)}</text>`;
  }).join('');

  const lines = series.map(s => {
    const segments = [];
    let segment = [];

    for (const point of s.points) {
      if (segment.length &&
          point.index !== segment.at(-1).index + 1) {
        segments.push(segment);
        segment = [];
      }

      segment.push(point);
    }

    if (segment.length) segments.push(segment);

    return segments.map(points => `
      <polyline fill="none" stroke="${s.color}"
        stroke-width="2"
        points="${points.map(p =>
          `${x(p.index)},${y(p.value)}`
        ).join(' ')}"/>
      ${points.map(p => `
        <circle cx="${x(p.index)}" cy="${y(p.value)}"
          r="2.8" fill="${s.color}">
          <title>${esc(s.label)} · Sample ${p.index + 1}
          · ${p.value.toFixed(2)} °C</title>
        </circle>`).join('')}
    `).join('');
  }).join('');

  return `<figure style="margin:18px 0">
    <h3>${esc(component === 'panel'
      ? 'Panel thermal experiment'
      : 'Chassis thermal experiment')}</h3>

    <svg viewBox="0 0 720 215" role="img"
      aria-label="${esc(component)} temperature by orbit sample"
      style="display:block;width:100%;height:auto">

      ${grid}
      ${lines}

      <g fill="currentColor" font-size="11">
        <text x="10" y="14">°C</text>
        <text x="52" y="188">1</text>
        <text x="372" y="188" text-anchor="middle">52</text>
        <text x="692" y="188" text-anchor="end">104</text>
        <text x="372" y="208" text-anchor="middle">
          Whole Orbit sample
        </text>
      </g>
    </svg>

    <div style="display:flex;gap:18px;flex-wrap:wrap">
      ${series.map(s => `
        <span style="color:${s.color}">
          ● ${esc(s.label)} (${s.points.length})
        </span>`).join('')}
    </div>

    <figcaption class="panel-note">
      Experimental parser-derived temperatures.
      Measurement timestamps unknown.
      Missing samples are not interpolated.
    </figcaption>
  </figure>`;
}

function funcubeTelemetryPanel(message) {
  const app = message.application_telemetry;

  if (app?.decoder !== 'funcube_1') return '';

  const assembly = message.funcube_whole_orbit;
  const validAssembly =
    assembly?.decoder === 'funcube_1' &&
    assembly.packet_type === 'WO-ASSEMBLED' &&
    Array.isArray(assembly.records) &&
    assembly.records.length <= 104;

  function label(key) {
    return key
      .replace(/_temperature_c$/, ' temperature (°C)')
      .replace(/_/g, ' ');
  }

  function numericRows(values) {
    if (!values || typeof values !== 'object') return '';

    return Object.entries(values)
      .filter(([, value]) =>
        typeof value === 'number' && Number.isFinite(value)
      )
      .map(([key, value]) => row(label(key), value))
      .join('');
  }

  function sampleRows(records, limit) {
    if (!Array.isArray(records)) return '';

    return records.slice(0, limit).map(record => {
      if (!record || typeof record !== 'object') return '';

      const fields = Object.entries(record)
        .filter(([key, value]) =>
          key !== 'sample_index' && (
            (typeof value === 'number' && Number.isFinite(value)) ||
            (Array.isArray(value) &&
              value.every(v => typeof v === 'number' && Number.isFinite(v)))
          )
        )
        .map(([key, value]) =>
          row(label(key), Array.isArray(value) ? value.join(', ') : value)
        )
        .join('');

      return `<details style="margin-top:8px">
        <summary>Sample ${Number.isInteger(record.sample_index)
          ? record.sample_index + 1 : '?'}</summary>
        <dl class="details telemetry-grid">${fields}</dl>
      </details>`;
    }).join('');
  }

  const sourceIds = validAssembly &&
    Array.isArray(assembly.source_message_ids)
      ? assembly.source_message_ids
          .filter(id => Number.isSafeInteger(id) && id > 0)
          .join(', ')
      : '';

  return `
    <div style="margin-top:20px">
      <h3>FUNcube-1 · Scientific telemetry</h3>

      <p class="panel-note">
        Experimental decoding. Temperature conversions use the
        gr-satellites FUNcube parser. Raw sensor counts are not
        calibrated physical measurements. Independent scientific
        validation is pending.
      </p>

      <dl class="details telemetry-grid">
        ${row('Packet type', app.packet_type)}
        ${row('Sequence candidate', app.sequence_candidate)}
        ${row('Calibration source', app.calibration_source)}
        ${row('Measurement time', 'Unknown')}
        ${row('Scientific validation', 'Pending')}
      </dl>

      ${app.decoded_text ? `
        <h3>Fitter message</h3>
        <dl class="details telemetry-grid">
          ${row('Decoded text', app.decoded_text)}
        </dl>` : ''}

      ${app.numeric_fields ? `
        <h3 style="margin-top:20px">Realtime telemetry</h3>
        <dl class="details telemetry-grid">
          ${numericRows(app.numeric_fields)}
        </dl>` : ''}

      ${Array.isArray(app.records) && app.records.length ? `
        <h3 style="margin-top:20px">Frame measurements</h3>
        <p class="panel-note">
          Individual frame samples. These may also appear in
          the reconstructed Whole Orbit dataset.
        </p>
        ${!validAssembly ? `
          ${funcubeThermalChart(app.records, 'panel')}
          ${funcubeThermalChart(app.records, 'chassis')}
        ` : ''}
        ${sampleRows(app.records, 20)}
      ` : ''}

      ${validAssembly ? `
        <h3 style="margin-top:20px">Whole Orbit recovery</h3>

        <dl class="details telemetry-grid">
          ${row('Status', assembly.complete === true
            ? 'Complete' : 'Partial')}
          ${row('Recovered packets',
            assembly.chunk_count + ' / 12')}
          ${row('Recovered samples',
            assembly.record_count + ' / 104')}
          ${row('Cross-frame recovered samples',
            assembly.recovered_cross_frame_records)}
          ${row('First reception (UTC)',
            assembly.first_reception_at)}
          ${row('Last reception (UTC)',
            assembly.last_reception_at)}
          ${row('Assembly scope', assembly.assembly_scope)}
          ${row('Source message IDs', sourceIds)}
          ${row('Measurement timestamps', 'Unknown')}
        </dl>

        <p class="panel-note">
          Reception timestamps are not measurement timestamps.
          Reconstructed samples are not additional satellite messages.
        </p>

        ${funcubeThermalChart(assembly.records, 'panel')}
        ${funcubeThermalChart(assembly.records, 'chassis')}

        <details style="margin-top:15px">
          <summary>View reconstructed measurements
            (${assembly.records.length})</summary>
          ${sampleRows(assembly.records, 104)}
        </details>
      ` : ''}
    </div>`;
}

function applicationTelemetryPanel(message) {
  const app = message.application_telemetry;

  if (app?.decoder === 'funcube_1') {
    return funcubeTelemetryPanel(message);
  }

  if (!app || typeof app !== 'object') return '';

  const records = app.decoder === 'kowsar_tinygs_f2' &&
    Array.isArray(app.records) ? app.records : [];
  const numericFields = app.decoder === 'connecta_t1_2' &&
    Array.isArray(app.numeric_fields)
    ? app.numeric_fields : [];


  const fields = [
    ['Decoder', app.decoder],
    ['Decoder version', app.decoder_version],
    ['Application bytes', app.application_bytes],
    ['Packet type', app.packet_type],
    ['Records', app.record_count],
    ['Channels', app.channel_count],
    ['Sequence candidate', app.sequence_candidate],
    ['Subtype candidate', app.subtype_candidate],
    ['Raw identifier', app.identifier_raw],
    ['Timestamp candidate (UTC)', app.timestamp_candidate],
    ['Event timestamp candidate (UTC)', app.event_timestamp_candidate],
    ['Uptime candidate (seconds)', app.uptime_seconds_candidate],
    ['Uptime candidate (days)', app.uptime_seconds_candidate != null
      ? (app.uptime_seconds_candidate / 86400).toFixed(3) : null],
    ['Boot timestamp candidate (UTC)', app.boot_timestamp_candidate],
    ['Decoded text', app.decoded_text]
  ];

  return `
    <div style="margin-top:20px">
      <h3>Application telemetry</h3>
      <p class="panel-note">
        Experimental interpretation — field semantics have not
        been independently verified.
      </p>
      <dl class="details telemetry-grid">
        ${fields
          .filter(([, value]) => value != null)
          .map(([key, value]) => row(key, value))
          .join('')}
      </dl>
      ${numericFields.length ? `
        <h3 style="margin-top:20px">CONNECTA · Numeric values</h3>
        <p class="panel-note">
          Numeric interpretations only.
          Sensor identities, units and field meanings
          remain unconfirmed.
        </p>
        <dl class="details telemetry-grid">
          ${numericFields.map(f => row(
            f.name + ' (offset ' + f.offset + ')',
            f.value
          )).join('')}
        </dl>` : ''}
      ${records.length ? `
        <h3 style="margin-top:20px">TinyGS · Channel values</h3>
        <p class="panel-note">
          Sensor names, units and numeric encodings are unconfirmed.
          Repeated records are preserved in transmission order.
        </p>
        <dl class="details telemetry-grid">
          ${records.map(r => row(
            'Channel ' + r.channel,
            formatTinyGSValue(
              r.raw_hex,
              r.encoding_candidate,
              r.repeated
            ) + (r.record_prefix === '8806601857' ? ' · raw ' + r.raw_hex : '')
          )).join('')}
        </dl>` : ''}
    </div>`;
}


function moveTelemetryDataPanel() {
    const telemetry = document.getElementById(
        "telemetry-data-panel"
    );

    const orbital = [...document.querySelectorAll("h2")]
        .find(h => h.textContent.trim() === "Satellite coordinates")
        ?.closest(".panel");

    if (!telemetry || !orbital) return;

    orbital.after(telemetry);
    telemetry.style.marginBottom = "20px";
}

function moveRawPayloadPanel() {
    const headings = [...document.querySelectorAll("h2")];

    const decoded = headings.find(
        h => h.textContent.trim() === "Message & telemetry"
    )?.closest(".panel");

    const raw = headings.find(
        h => h.textContent.trim() === "HEX & ASCII representation"
    )?.closest(".panel");

    if (!decoded || !raw || decoded === raw) return;

    decoded.after(raw);
    raw.style.marginBottom = "20px";
}

function moveDecodedDataPanel() {
    const decodedHeading = [...document.querySelectorAll("h2")]
        .find(h => h.textContent.trim() === "Message & telemetry");

    if (decodedHeading) {
        decodedHeading.style.marginBottom = "12px";
    }

  const content = document.getElementById('detail-content');
  if (!content) return;

  const heading = Array.from(
    content.querySelectorAll('h2')
  ).find(element =>
    element.textContent.trim() === 'Message & telemetry'
  );

  if (!heading) return;

  const panel = heading.closest('.panel');
  if (!panel) return;

  panel.style.marginBottom = "20px";

  const telemetryPanel = document.getElementById(
    'telemetry-data-panel'
  );

  content.prepend(panel);

  if (telemetryPanel) {
    telemetryPanel.style.marginBottom = "20px";

    if (telemetryPanel.querySelector('h3, dl')) {
      panel.after(telemetryPanel);

      const firstSection = telemetryPanel.querySelector(
        '.eyebrow + div'
      );

      if (firstSection) {
        firstSection.style.marginTop = "0";
      }
    } else {
      telemetryPanel.remove();
    }
  }
}

function renderPassTrack(track) {
  if (!Array.isArray(track) || track.length < 2) return '';
  const points = track.filter(p => Array.isArray(p) && p.length === 3 &&
    Number.isFinite(Date.parse(p[0])) && Number.isFinite(Number(p[1])) &&
    Number.isFinite(Number(p[2])) && Number(p[2]) >= 0 && Number(p[2]) <= 90);
  if (points.length < 2) return '';
  const peak = points.reduce((best, point) => Number(point[2]) > Number(best[2]) ? point : best);
  const xy = point => {
    const radius = 180 * (1 - Number(point[2]) / 90);
    const angle = Number(point[1]) * Math.PI / 180;
    return [220 + radius * Math.sin(angle), 220 - radius * Math.cos(angle)];
  };
  const path = points.map((point, index) => {
    const [x, y] = xy(point);
    return `${index ? 'L' : 'M'}${x.toFixed(1)} ${y.toFixed(1)}`;
  }).join(' ');
  const marker = (point, kind, label) => {
    const [x, y] = xy(point);
    const labelX = Math.max(42, Math.min(398, x));
    const labelY = kind === 'start' ? y + 24 : y - 14;
    return `<circle class="pass-track-${kind}" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="8"/>` +
      `<text class="pass-track-label pass-track-label-${kind}" x="${labelX.toFixed(1)}" y="${labelY.toFixed(1)}" text-anchor="middle">${label}</text>`;
  };
  const time = point => new Date(point[0]).toISOString().slice(11, 19);
  const tableRow = (label, point) => `<tr><th scope="row">${label}</th>` +
    `<td>${time(point)}</td><td>${Number(point[1]).toFixed(2)}°</td>` +
    `<td>${Number(point[2]).toFixed(2)}°</td></tr>`;
  return `<article class="panel pass-track-panel span-two">
    <div class="eyebrow">SATELLITE PASS</div><h2>Direction and elevation</h2>
    <div class="pass-track-chart">
      <svg viewBox="0 0 440 470" role="img" aria-label="Satellite pass: arrival ${time(points[0])} UTC, peak elevation ${Number(peak[2]).toFixed(2)} degrees, departure ${time(points.at(-1))} UTC">
        <path class="pass-track-south" d="M40 220 A180 180 0 0 0 400 220 Z"/>
        <circle class="pass-track-ring" cx="220" cy="220" r="180"/>
        <circle class="pass-track-ring" cx="220" cy="220" r="120"/>
        <circle class="pass-track-ring" cx="220" cy="220" r="60"/>
        <path class="pass-track-axis" d="M220 40 V400 M40 220 H400"/>
        <text class="pass-track-cardinal" x="220" y="25" text-anchor="middle">North (0°)</text>
        <text class="pass-track-cardinal" x="220" y="432" text-anchor="middle">South (180°)</text>
        <text class="pass-track-cardinal" x="18" y="227" text-anchor="middle">W</text>
        <text class="pass-track-cardinal" x="422" y="227" text-anchor="middle">E</text>
        <text class="pass-track-altitude" x="190" y="103">30°</text>
        <text class="pass-track-altitude" x="190" y="163">60°</text>
        <text class="pass-track-altitude" x="190" y="225">90°</text>
        <circle class="pass-track-zenith" cx="220" cy="220" r="6"/>
        <path class="pass-track-route" d="${path}"/>
        ${marker(points[0], 'start', time(points[0]).slice(0, 5))}${marker(peak, 'peak', Number(peak[2]).toFixed(2) + '°')}${marker(points.at(-1), 'end', time(points.at(-1)).slice(0, 5))}
      </svg>
      <div class="pass-track-legend"><span><i class="pass-track-start"></i>Arrival</span><span><i class="pass-track-peak"></i>Peak</span><span><i class="pass-track-end"></i>Departure</span></div>
    </div>
    <div class="pass-track-table-wrap"><table class="pass-track-table"><thead><tr><th>Stage</th><th>Time (UTC)</th><th>Azimuth</th><th>Elevation</th></tr></thead><tbody>
      ${tableRow('Arrival', points[0])}${tableRow('Peak', peak)}${tableRow('Departure', points.at(-1))}
    </tbody></table></div>
    <p class="panel-note">Predicted from orbital elements. The outer circle is the horizon; the center is directly overhead.</p>
  </article>`;
}

function renderMessage(message, previewIndex) {
  queueMicrotask(() => {
        moveDecodedDataPanel();
        moveRawPayloadPanel();
        moveTelemetryDataPanel();
    });

  const verificationStatus =
    message.verification?.publication_status;

  const verificationLabel =
    verificationStatus === 'morse_eligible'
      ? 'UNVERIFIED · PARTIAL'
      : verificationStatus === 'audio_eligible'
        ? 'UNVERIFIED · AUDIO'
        : verificationStatus === 'raw_transport_eligible'
      ? 'UNVERIFIED · RAW TRANSPORT'
      : verificationStatus === 'unverified_eligible'
        ? 'UNVERIFIED'
        : '';

  const satellite = message.satellite || {};
  const rf = message.rf || {};
  const position =
    message.satellite_position ||
    message.position ||
    {};

  const telemetry = message.telemetry || {};
  const raw = message.raw_payload || {};
  const ephemeris = telemetry.type === 'orbcomm_ephemeris';
  const altitude = position.altitude_km ?? (ephemeris ? telemetry.altitude_km : null);

  const satelliteName =
    satellite.name ||
    message.satellite_name ||
    'Unknown satellite';

  $('message-subtitle').textContent =
    `${satelliteName} · ${date(message.received_at)} · ${message.id}${message.demo ? ' · Demo reception' : ''}${verificationLabel ? ' · ' + verificationLabel : ''}`;

  document.title = `${satelliteName} · Ground Station`;

  const hex =
    message.payload_hex ??
    raw.hex ??
    message.raw_hex;

  const ascii =
    message.payload_ascii ??
    raw.ascii ??
    message.ascii_payload ??
    (typeof hex === 'string' && /^(?:[0-9a-f]{2})+$/i.test(hex)
      ? hex.match(/../g).map(pair => {
          const byte = parseInt(pair, 16);
          return byte >= 32 && byte <= 126 ? String.fromCharCode(byte) : '.';
        }).join('') : undefined);

  const latitude =
    position.latitude ??
    satellite.latitude ?? (ephemeris ? telemetry.latitude_deg : null);

  const longitude =
    position.longitude ??
    satellite.longitude ?? (ephemeris ? telemetry.longitude_deg : null);

  const frequency =
    message.frequency_hz ??
    rf.frequency_hz;

  $('detail-content').innerHTML = `
    <section class="detail-grid">
      ${renderMedia(message.media, previewIndex, message)}

      <article class="panel">
        <div class="panel-head">
          <div>
            <div class="eyebrow">SATELLITE</div>
            <h2>${esc(satelliteName)}</h2>
          </div>
          <span class="status-pill">
            ${esc(verificationLabel || message.status || 'RECORDED')}
          </span>
        </div>

        <dl class="details">
          ${row('NORAD catalog ID', satellite.norad_id ?? message.norad_id ?? (ephemeris ? 'RF ID not matched to catalog' : null))}
          ${row('COSPAR ID', satellite.cospar_id ?? (ephemeris ? 'RF ID not matched to catalog' : null))}
          ${ephemeris ? row('RF ID', telemetry.satellite_id) : ''}
          ${row('Satellite type', satellite.type)}
          ${row('Operator', satellite.operator)}
          ${row('Orbit', satellite.orbit_type)}
          ${row(
            'Altitude',
            altitude == null
              ? null
              : `${altitude} km`
          )}
        </dl>
      </article>

      <article class="panel">
        <div class="eyebrow">ORBITAL POSITION AT RECEPTION</div>
        <h2>Satellite coordinates</h2>

        <dl class="details">
          ${row('Latitude', latitude == null ? null : `${latitude}°`)}
          ${row('Longitude', longitude == null ? null : `${longitude}°`)}
          ${row(
            'Altitude',
            altitude == null
              ? null
              : `${altitude} km`
          )}
          ${row(
            'Azimuth',
            position.azimuth_deg == null
              ? null
              : `${position.azimuth_deg}°`
          )}
          ${row(
            'Elevation',
            position.elevation_deg == null
              ? null
              : `${position.elevation_deg}°`
          )}
          ${position.distance_km == null ? '' :
      row('Slant range', `${position.distance_km} km`)}
          ${position.orbital_elements_epoch == null ? '' :
      row('Orbital elements epoch',
          date(position.orbital_elements_epoch))}
          ${row('Position epoch', position.gps_week == null ? date(position.timestamp) :
            `GPS week ${position.gps_week} · ${position.gps_seconds_of_week} s`)}
          ${ephemeris ? row('Earth-fixed speed', `${telemetry.speed_km_s} km/s`) : ''}
        </dl>

        <p class="panel-note">
          ${esc(position.source || (ephemeris ? 'Satellite-reported ephemeris' : 'Position supplied by the station'))}
        </p>
      </article>

      ${renderPassTrack(message.pass_track)}

      <article class="panel">
        <div class="eyebrow">RF RECEPTION</div>
        <h2>Radio frequency details</h2>

        <dl class="details">
          ${row(ephemeris ? 'Downlink frequency' : 'Center frequency', freq(frequency))}
          ${rf.center_frequency_hz == null ? '' : row('IQ capture center', freq(rf.center_frequency_hz))}
          ${row('Modulation', message.modulation || rf.modulation || message.protocol)}
          ${row('Protocol', message.protocol)}
          ${row(
            'Symbol rate',
            rf.symbol_rate_baud
              ? `${rf.symbol_rate_baud} baud`
              : null
          )}
          ${row(
            rf.bandwidth_kind === 'channel_extraction' ? 'Extraction bandwidth' : 'Bandwidth',
            rf.bandwidth_hz
              ? `${rf.bandwidth_hz} Hz`
              : null
          )}
          ${row(
            'SNR',
            (message.snr_db ?? rf.snr_db) == null
              ? (ephemeris ? 'Not measured' : null)
              : `${message.snr_db ?? rf.snr_db} dB`
          )}
          ${row(
            'RSSI',
            rf.rssi_dbm == null
              ? (ephemeris ? 'Not measured' : null)
              : `${rf.rssi_dbm} dBm`
          )}
          ${row(
            rf.doppler_source === 'SGP4 prediction'
      ? 'Doppler shift (predicted)'
      : rf.doppler_source === 'ephemeris' ? 'Doppler shift (derived)' : 'Doppler shift',
            rf.doppler_hz == null
              ? null
              : `${rf.doppler_hz} Hz`
          )}
        </dl>
      </article>

      <article class="panel">
        <div class="eyebrow">RECEIVER & DECODER</div>
        <h2>Reception metadata</h2>

        <dl class="details">
          ${row('Received at (UTC)', date(message.received_at))}
          ${row('Station', message.station_name)}
          ${row('Receiver', message.receiver || message.hardware?.receiver)}
          ${row('Antenna', message.antenna)}
          ${row(
            'Sample rate',
            rf.sample_rate_hz
              ? `${rf.sample_rate_hz} samples/s`
              : null
          )}
          ${rf.capture_bandwidth_hz == null ? '' :
      row('IQ capture bandwidth',
          `${rf.capture_bandwidth_hz} Hz`)}
          ${message.iq_verified === true ?
      row('IQ integrity', 'Verified') : ''}
          ${row('Decoder', message.decoder_name)}
          ${row('Decoder version', message.decoder_version)}
          ${row(
            'Packet length',
            message.packet_length_bytes == null
              ? null
              : `${message.packet_length_bytes} bytes`
          )}
          ${message.checksum?.algorithm === 'Fletcher-16'
            ? row('Fletcher-16 checksum', message.checksum.valid ? 'Verified' : 'Failed')
            : row(
            'CRC valid',
            message.crc_valid == null
              ? null
              : message.crc_valid
                ? 'Yes'
                : 'No'
          )}
        </dl>
      </article>

      <article class="panel span-two">
        <div class="eyebrow">RAW PAYLOAD</div>
        <h2>HEX & ASCII representation</h2>

        <div class="payload-columns">
          <div>
            <h3>HEX</h3>
            <pre class="code-payload">${esc(hex)}</pre>
          </div>

          <div>
            <h3>ASCII</h3>
            <pre class="code-payload">${esc(ascii)}</pre>
          </div>
        </div>

        <p class="panel-note">
          ASCII is a best-effort text representation;
          binary payloads may contain non-printable bytes.
        </p>
      </article>

      <article class="panel span-two">
        <div class="eyebrow">DECODED DATA</div>
        <h2>Message & telemetry</h2>

        <div class="decoded-message">
          ${esc(
            message.decoded_message ??
            message.payload_text ??
            'No decoded message is available.'
          )}
        </div>
      </article>

      <article class="panel span-two" id="telemetry-data-panel">
        <div class="eyebrow">TELEMETRY DATA</div>
        ${scienceReadings(message)}
        ${kowsarPanel(message)}
        ${protocolAnalysisPanel(message)}
        ${applicationTelemetryPanel(message)}

        ${
          telemetry.type === "satellite_measurements" ? instrumentPanel(telemetry) : Object.keys(telemetry).length
            ? `<dl class="details telemetry-grid">
                ${Object.entries(telemetry)
                  .map(([key, value]) => row(key, value))
                  .join('')}
              </dl>`
             : (message.protocol_analysis || message.application_telemetry)
              ? ''
              : `<p class="panel-note">
                No protocol-specific telemetry fields have been decoded for this record.
              </p>`
        }
      </article>

    </section>
  `;
}

async function visibleReadings(items) {
  if (!items.some(m => m.protocol === 'LRPT' && m.media?.length)) return items;
  const hidden = new Set(await json('assets/dark-lrpt.json'));
  return items.flatMap(m => {
    if (m.protocol !== 'LRPT' || !Array.isArray(m.media) || !m.media.length) return [m];
    const media = m.media.filter(file => !hidden.has(file.path));
    if (!media.length && m.telemetry?.type === 'satellite_media') return [];
    return [{...m, media}];
  });
}

function noVisibleImages() {
  $('detail-content').innerHTML = '<div class="panel empty">No usable image was recovered from this reception.</div>';
}

async function renderPass(params) {
  const match = g => g.items.some(m=>m.id===params.get('id')) &&
    (!params.has('pass') || (g.identity===params.get('pass') &&
    g.start===Number(params.get('start'))));
  const feed = await json('data/public/latest.json').catch(()=>null);
  const group = feed?.latest_passes?.find(match) ||
    (await json('data/public/passes.json')).passes.find(match);
  if (!group) return false;
  if (!params.has('pass') && group.items.length < 2) return false;
  // Match the original ID before filtering so old pass links still resolve.
  const enriched = group.items.map(item => ({...item}));

  await Promise.all(enriched.map(async item => {
    if (
      item.telemetry?.type === 'satellite_media' &&
      !item.media?.length
    ) {
      await addReceptionMetadata(item);
    }
  }));

  const items = await visibleReadings(enriched);
  if (!items.length) {
    $('message-subtitle').textContent = group.name;
    noVisibleImages();
    return true;
  }
  document.title = group.name+' · Ground Station';
  $('message-subtitle').textContent = group.name+' · '+items.length+
    (items.length===1?' message':' messages')+' · '+date(items.at(-1).received_at);
  const back = document.querySelector('.page-heading .back-link');
  back.insertAdjacentHTML('afterend',
    ' <a class="back-link" href="./#message-list">← Latest messages</a>');
  $('detail-content').innerHTML = items.map((item,i)=>{
    const query = new URLSearchParams({id:item.id,page:item.archive_page});
    return `<details class="pass-reading" name="readings" ${i===0?'open':''}>
      <summary><strong>${esc(date(item.received_at))}</strong>
        <span>${esc(item.protocol || item.decoder_name)} · ${esc(freq(item.frequency_hz))}</span></summary>
      <div class="reading-body">${scienceReadings(item)}<div class="decoded-message">${item.verification?.publication_status === 'raw_transport_eligible' ? 'UNVERIFIED · RAW TRANSPORT · ' : item.verification?.publication_status === 'morse_eligible' ? 'UNVERIFIED · PARTIAL · ' : item.verification?.publication_status === 'audio_eligible' ? 'UNVERIFIED · AUDIO · ' : item.verification?.publication_status === 'unverified_eligible' ? 'UNVERIFIED · ' : ''}${esc(item.decoded_message||'Media reception')}</div>
        ${instrumentPanel(item.telemetry)}${renderMedia(item.media)}
        <a class="primary-link" href="message.html?${esc(query)}">Full reception record ↗</a>
      </div></details>`;
  }).join('');
  document.querySelectorAll('details.pass-reading').forEach((detail,i)=>{
    const item = items[i];
    if (item.telemetry?.type !== 'lora_frame' || item.telemetry.length !== 87) return;
    async function show() {
      if (!detail.open || detail.dataset.loaded) return;
      detail.dataset.loaded='1';
      try {
        const m = await findMessage(item.id,item.archive_page);
        if (!m || m.received_at !== item.received_at) return;
        await addPayload(m);
        detail.querySelector('.decoded-message').insertAdjacentHTML('afterend',kowsarPanel(m, true));
      } catch { delete detail.dataset.loaded; }
    }
    detail.addEventListener('toggle',show);
    show();
  });
  return true;
}

(async () => {
  const params = new URLSearchParams(location.search);
  const id = params.get('id');

  if (!id) {
    $('detail-content').innerHTML =
      '<div class="panel empty">No message ID was supplied.</div>';
    return;
  }

  try {
    if (params.has('pass') && await renderPass(params)) return;
    const registry = await json('data/public/retractions.json').catch(() => null);
    if (registry?.messages?.[id]?.reason === 'meteor_map_overlay') {
      $('message-subtitle').textContent = id + ' · Withdrawn';
      $('detail-content').innerHTML = '<div class="panel empty">This file was a map overlay. It contained no verified MSU-MR imagery.</div>';
      return;
    }
    const original = await findMessage(id, params.get('page'));
    if (original?.protocol === 'CW' && await renderPass(params)) return;
    if (original) await addReceptionMetadata(original);

    const [message] = original ? await visibleReadings([original]) : [];
    if (original && !message) {
      $('message-subtitle').textContent = original.satellite?.name || 'Meteor LRPT';
      noVisibleImages();
      return;
    }

    if (!message) {
      throw Error('Message not found');
    }

    await addPayload(message);
    const needsTiffIndex = Array.isArray(message.media) && message.media.some(item =>
      mediaType(item) === 'tiff' && !pngPreviewPath.test(item.preview?.path)
    );
    const previewIndex = needsTiffIndex
      ? await json('data/public/media/previews.json').catch(() => ({}))
      : {};
    renderMessage(message, previewIndex);
    await loadTextMediaPreviews();

  } catch (error) {
    console.error(error);

    $('message-subtitle').textContent = 'Unable to load message';

    $('detail-content').innerHTML = `
      <div class="panel empty">
        ${esc(error.message)}.
        Check the message ID and public archive data.
      </div>
    `;
  }
})();

function fsiReadings(m) {
  if (m.verification?.publication_status !== 'morse_eligible' ||
      (m.satellite?.norad_id ?? m.norad_id) !== 68792 ||
      m.frequency_hz !== 437175000 || m.protocol !== 'CW') return '';
  const pattern = /(?<![A-Z0-9.\-])[01] *JS1YQU *FSISAT *[0-9]{1,2} +([0-9]\.[0-9]{2})V *(-?[0-9]\.[0-9]{2})A *(-?[0-9]{1,2}\.[0-9]{2})D(?![A-Z0-9.\-])/g;
  const frames = Array.from(String(m.decoded_message || '').matchAll(pattern));
  if (frames.length < 2) return '';
  return '<h3>FSI-SAT2 · Unverified Morse readings</h3><p>In reception order. The D field has no confirmed unit.</p>' +
    '<dl class="details">' + frames.map((f,i) =>
      `<div><dt>Beacon ${i+1}</dt><dd>${f[1]} V · ${f[2]} A · ${f[3]}D</dd></div>`
    ).join('') + '</dl>';
}

function scienceReadings(message){
  const fsi = fsiReadings(message);
  if (fsi) return fsi;
  const report=message.observation;
  if(!report?.readings?.length)return '';
  return `<h3>Instrument data</h3><p>${report.measured_at?'Measurement time '+esc(report.measured_at):'Measurement time unknown. The record shows reception time.'}</p>
    <dl class="details">${report.readings.map(f=>`<div><dt>${esc(f.name.replaceAll('_',' '))}</dt><dd>${esc(f.value)} ${esc(f.unit||'scale unknown')} · ${esc(f.method||'parser output')} · ${f.verified?'Verified':'Experimental'} · ${esc(f.source||'source unknown')}</dd></div>`).join('')}</dl>`;
}


function renderMorseCard(item) {
  if (item.verification?.publication_status !== 'morse_eligible')
    return '';

  const text = String(item.decoded_message || '');

  if (!/^[A-Z0-9 ]{5,256}$/.test(text)) return '';

  const alphabet = {
    A:'.-', B:'-...', C:'-.-.', D:'-..', E:'.',
    F:'..-.', G:'--.', H:'....', I:'..', J:'.---',
    K:'-.-', L:'.-..', M:'--', N:'-.', O:'---',
    P:'.--.', Q:'--.-', R:'.-.', S:'...', T:'-',
    U:'..-', V:'...-', W:'.--', X:'-..-',
    Y:'-.--', Z:'--..',
    0:'-----', 1:'.----', 2:'..---', 3:'...--',
    4:'....-', 5:'.....', 6:'-....', 7:'--...',
    8:'---..', 9:'----.'
  };

  const words = text.trim().split(/ +/).map(word =>
    `<div class="morse-word">${[...word].map(char =>
      `<div class="morse-character">
        <span class="morse-letter">${char}</span>
        <span class="morse-symbols">
          ${[...alphabet[char]].map(symbol =>
            `<i class="${symbol === '.' ? 'morse-dot' : 'morse-dash'}"></i>`
          ).join('')}
        </span>
      </div>`
    ).join('')}</div>`
  ).join('');

  return `<div class="morse-record">
    <div class="morse-warning">UNVERIFIED · PARTIAL</div>
    <div class="morse-card" role="img" aria-label="Morse code: ${text}">
      ${words}
    </div>
    <div class="morse-note">Morse symbols reconstructed from candidate text.</div>
  </div>`;
}
