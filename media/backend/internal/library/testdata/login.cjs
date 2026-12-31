// Only the ephemeral httptest server uses a self-signed test certificate.
const {chromium}=require('playwright');
const path=require('node:path');
const assert=require('node:assert/strict');
(async()=>{
 const origin=process.argv[2];
 assert.match(origin,/^https:\/\/127\.0\.0\.1:\d+$/);
 const browser=await chromium.launch({channel:'chrome',args:['--disable-background-networking','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1']});
 try {
  for(const width of [1280,390]){
   const options={viewport:{width,height:width===390?844:800},isMobile:width===390,hasTouch:width===390,ignoreHTTPSErrors:true};
   const owner=await browser.newPage(options);
   const user=await browser.newPage(options);
   const name='guest'+width;
   const password='only-local-test-member';
   async function shot(page,id){
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    if(process.env.MEDIA_TEST_SCREENSHOTS)await page.screenshot({path:path.join(process.env.MEDIA_TEST_SCREENSHOTS,'media-'+width+'-'+id+'.png')});
   }
   async function login(page,account,pass){
    page.setDefaultTimeout(10000);
    await page.goto(origin);
    await page.waitForURL('**/login');
    if(account==='admin')await shot(page,'login');
    await page.getByLabel('账号').fill(account);
    await page.getByLabel('密码').fill(pass);
    await page.getByRole('button',{name:'登录'}).click();
    await page.locator('.hero').waitFor();
   }
   await login(owner,'admin',process.env.TEST_PASSWORD);
   await owner.getByRole('link',{name:'管理',exact:true}).click();
   await owner.getByText('网盘管理').click();
   await owner.getByText('扫码绑定 115').waitFor();
   assert.equal(await owner.getByLabel('115 AppID').isVisible(),false);
   await owner.getByText('高级 · 115 开放平台').click();
   await owner.getByText('生成二维码').waitFor();
   await owner.getByText('高级 · 115 开放平台').click();
   await owner.getByText('添加 WebDAV').click();
   assert.ok((await owner.getByLabel('只读').boundingBox()).width<=22);
   await shot(owner,'drives');
   await owner.getByText('扫码绑定 115').click();
   await owner.locator('#scan').waitFor();
   await shot(owner,'scan');
   await owner.getByText('测试视频',{exact:true}).waitFor();
   await shot(owner,'folders');
   await owner.locator('#picker').getByText('进入',{exact:true}).click();
   await owner.getByText('新建文件夹',{exact:true}).click();
   await owner.getByLabel('文件夹名称').fill('新建目录');
   await owner.getByRole('button',{name:'在网盘创建'}).click();
   await owner.getByText('已找到同名目录',{exact:false}).waitFor();
   await owner.locator('#picker').getByText('新建目录',{exact:true}).waitFor();
   await shot(owner,'mkdir');
   await owner.getByRole('button',{name:'回到根目录'}).click();
   await owner.getByText('下一页',{exact:true}).click();
   await owner.locator('#picker').getByText('第二页目录',{exact:true}).waitFor();
   await owner.locator('#picker').getByText('进入',{exact:true}).click();
   await owner.getByText('返回上级').click();
   await owner.locator('#picker').getByText('第二页目录',{exact:true}).waitFor();
   await owner.locator('#picker').getByText('进入',{exact:true}).click();
   await owner.getByText('选择当前目录').click();
   const choose=owner.locator('form').filter({has:owner.locator('button[value=select]')});
   await choose.getByLabel('目标名称').fill('TV'+width);
   await choose.getByRole('button',{name:'保存',exact:true}).click();
   await owner.getByText('上传目录已绑定',{exact:false}).waitFor();
   await owner.getByLabel('上传目标').selectOption('TV'+width);
   await owner.getByLabel('模式',{exact:false}).selectOption('instant');
   await owner.getByRole('button',{name:'保存设置',exact:true}).click();
   await owner.getByText('设置已保存',{exact:false}).waitFor();
   assert.equal(await owner.getByLabel('上传目标').inputValue(),'TV'+width);
   await owner.getByLabel('上传目标').scrollIntoViewIfNeeded();
   await shot(owner,'archive');
   await shot(owner,'bound');
   await owner.getByText('返回管理',{exact:false}).click();
   await owner.getByText('账号管理').click();
   await owner.getByLabel('新账号').fill(name);
   await owner.getByLabel('初始密码').fill(password);
   await owner.getByText('添加账号').click();
   const row=owner.locator('.people').filter({hasText:name});
   await row.waitFor();
   await shot(owner,'members');
   await login(user,name,password);
   await user.locator('li .mark').first().click();
   await user.locator('li .mark[aria-pressed=true]').waitFor();
   assert.equal((await (await user.request.get(origin+'/api/videos?view=favorites')).json()).items.length,1);
   assert.equal((await (await owner.request.get(origin+'/api/videos?view=favorites')).json()).items.length,0);
   assert.equal((await user.request.get(origin+'/categories')).status(),403);
   assert.equal((await user.request.get(origin+'/drives')).status(),403);
   assert.equal(await user.getByText('管理',{exact:true}).count(),0);
   const preview=await user.locator('.hero .peek').getAttribute('data-clip');
   const sheet=preview.replace('/preview/','/storyboard/');
   for(const path of [preview,sheet])assert.equal((await user.request.get(origin+path)).status(),200);
   await user.getByText('立即播放').click();
   await user.locator('video').waitFor();
   assert.equal(await user.getByText('编辑资料').count(),0);
   await row.getByLabel('权限').selectOption('disabled');
   await Promise.all([owner.waitForEvent('response',r=>r.request().method()==='POST'&&r.status()===303),row.getByText('保存').click()]);
   await user.reload();
   await user.waitForURL(url=>url.pathname==='/login'&&url.searchParams.get('next')===preview.replace('/preview/','/watch/'));
   for(const path of [preview,sheet])assert.notEqual((await user.request.get(origin+path,{maxRedirects:0})).status(),200);
   await owner.getByText('退出',{exact:true}).click();
   await owner.waitForURL('**/login');
   console.log(width,'HTTPS login, add, viewer playback, disable, session invalidation, logout OK');
   await owner.close();await user.close();
  }
 }finally{await browser.close()}
})().catch(e=>{console.error(e.message);process.exitCode=1});
