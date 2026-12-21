import {readFile,writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {makeGuard} from '../src/access.mjs';

export function mergeRobots(input, names){
  const selected=new Set(names.map(s=>s.toLowerCase()));
  const result=[];
  let selectedGroup=false,other=false,directives=false;
  for(const line of input.split(/\r?\n/)){
    const match=line.match(/^\s*user-agent\s*:\s*([^#\s]+)/i);
    if(match){
      if(directives)selectedGroup=other=directives=false;
      if(selected.has(match[1].toLowerCase())){
        selectedGroup=true;
        if(line.includes('#'))result.push(line.slice(line.indexOf('#')));
        continue;
      }
      other=true;
    }else if(/^\s*[^#\s]+?\s*:/.test(line)){
      directives=true;
      if(selectedGroup&&!other&&!/^\s*(?:sitemap|host)\s*:/i.test(line)){
        if(line.includes('#'))result.push(line.slice(line.indexOf('#')));
        continue;
      }
    }
    result.push(line);
  }
  return result.join('\n').trimEnd()+'\n\n'+names.map(name=>'User-agent: '+name+'\nDisallow: /').join('\n\n')+'\n';
}

export async function buildGuard(root,dist,original){
  const source=join(root,'..','security');
  const policy=JSON.parse(await readFile(join(source,'policy.json'),'utf8'));
  let snapshot={};
  try{snapshot=JSON.parse(await readFile(join(source,'snapshot.json'),'utf8'));}
  catch(e){if(e.code!=='ENOENT')throw e;}
  const compiled={};
  for(const key of ['bots','sail','addresses']){
    const item=snapshot[key];
    if(!item || Date.now()/1000 >= (item.expires??item.checked+86400))
      console.warn('Policy source missing/stale, review now:',key);
    if(item)compiled[key]={deny:item.deny};
  }
  const robots=mergeRobots(original,policy.official.filter(x=>x!=='Claude-Agent'));
  makeGuard(policy,compiled,robots);
  const worker=await readFile(join(root,'src/access.mjs'),'utf8');
  const {official,compatibility,enableCompatibility,publicRobots,version}=policy;
  const args=[{official,compatibility,enableCompatibility,publicRobots,version},compiled,robots];
  await writeFile(join(dist,'robots.txt'),robots);
  await writeFile(join(dist,'_routes.json'),JSON.stringify({version:1,include:['/*'],exclude:[]}));
  await writeFile(join(dist,'_worker.js'),worker+'\nexport default makeGuard(...'+JSON.stringify(args)+');\n');
}
