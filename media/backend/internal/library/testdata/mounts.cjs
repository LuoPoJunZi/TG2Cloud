const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const path=require('node:path');
(async()=>{
 const origin=process.argv[2];
 assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
 const browser=await chromium.launch({channel:'chrome',args:['--disable-background-networking','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1']});
 try{
  for(const width of [1280,390]){
   const page=await browser.newPage({viewport:{width,height:width===390?844:900},isMobile:width===390,hasTouch:width===390,httpCredentials:{origin,username:'admin',password:process.env.TEST_PASSWORD}});
   page.setDefaultTimeout(8000);
   const errors=[];
   page.on('pageerror',e=>errors.push(e.message));
   const inspect=async name=>{
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),name);
    assert.deepEqual(errors,[]);
    if(process.env.MEDIA_TEST_SCREENSHOTS)await page.screenshot({path:path.join(process.env.MEDIA_TEST_SCREENSHOTS,'media-'+width+'-'+name+'.png'),fullPage:true});
   };
   await page.goto(origin+'/admin');
   await page.getByRole('link',{name:'网盘挂载'}).click();
   await page.getByText('重新扫描').waitFor();
   await inspect('mounts');
   await page.getByText('浏览视频').click();
   const card=page.locator('li a[href^="/watch/"]').first();
   await card.waitFor();
   assert.match(await page.getByRole('navigation',{name:'视频分类'}).innerText(),/全部\s*1/);
   await page.getByRole('link',{name:'NAS',exact:true}).waitFor();
   assert.match(page.url(),/mount=NAS/);
   assert.doesNotMatch(await card.innerText(),/\b0p\b/);
   await inspect('mounted');
   await page.waitForFunction(()=>document.querySelector('li figure img')?.naturalWidth>0);
   const preview=page.locator('li .peek').first();
   if(width===390) await preview.tap(); else await preview.click();
   await page.waitForFunction(()=>{const v=document.querySelector('figure video');return v?.muted&&v.videoWidth===384&&v.currentTime>0});
   await inspect('mounted-preview');
   await preview.click();
   await card.click();
   await page.locator('video').first().evaluate(async v=>{await v.play();v.currentTime=1.5});
   await page.waitForFunction(()=>{const v=document.querySelector('video');return v.currentTime>=1.5&&v.videoWidth===320&&!v.seeking});
   await inspect('remote');
   assert.match(await page.locator('body').innerText(),/320 × 180 · vp8/);
   const scrub=page.locator('#position');
   await scrub.waitFor();
   const sheet=page.waitForResponse(r=>r.url().startsWith(origin+'/storyboard/')&&r.status()===200);
   const rect=await scrub.boundingBox();
   await page.mouse.move(rect.x+rect.width*.75,rect.y+rect.height/2);
   await sheet;
   await page.locator('.rail output').waitFor();
   await inspect('mounted-timeline');
   if(width===390)await page.touchscreen.tap(rect.x+rect.width*.25,rect.y+rect.height/2);
   await page.close();
  }
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
