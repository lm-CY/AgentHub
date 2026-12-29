/** Trusted loopback RPC transport. Never pass config objects or bearer tokens to a model. */
import http from 'node:http';
import {readFileSync,statSync} from 'node:fs';
import {randomBytes,timingSafeEqual} from 'node:crypto';

function failure(code,message=code){return Object.assign(new Error(message),{code});}
const MAX=128*1024;
function request(port,path,token,payload,signal){
  return new Promise((resolve,reject)=>{
    const body=Buffer.from(JSON.stringify(payload));
    if(body.length>MAX){reject(failure('OVERSIZE'));return;}
    const req=http.request({hostname:'127.0.0.1',port,path,method:'POST',signal,headers:{
      'Authorization':'Bearer '+token,'Content-Type':'application/json','Content-Length':body.length
    },timeout:30000},res=>{
      let chunks=[],n=0;
      res.on('data',c=>{n+=c.length;if(n>MAX){req.destroy(failure('OVERSIZE'));return;}chunks.push(c);});
      res.on('error',()=>reject(failure('GATEWAY_UNAVAILABLE')));
      res.on('end',()=>{try{
        const obj=JSON.parse(Buffer.concat(chunks).toString('utf8'));
        if(res.statusCode!==200||obj.ok!==true)throw failure(typeof obj.error==='string'?obj.error:'RPC_FAILED',
          typeof obj.message==='string'?obj.message:'Gateway rejected request');
        resolve(obj.result);
      }catch(e){reject(e.code?e:failure('BAD_RESPONSE'));}});
    });
    req.on('timeout',()=>req.destroy(failure('GATEWAY_TIMEOUT')));
    req.on('error',e=>reject(failure(e.code||'GATEWAY_UNAVAILABLE','Gateway unavailable')));
    req.end(body);
  });
}
export function makeClient(configFile){
  if(typeof configFile!=='string'||!configFile)throw failure('MISSING_CONFIG');
  if(process.platform!=='win32'&&(statSync(configFile).mode&0o077)!==0)throw failure('CONFIG_PERMISSIONS','Set private gateway configuration file mode to 0600');
  const cfg=JSON.parse(readFileSync(configFile,'utf8'));
  const port=cfg.listen_port,t=cfg.gateway_token;
  if(!Number.isInteger(port)||port<1024||port>65535||typeof t!=='string'||t.length<16)throw failure('BAD_CONFIG');
  return Object.freeze({rpc:(op,native,args={},signal)=>request(port,'/rpc',t,{op,native,args},signal)});
}
function respond(res,status,obj){
  const data=Buffer.from(JSON.stringify(obj));
  res.writeHead(status,{'Content-Type':'application/json','Content-Length':data.length,'Cache-Control':'no-store'});res.end(data);
}
function authorized(a,t){
  const l=Buffer.from(a||''),r=Buffer.from('Bearer '+t);
  return l.length===r.length&&timingSafeEqual(l,r);
}
// Native list results can include complete prompts, model history and credentials.
// Send only the three approved metadata fields, even for a future adapter.
function discoveryPage(page){
  if(!Array.isArray(page?.sessions)||typeof page.truncated!=='boolean')throw failure('BAD_DISCOVERY');
  const sessions=[],seen=new Set();
  const label=(s,max)=>{
    if(typeof s!=='string')throw failure('BAD_DISCOVERY');
    const clean=s.toWellFormed().replace(/[\p{Cc}\p{Cf}]/gu,' ').trim();
    if(Buffer.byteLength(clean)<=max)return clean;
    let result='',bytes=0;
    for(const ch of clean){
      bytes+=Buffer.byteLength(ch);
      if(bytes>max-3)break;
      result+=ch;
    }
    return result+'…';
  };
  let truncated=page.truncated,bytes=128; // fixed JSON wrapper and a small margin
  for(const {native,display,workspace} of page.sessions){
    if(typeof native!=='string'||!native||native.trim()!==native||Buffer.byteLength(native)>256
      ||/[\p{Cc}\p{Cf}\p{Cs}]/u.test(native)||seen.has(native))throw failure('BAD_DISCOVERY');
    seen.add(native);
    const item={native,display:label(display,512),workspace:label(workspace,1500)};
    bytes+=1+Buffer.byteLength(JSON.stringify(item));
    if(sessions.length===100||bytes>120*1024){truncated=true;break;}
    sessions.push(item);
  }
  return {sessions,truncated};
}

export async function serveDriver(client,deliver,{health=async()=>true,reattachMs=5000,retryInitial=false,discover}={}){
  const t=randomBytes(32).toString('base64url');
  const s=http.createServer({requestTimeout:15000,headersTimeout:5000},async(req,res)=>{
    try {
      if(req.headers.origin||!authorized(req.headers.authorization,t))return respond(res,401,{ok:false,error:'UNAUTHORIZED'});
      if(req.method==='GET'&&req.url==='/health'){
        const live=await health();
        return respond(res,live?200:503,live?{ok:true,result:{ready:true}}:{ok:false,error:'DRIVER_UNAVAILABLE'});
      }
      if(req.method!=='POST'||!['/deliver','/discover'].includes(req.url))return respond(res,404,{ok:false,error:'NOT_FOUND'});
      const size=Number(req.headers['content-length']);
      if(req.headers['transfer-encoding']||!Number.isInteger(size)||size<=0||size>MAX)return respond(res,413,{ok:false,error:'BAD_LENGTH'});
      const parts=[];let length=0;
      for await(const c of req){length+=c.length;if(length>MAX)throw failure('OVERSIZE');parts.push(c);}
      const obj=JSON.parse(Buffer.concat(parts).toString('utf8'));
      if(req.url==='/discover'){
        // A legacy {} request or confirmation always bypasses the optional
        // preview cache. Only an explicit boolean false permits a cached view.
        if(!obj||typeof obj!=='object'||Array.isArray(obj)||
           Object.keys(obj).some(k=>k!=='fresh'||typeof obj[k]!=='boolean'))
          return respond(res,400,{ok:false,error:'INVALID'});
        if(typeof discover!=='function')return respond(res,501,{ok:false,error:'DISCOVERY_UNSUPPORTED'});
        try{
          const result=discoveryPage(await discover({fresh:obj.fresh!==false}));
          return respond(res,200,{ok:true,result});
        }catch(e){
          if(e?.code==='DISCOVERY_TIMEOUT')return respond(res,504,{ok:false,error:'DISCOVERY_TIMEOUT'});
          return respond(res,503,{ok:false,error:'DISCOVERY_UNAVAILABLE'});
        }
      }
      if(typeof obj.native!=='string'||typeof obj.envelope?.body!=='string'||typeof obj.envelope?.id!=='string')return respond(res,400,{ok:false,error:'INVALID'});
      let result;
      try{result=await deliver(obj.native,obj.envelope);}
      catch{result={outcome:'uncertain',method:'driver',persisted:null,wake:'unknown',reason:'native_exception'};}
      respond(res,200,{ok:true,result});
    }catch{if(!res.headersSent)respond(res,400,{ok:false,error:'INVALID'});}
  });
  await new Promise((ok,no)=>{s.once('error',no);s.listen(0,'127.0.0.1',ok);});
  // The gateway may start after DSH or restart while its plugin is alive.
  // Keep one callback port and never overlap attach attempts or replay a delivery.
  const abort=new AbortController();
  const port=s.address().port;
  const register=()=>client.rpc('attach_driver',null,{port,token:t},abort.signal);
  let timer,closing;
  function schedule(){
    if(abort.signal.aborted)return;
    timer=setTimeout(async()=>{
      if(abort.signal.aborted)return;
      try{await register();}catch{/* retry after a bounded pause */}
      schedule();
    },Math.max(250,reattachMs));
    timer.unref();
  }
  try{await register();}
  catch(e){if(!retryInitial){s.close();throw e;}}
  schedule();
  return {close(){
    if(!closing){
      abort.abort();
      clearTimeout(timer);
      closing=new Promise(resolve=>{s.close(()=>resolve());s.closeIdleConnections?.();});
    }
    return closing;
  }};
}

