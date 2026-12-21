import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {makeGuard} from '../src/access.mjs';
import {mergeRobots} from '../scripts/access.mjs';
const policy=JSON.parse(readFileSync(new URL('../../security/policy.json',import.meta.url)));
const rules={bots:{deny:['8.8.8.16/28','2606:4700::10/124']}};
const agents=policy.official.slice(0,3);
const robots=mergeRobots('# keep\nUser-agent: *\nAllow: /\nSitemap: https://example.test/sitemap.xml\n',agents);
async function hit({ua='',ip='192.0.2.10',path='/',method='GET',headers={},options={},edge=true}={}){
  const req=new Request('https://example.test'+path,{method,headers:{
    'User-Agent':ua,'CF-Connecting-IP':ip,...headers}});
  if(edge)Object.defineProperty(req,'cf',{value:{colo:'TEST'}});
  let fetched=false;
  const guard=makeGuard({...policy,...options},rules,robots);
  const res=await guard.fetch(req,{ASSETS:{fetch(){fetched=true;return new Response('cached')}}});
  if(res.status===403){
    assert.equal(fetched,false);
    assert.match(res.headers.get('cache-control'),/no-store/);
  }
  return {status:res.status,body:await res.text(),fetched};
}
test('official agents before cache',async()=>{
  for(const ua of ['cLaUdEbOt/2.0','Claude-User','Chrome (Claude-Agent/1.0)','Claude-SearchBot/1']){
    for(const path of ['/','/search-index.json','/404.html','/download/','/sitemap.xml','/files','/events','/api']){
      assert.equal((await hit({ua,path})).status,403);
    }
  }
  assert.equal((await hit({ua:'ClaudeBot',headers:{Upgrade:'websocket'}})).status,403);
});
test('normal clients, spoofed chains, compatibility switch',async()=>{
  for(const ua of ['','Googlebot','Bingbot','Mozilla/5.0','python-requests/2','Claude','NotClaudeBot','Claude-Agent-other','claudebot_test']){
    assert.equal((await hit({ua,path:'/claude?user=ClaudeBot',headers:{'X-Forwarded-For':'8.8.8.16',Forwarded:'for=8.8.8.16',Referer:'https://claude.ai'}})).status,200);
  }
  for(const enableCompatibility of [true,false]){
    for(const ua of policy.compatibility)assert.equal((await hit({ua,options:{enableCompatibility}})).status,enableCompatibility?403:200);
  }
});
test('untrusted forwarded headers are not edge metadata',async()=>{
  const spoof={'CF-Connecting-IP':'8.8.8.16','X-Forwarded-For':'8.8.8.16','Forwarded':'for=8.8.8.16'};
  assert.equal((await hit({edge:false,headers:spoof})).status,200);
  assert.equal((await hit({edge:false,headers:spoof,ua:'Claude-Agent'})).status,403);
  assert.equal((await hit({edge:true,ip:'8.8.8.16',headers:{'X-Forwarded-For':'192.0.2.1, 192.0.2.2'}})).status,403);
});
test('both families, boundaries and mapped addresses',async()=>{
  for(const ip of ['8.8.8.16','8.8.8.31','::ffff:8.8.8.16','::ffff:808:081f','2606:4700::10','2606:4700::1f']){
    assert.equal((await hit({ip,ua:'Mozilla',headers:{'X-Forwarded-For':'192.0.2.1'}})).status,403);
  }
  for(const ip of ['8.8.8.15','8.8.8.32','2606:4700::f','2606:4700::20'])assert.equal((await hit({ip})).status,200);
});
test('robots response is fixed, not rewritten to origin',async()=>{
  const ua='ClaudeBot';
  for(const method of ['GET','HEAD']){
    const r=await hit({path:'/robots.txt?private=1',ua,method});
    assert.equal(r.body,method==='HEAD'?'':robots);
    assert.ok(!r.fetched);
  }
  for(const path of ['/robots.txt/','/ROBOTS.txt','/robots%2etxt','//robots.txt','/robots.txt/x']){
    assert.equal((await hit({path,ua})).status,403);
  }
  assert.equal((await hit({path:'/robots.txt',method:'POST',ua})).status,403);
  assert.equal((await hit({path:'/robots.txt',options:{publicRobots:false},ua})).status,403);
});
test('duplicate and mixed groups preserve other directives',()=>{
  const original='User-agent: ClaudeBot\nUser-agent: Other\nAllow: /mixed\nUser-agent: claudebot\nAllow: /specific # note\n'+robots;
  const merged=mergeRobots(original,agents);
  assert.equal(mergeRobots(merged,agents),merged);
  assert.match(merged,/Other\nAllow: \/mixed/);
  assert.match(merged,/# note/);
  assert.ok(!merged.includes('specific'));
  assert.match(merged,/Sitemap:/);
});
