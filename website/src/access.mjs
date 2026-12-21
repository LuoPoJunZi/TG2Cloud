// Compiled into Pages advanced mode. Never use the incoming proxy chain as identity.
export function address(input) {
  if (!input || /[^a-fA-F0-9:.]/.test(input)) return null;
  let text=input;
  if(text.includes('.')){
    const i=text.lastIndexOf(':')+1;
    const octets=text.slice(i).split('.');
    if(octets.length!==4 || !octets.every(x=>/^(0|[1-9]\d{0,2})$/.test(x) && +x<256))return null;
    const n=octets.reduce((v,x)=>v*256+Number(x),0);
    if(!i)return [32,BigInt(n)];
    text=text.slice(0,i)+(n>>>16).toString(16)+':'+(n&65535).toString(16);
  }
  const halves=text.split('::');
  if(halves.length>2)return null;
  const [a,b=[]]=halves.map(x=>x?x.split(':'):[]);
  const zeros=8-a.length-b.length;
  if(halves.length===2 ? zeros<1 : zeros!==0)return null;
  const parts=[...a,...Array(zeros).fill('0'),...b];
  if(!parts.every(x=>/^[0-9a-f]{1,4}$/i.test(x)))return null;
  const n=BigInt('0x'+parts.map(x=>x.padStart(4,'0')).join(''));
  return (n>>32n)===65535n?[32,n&0xffffffffn]:[128,n];
}

export function makeGuard(policy,snapshot,robots) {
  const agents=policy.official.concat(policy.enableCompatibility?policy.compatibility:[]);
  if(!agents.every(x=>/^[A-Za-z0-9-]+$/.test(x)))throw Error('unsafe UA rule');
  const ua=new RegExp('(?:^|[^a-z0-9_-])(?:'+agents.join('|')+')(?![a-z0-9_-])','i');
  const ranges=[];
  for(const key of ['bots','sail','addresses']){
    for(const cidr of snapshot[key]?.deny??[]){
      const [ip,bits]=cidr.split('/');
      const [family,value]=address(ip);
      const shift=BigInt(family-Number(bits));
      if(!/^\d+$/.test(bits)||Number(bits)<(family===32?20:40)||shift<0n||((value>>shift)<<shift)!==value)
        throw Error('unsafe network');
      ranges.push({family,shift,net:value>>shift,key});
    }
  }
  return {
    async fetch(request,env) {
      const {pathname}=new URL(request.url);
      if(policy.publicRobots && pathname==='/robots.txt' && ['GET','HEAD'].includes(request.method)){
        return new Response(request.method==='HEAD'?null:robots,{headers:{'Content-Type':'text/plain; charset=utf-8','Cache-Control':'no-store'}});
      }
      // Only for the CF edge. A direct origin must never trust this header.
      const client=request.cf ? address(request.headers.get('CF-Connecting-IP')) : null;
      const match=client && ranges.find(r=>r.family===client[0] && (client[1]>>r.shift)===r.net);
      const rule=match?'source-'+match.key:ua.test(request.headers.get('User-Agent')||'')?'ua-self':null;
      if(rule){
        console.log(JSON.stringify({service:'docs',rule,version:policy.version,minute:Math.floor(Date.now()/60000)}));
        return new Response(request.method==='HEAD'?null:'Forbidden\n',{status:403,headers:{'Cache-Control':'private, no-store','Content-Type':'text/plain'}});
      }
      return env.ASSETS.fetch(request);
    }
  };
}
