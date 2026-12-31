const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const path=require('node:path');
(async()=>{
 const url=process.argv[2],origin=new URL(url).origin;
 assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
 const browser=await chromium.launch({channel:'chrome',args:['--disable-background-networking','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1']});
 try{
  for(const width of [1280,390]){
   const page=await browser.newPage({viewport:{width,height:width===390?844:900},isMobile:width===390,hasTouch:width===390,httpCredentials:{origin,username:'admin',password:process.env.TEST_PASSWORD}});
   page.setDefaultTimeout(10000);
   const errors=[],requests=[];
   page.on('response',r=>{if(r.request().resourceType()==='media')console.log(width,r.status(),new URL(r.url()).pathname.split('/')[1])});
   page.on('requestfailed',r=>console.log(width,r.failure()?.errorText));
   page.on('pageerror',e=>errors.push(e.message));
   page.on('request',r=>{if(r.url().includes('/play/'))requests.push(r.url())});
   const shot=async name=>{
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    assert.deepEqual(errors,[]);
    if(process.env.MEDIA_TEST_SCREENSHOTS)await page.screenshot({path:path.join(process.env.MEDIA_TEST_SCREENSHOTS,'media-'+width+'-'+name+'.png'),fullPage:true});
   };
   const expire=count=>page.request.post(origin+'/simulate-expiry?count='+count);
   await expire(1);
   await page.goto(url);
   const player=page.locator('main > video');
   assert.equal(await player.getAttribute('preload'),'none');
   assert.equal(requests.length,0);
   const start=()=>player.evaluate(v=>{v.muted=true;v.play().catch(()=>{})});
   await start();
   await page.getByText('播放中断，即将重试…').waitFor();
   await page.waitForFunction(()=>{const v=document.querySelector('video');return v.videoWidth===320&&v.currentTime>0&&v.readyState>=3});
   assert.ok(requests.length>=2&&requests.every(r=>!r.includes('relay')));
   await player.evaluate(v=>{v.pause();v.currentTime=1.1});
   await page.waitForFunction(()=>!document.querySelector('video').seeking);
   const button=page.locator('#route button');
   if(width===390)await button.tap();else await button.click();
   await page.waitForFunction(()=>{const v=document.querySelector('video');return !v.paused&&v.currentTime>=1.1&&v.readyState>=3&&v.currentSrc.includes('relay=1')&&document.querySelector('#recovery').hidden});
   await shot('relay');
   await player.evaluate(v=>v.pause());
   await expire(10);
   await button.click();
   await page.locator('#retryPlay').waitFor();
   const count=requests.length;
   await page.waitForTimeout(1900);
   assert.equal(requests.length,count);
   await shot('recover');
   await expire(0);
   await page.locator('#retryPlay').click();
   await page.waitForFunction(()=>{const v=document.querySelector('video');return !v.paused&&v.currentTime>=1&&v.videoWidth===320});
   await page.close();
  }
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
