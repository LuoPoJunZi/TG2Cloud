const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const path=require('node:path');
(async()=>{
 const origin=process.argv[2];
 assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
 const browser=await chromium.launch({channel:'chrome',args:['--disable-background-networking','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1']});
 try{
  for(const [width,height] of [[320,640],[768,1024],[844,390],[1280,850]]){
   const page=await browser.newPage({viewport:{width,height},isMobile:width<1000,hasTouch:width<1000,httpCredentials:{origin,username:'admin',password:process.env.TEST_PASSWORD},reducedMotion:'reduce'});
   page.setDefaultTimeout(8000);
   const errors=[];
   page.on('pageerror',e=>errors.push(e.message));
   const inspect=async name=>{
    const excess=await page.evaluate(()=>document.documentElement.scrollWidth-innerWidth);
    assert.ok(excess<=0,width+' '+name+' overflow '+excess);
    assert.deepEqual(errors,[]);
    if(process.env.MEDIA_TEST_SCREENSHOTS)await page.screenshot({path:path.join(process.env.MEDIA_TEST_SCREENSHOTS,'media-'+width+'-'+name+'.png')});
   };
   const nav=page.getByRole('navigation',{name:'主导航'});
   await page.goto(origin+'/?sort=old');
   if(width===1280){
    await page.keyboard.press('Tab');
    assert.ok(await page.locator('.skip').evaluate(el=>el===document.activeElement));
    await page.keyboard.press('Enter');
    await page.waitForFunction(()=>document.activeElement.id==='content');
   }
   await inspect('shelf');
   if(width===320){
    const bar=await nav.boundingBox();
    assert.ok(Math.abs(bar.y+bar.height-height)<1);
    await page.evaluate(()=>window.scrollTo(0,document.body.scrollHeight));
    const last=await page.getByText('下一页',{exact:false}).boundingBox();
    assert.ok(last.y+last.height<=bar.y,'navigation covers last control');
   }
   if(width===1280){
    await page.keyboard.press('/');
    assert.ok(await page.getByRole('searchbox').evaluate(el=>el===document.activeElement));
    await page.keyboard.type('l');
    assert.equal(await page.getByRole('searchbox').inputValue(),'l');
   }
   const item=page.locator('li a[href^="/watch/"]').nth(16);
   const href=await item.getAttribute('href');
   await item.click();
   await page.getByText('下一部',{exact:true}).click();
   await page.getByText('上一部',{exact:true}).click();
   assert.equal(page.url(),origin+href);
   await page.waitForFunction(()=>document.querySelector('main > video')?.videoWidth===320);
   await page.locator('main > video').evaluate(async video=>{
    video.muted=true;
    await video.play();
   });
   await page.waitForFunction(()=>document.querySelector('main > video').currentTime>.3);
   const rect=await page.locator('main > video').boundingBox();
   assert.ok(rect.y+rect.height<=height,'player controls cropped at '+width);
   await inspect('watch-long');
   await page.getByText('返回媒体库',{exact:false}).click();
   await page.locator('li:target').waitFor();
   assert.equal(new URL(page.url()).searchParams.get('sort'),'old');
   const target=await page.locator('li:target').boundingBox();
   assert.ok(target.y<height-64&&target.y+target.height>0);
   await nav.getByRole('link',{name:'管理',exact:true}).click();
   await inspect('admin-long');
   await page.locator('.rows li a').first().click();
   await page.getByText('返回管理',{exact:false}).click();
   assert.equal(new URL(page.url()).pathname,'/admin');
   await page.locator('li:target').waitFor();
   await page.close();
  }
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
