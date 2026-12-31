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
   await page.getByText('运行概览').waitFor();
   await inspect('dashboard');
   await page.getByRole('link',{name:'媒体处理',exact:true}).click();
   await page.getByRole('button',{name:'重新处理'}).waitFor();
   await inspect('processing');
   await page.getByRole('button',{name:'暂停处理'}).click();
   await page.getByRole('button',{name:'恢复处理'}).waitFor();
   await page.locator('input[name=daily]').fill('64');
   await page.getByText('保存设置').click();
   await page.getByText('设置已保存',{exact:true}).waitFor();
   assert.equal(await page.locator('input[name=daily]').inputValue(),'64');
   await page.getByRole('button',{name:'恢复处理'}).click();
   await page.getByText('已恢复调度',{exact:true}).waitFor();
   if(width===390){
    await page.getByRole('button',{name:'重试失败项'}).tap();
    await page.getByText('已安排重试',{exact:true}).waitFor();
    assert.equal(await page.getByText('探测失败',{exact:true}).count(),0);
   }
   await page.getByText('返回管理',{exact:false}).click();
   await page.getByRole('link',{name:'网盘管理',exact:true}).click();
   await page.getByText('连接检查',{exact:false}).waitFor();
   await inspect('drives-status');
   await page.close();
  }
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
