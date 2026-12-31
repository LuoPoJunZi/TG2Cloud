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
   page.on('dialog',d=>d.accept());
   let idle=false,waiting=false;
   await page.route('**/api/tasks?*',async route=>{
    const response=await route.fetch();
    const json=await response.json();
    for(const item of json.Items)if(item.Stage==='upload'){
     item.BytesPerSecond=idle?0:1572864;
     item.IdleSeconds=idle?18:0;
     if(waiting)item.Bytes=item.Size;
    }
    await route.fulfill({response,json});
   });
   await page.goto(origin+'/admin');
   await page.getByRole('link',{name:'归档任务'}).click();
   await page.locator('progress').first().waitFor();
   assert.equal(await page.locator('progress').count(),2);
   await page.getByText(/续传 128\.00 MiB/).waitFor();
   await page.getByText(/1\.50\sMiB\/s/).waitFor();
   assert.equal(await page.locator('article').count(),6);
   assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
   if(process.env.MEDIA_TEST_SCREENSHOTS)await page.screenshot({path:path.join(process.env.MEDIA_TEST_SCREENSHOTS,'media-'+width+'-tasks.png'),fullPage:true});
   idle=true;
   await page.getByText(/18 秒无新增进度/).waitFor();
   waiting=true;
   await page.getByText(/100%.*已读完，等待网盘响应/).waitFor();
   assert.equal(await page.getByText(/秒无新增进度/).count(),0);
   assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
   await page.getByRole('button',{name:'等待中',exact:true}).click();
   await page.locator('article').first().waitFor();
   assert.equal(await page.locator('article').count(),2);
   await page.getByLabel('本页全选').check();
   await page.waitForResponse(r=>r.url().includes('filter=waiting'));
   await page.getByLabel('批量操作').selectOption('pause');
   await page.getByRole('button',{name:'执行 (2)'}).click();
   await page.getByText('已处理 2 项，跳过 0 项').waitFor();
   await page.getByRole('button',{name:'已暂停',exact:true}).click();
   await page.locator('article').first().waitFor();
   await page.getByLabel('本页全选').check();
   await page.getByLabel('批量操作').selectOption('resume');
   await page.getByRole('button',{name:'执行 (2)'}).click();
   await page.getByText('已处理 2 项，跳过 0 项').waitFor();
   await page.getByRole('button',{name:'异常',exact:true}).click();
   await page.getByRole('button',{name:'重试',exact:true}).first().click();
   await page.getByText('已处理 1 项，跳过 0 项').waitFor();
   await page.getByRole('link',{name:'返回管理'}).click();
   await page.waitForURL('**/admin');
   assert.deepEqual(errors,[]);
   console.log(width,'task status, polling, batch pause/resume, retry OK');
   await page.close();
  }
 }finally{await browser.close()}
})().catch(e=>{console.error(e.message);process.exitCode=1});
