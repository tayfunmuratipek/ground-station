'use strict';
const scienceSections = {
  earth:'Earth from Space', photo:'Space Photography', weather:'Space Weather',
  solar:'Solar Activity', radiation:'Space Radiation', magnetic:'Earth’s Magnetic Field',
  cosmic:'Cosmic Events', lab:'Scientific Experiments', text:'Messages from Space',
  audio:'Voices from Space', telemetry:'Satellite Telemetry', technical:'Technical Archive'
};
function classifyItem(item, group) {
  const reading = item.observation?.readings || [];
  const topics = new Set();
  for (const field of reading) {
    const k=field.category;
    topics.add(({magnetic_field:'magnetic',solar_uv:'solar',solar_euv:'solar',solar_xray:'solar',
      energetic_particles:'weather',plasma:'weather',ionosphere:'weather',radiation:'radiation'})[k] ||
      (k.startsWith('gamma')?'radiation':'lab'));
  }
  if(item.observation?.event?.verified===true) topics.add('cosmic');
  if(item.media?.some(m=>m.label==='Image'||m.kind==='image')) topics.add(item.protocol==='LRPT'?'earth':'photo');
  if(item.media?.some(m=>m.label==='Audio'||m.kind==='audio')) topics.add('audio');
  if(item.content_type || (group.identity==='norad:55012' && /^ISTIKBAL GOKLERDEDIR!/i.test(item.decoded_message))) topics.add('text');
  if (!topics.size) topics.add(['satellite_measurements','aprs_telemetry'].includes(item.telemetry?.type)?'telemetry':'technical');
  return [...topics];
}
function observations(groups,hidden) {
  const rows=[];
  for(const g of groups) for(const entry of g.items) {
    const media=(entry.media||[]).filter(m=>!hidden.has(m.path));
    if(entry.media?.length && !media.length) continue;
    const item={...entry,media};
    const topics=classifyItem(item,g);
    rows.push({item,g,topics,important:!['telemetry','technical'].includes(topics[0])});
  }
  return rows.sort((a,b)=>Date.parse(b.item.received_at)-Date.parse(a.item.received_at));
}
function featured(rows) {
  const passes=new Set(), seen=new Set(), result=[];
  for(const {item,g,important,topics} of rows) {
    if(!important||passes.has(g)) continue;
    const key=item.media[0]?.path || (topics.includes('text') ? item.decoded_message.trim().toLowerCase().replace(/\s+/g,' '):item.id);
    if(seen.has(key)) continue;
    seen.add(key); passes.add(g);
    result.push({...passEvents([g])[0],decoded_message:item.decoded_message});
    if(result.length===3) break;
  }
  return result;
}
