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
   page.setDefaultTimeout(7000);
   await page.goto(origin+'/admin');
   await page.getByRole('link',{name:'Telegram 监听'}).click();
   await page.getByText('Bot 已连接').waitFor();
   const review=page.locator('.review');
   await review.locator('summary').click();
   assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
   if(process.env.MEDIA_TEST_SCREENSHOTS)await page.screenshot({path:path.join(process.env.MEDIA_TEST_SCREENSHOTS,'media-'+width+'-review.png')});
   await review.getByRole('button',{name:'确认入库'}).click();
   assert.equal(await review.locator('input:invalid').count(),1);
   await review.getByLabel('确认本项').check();
   assert.equal(await review.locator('input:invalid').count(),0);
   await review.locator('summary').click();
   await page.getByLabel('已加入的来源').fill('@sample');
   const source=page.locator('.tg article').last();
   await source.locator('summary').click();
   await source.getByRole('button',{name:'开启自动入库'}).click();
   assert.equal(new URL(page.url()).pathname,'/telegram');
   assert.ok(await source.locator('input:invalid').count()>0);
   await source.getByLabel('最小文件大小',{exact:false}).fill('10');
   await source.getByLabel('最大文件大小',{exact:false}).fill('512');
   assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
   if(process.env.MEDIA_TEST_SCREENSHOTS)await page.screenshot({path:path.join(process.env.MEDIA_TEST_SCREENSHOTS,'media-'+width+'-telegram.png'),fullPage:true});
   if(width===390){
    await source.getByRole('button',{name:'保存门槛'}).click();
    await page.getByText('等待 Bot 确认',{exact:false}).waitFor();
   }
   await page.getByRole('link',{name:'返回管理'}).click();
   await page.waitForURL('**/admin');
   await page.close();
  }
 }finally{await browser.close()}
})().catch(e=>{console.error(e.message);process.exitCode=1});
