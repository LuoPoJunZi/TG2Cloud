// Offline only. Generate a short non-personal clip instead of bundling media.
const { chromium } = require('playwright');

(async () => {
  const [base] = process.argv.slice(2);
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(base)) throw Error('loopback required');
  const browser = await chromium.launch({channel:'chrome', args:['--disable-background-networking','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1']});
  try {
    const page = await browser.newPage({serviceWorkers:'block'});
    // Navigate from a real local page, as the Media player does.
    await page.goto(base + '/');
    page.on('requestfailed', r => console.error('fixture request failure', r.failure()?.errorText));
    let redirect=false, ranged=false;
    page.on('response', r=>{
      if(r.url()===base+'/play/test' && r.status()===302) redirect=true;
      if(r.url().endsWith('/clip.webm') && r.status()===206) ranged=true;
    });
    const result=await page.evaluate(async url=>{
      const v=document.createElement('video');
      document.body.appendChild(v);
      v.muted=true;
      v.src=url;
      await v.play();
      const seek=new Promise(resolve=>v.onseeked=resolve);
      v.currentTime=1;
      await seek;
      await new Promise(resolve=>v.requestVideoFrameCallback(resolve));
      return [v.videoWidth,v.videoHeight,v.currentTime];
    },base+'/play/test');
    if(!redirect||!ranged||result[0]!==320||result[1]!==180||result[2]<0.95)throw Error('playback failed');
    console.log('Chrome: 302 -> 206, decoded and resumed after seek',result);
  }finally{await browser.close()}
})().catch(e=>{console.error(e.message);process.exitCode=1});
