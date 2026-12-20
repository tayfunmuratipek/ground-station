const fs=require('node:fs'), assert=require('node:assert/strict');
const src=fs.readFileSync('web/assets/message.js','utf8');
const hidden=JSON.parse(fs.readFileSync('web/assets/dark-lrpt.json','utf8'));
const context={fetch:async()=>({ok:true,json:async()=>hidden})};
const visible=require('node:vm').runInNewContext(src.split('(async () => {')[0]+';visibleReadings',context);
const dark={id:'a',protocol:'LRPT',media:[{path:hidden[0]}],telemetry:{type:'satellite_media'}};
const good={path:'media/'+'f'.repeat(64)+'.png'};
(async()=>{
  assert.equal((await visible([dark])).length,0);
  const items=await visible([dark,{...dark,id:'b',media:[...dark.media,good]},{...dark,protocol:'SSTV'}]);
  assert.equal(items.length,2);
  assert.equal(items[0].id,'b');
  assert.equal(items[0].media.length,1);
  assert.equal(items[0].media[0],good);
  assert.equal(items[1].protocol,'SSTV');
})().catch(e=>{console.error(e);process.exitCode=1});
