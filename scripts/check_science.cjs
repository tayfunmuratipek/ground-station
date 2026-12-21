const {chromium}=require('playwright');
const path=require('node:path');
const assert=require('node:assert/strict');
(async()=>{
 const browser=await chromium.launch({executablePath:process.env.BROWSER});
 try {
  for(const width of [375,1366]){
   const page=await browser.newPage({viewport:{width,height:850}});
   const errors=[];
   page.on('pageerror',err=>errors.push(err.message));
   if(!process.env.SITE)await page.route('https://station.test/**',route=>{
     const root=path.resolve('web'),file=path.resolve(root,'.'+new URL(route.request().url()).pathname);
     return file.startsWith(root+path.sep)?route.fulfill({path:file}).catch(()=>route.abort()):route.abort();
   });
   const base=process.env.SITE||'https://station.test/';
   await page.goto(base+'index.html');
   await page.waitForSelector('#science-list img',{timeout:10000});
   await page.waitForSelector('#message-list .message-card',{timeout:5000});
   assert(await page.locator('#message-list .message-card').count()<=3);
   await page.click('[data-topic=text]');
   await page.waitForSelector('#science-list article');
   assert((await page.innerText('#science-list')).includes('ISTIKBAL'));
   await page.click('[data-topic=technical]');
   assert((await page.innerText('#science-list')).length>10);
   assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
   console.log(width,await page.evaluate(()=>({topics:document.querySelectorAll('#topics button').length,ms:Math.round(performance.now())})));
   await page.goto(base+'archive.html');
   await page.waitForSelector('#archive-list .message-card');
   assert.equal(await page.locator('#archive-list .message-card').count(),10);
   await page.click('#archive-more');
   assert.equal(await page.locator('#archive-list .message-card').count(),20);
   assert.deepEqual(errors,[]);
   await page.close();
  }
 }finally{await browser.close()}
})().catch(err=>{console.error(err);process.exitCode=1});
