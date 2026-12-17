const fs = require('node:fs'), vm = require('node:vm'), assert = require('node:assert/strict');
const elements = {};
let passes;
const context = vm.createContext({URLSearchParams, document:{
  getElementById(id) { return id === 'connection-label' ? null : elements[id] ??= {}; }
}, fetch:async()=>({ok:true,json:async()=>({passes})})});
vm.runInContext(fs.readFileSync('web/assets/app.js','utf8'),context);
(async()=>{
  for (const n of [0,1,3,4,14]) {
    passes = Array.from({length:n},(_,i)=>({identity:String(i%2),items:[
      {id:String(i),received_at:'2026-12-17T00:00:00Z'},{id:String(i)+'b',received_at:'2026-12-17T00:00:00Z'}
    ]}));
    const feed = {total_messages:n*2,latest_passes:passes.slice(0,10)};
    for(const input of [feed,{...feed,total_passes:n,total_satellites:Math.min(n,2)}]){
      context.renderLatest(await context.archiveTotals(input));
      assert.equal(elements['message-count'].textContent,n);
      assert.equal(elements['satellite-count'].textContent,Math.min(n,2));
      assert.equal((elements['message-list'].innerHTML.match(/pass-card/g)||[]).length,Math.min(n,3));
    }
  }
  await assert.rejects(context.archiveTotals({total_messages:99}));
})().catch(err=>{console.error(err);process.exitCode=1;});
