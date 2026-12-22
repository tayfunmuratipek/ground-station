const assert = require('node:assert/strict');
const src = require('node:fs').readFileSync('web/assets/message.js','utf8');
const panel = require('node:vm').runInNewContext(src.split('(async () => {')[0]+';kowsarPanel',{});
const msg = {satellite:{norad_id:67264},crc_valid:true,decoder_name:'lora',protocol:'LORA',
  telemetry:{type:'lora_frame',sf:8,bandwidth_hz:125000,length:87},packet_length_bytes:87,
  payload_hex:'54494E594753F2060660154301B7B1BCBE060660154302EDAA8CBC060660154303BF3A053E0606603043010000000006066030430200000000060660314301020000000606601143013053834606066011430130538346'};
assert.match(panel(msg),/8 records across 7 channels/);
// Verify the original bytes and their little-endian interpretation.
const raw = Buffer.from('30538346', 'hex');
assert.equal(raw.readFloatLE(0), 16809.59375);
assert.match(panel(msg),/16809\.593750 \(repeated\)/);
for(const change of [{crc_valid:false},{satellite:{}},{payload_hex:msg.payload_hex.slice(2)},
  {payload_hex:msg.payload_hex.replace('154301','FF4301')}]) assert.equal(panel({...msg,...change}),'');
