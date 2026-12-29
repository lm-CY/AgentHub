/** Dedicated, authenticated, loopback-only app-server for one pinned local profile. */
import {spawn} from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import net from 'node:net';
import {randomBytes} from 'node:crypto';
import {supportedCli} from './receiver-core.mjs';
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
function remoteCall(endpoint,token,method,params,deadline) {
  return new Promise(resolve=>{
    let ws,done=false;
    const finish=value=>{if(done)return;done=true;clearTimeout(timer);try{ws?.close();}catch{}resolve(value);};
    const timer=setTimeout(()=>finish(false),deadline);
    try{ws=new WebSocket(endpoint,{headers:{Authorization:'Bearer '+token}});}catch{return finish(false);}
    const write=obj=>{if(!done)try{ws.send(JSON.stringify(obj));}catch{finish(false);}};
    ws.addEventListener('open',()=>write({jsonrpc:'2.0',id:1,method:'initialize',params:{clientInfo:{name:'agenthub-codex',version:'0.2.0'}}}));
    ws.addEventListener('message',ev=>{
      let m;try{m=JSON.parse(ev.data);}catch{return;}
      if(m.id===1){
        if(m.error||!m.result)return finish(false);
        if(!method)return finish(true);
        write({jsonrpc:'2.0',method:'initialized'});
        write({jsonrpc:'2.0',id:2,method,params});
      }else if(m.id===2)finish(m.error?false:m.result);
    });
    ws.addEventListener('error',()=>finish(false));
    ws.addEventListener('close',()=>finish(false));
  });
}
export async function exactRemoteRead(endpoint,token,native=null,deadline=3500) {
  if(native===null)return remoteCall(endpoint,token,null,null,deadline);
  const result=await remoteCall(endpoint,token,'thread/read',{threadId:native,includeTurns:false},deadline);
  return typeof native==='string'&&result?.thread?.id===native;
}

const sources=['cli','vscode','appServer'];
export async function discoverCodex(endpoint,token,deadline=4000){
  // One read-only metadata page in this receiver's authenticated profile.
  // Do not scan rollout files, request turns or fall back to an account-wide list.
  const result=await remoteCall(endpoint,token,'thread/list',{
    archived:false,currentAccountOnly:true,useStateDbOnly:true,
    sourceKinds:sources,modelProviders:[],sortKey:'updated_at',limit:100
  },deadline);
  if(!Array.isArray(result?.data))throw Error('Thread listing unavailable');
  const sessions=[];
  for(const thread of result.data){
    if(!thread||!sources.includes(thread.source)||thread.ephemeral!==false||thread.archived
      ||thread.parentThreadId!=null||thread.attachedToThreadId!=null)continue;
    const native=thread.id;
    if(typeof native!=='string'||!/^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i.test(native))continue;
    if(sessions.length===100)return {sessions,truncated:true};
    // Never derive a label from preview, title search hits or turn contents.
    const name=typeof thread.name==='string'?thread.name.trim():'';
    const display=name&&name!==thread.preview?name:'Codex · '+native.slice(-8);
    sessions.push({native,display,workspace:typeof thread.cwd==='string'?thread.cwd:''});
  }
  return {sessions,truncated:result.nextCursor!=null};
}
async function unusedPort() {
  const s=net.createServer();
  const n=await new Promise((res,rej)=>{s.once('error',rej);s.listen(0,'127.0.0.1',()=>res(s.address().port));});
  await new Promise(r=>s.close(r));
  return n;
}
export async function startQueueService(instance){
  if(typeof WebSocket!=='function')throw Error('Node 24 with authenticated WebSocket support is required');
  if(!await supportedCli(instance)){
    throw Object.assign(Error('Codex CLI unavailable or unsupported version'),{code:'UNSUPPORTED_CLI'});
  }
  const endpoint='ws://127.0.0.1:'+await unusedPort();
  const token=randomBytes(32).toString('base64url');
  const dir=fs.mkdtempSync(path.join(instance.home,'agenthub-local-'));
  fs.chmodSync(dir,0o700);
  const file=path.join(dir,'capability');
  fs.writeFileSync(file,token,{mode:0o600,flag:'wx'});
  let alive=true;
  let p;
  const exited=new Promise(resolve=>{
    const ended=()=>{alive=false;resolve();};
    try {
      p=spawn(instance.bin,['app-server','--listen',endpoint,'--ws-auth','capability-token','--ws-token-file',file],{cwd:instance.userHome,env:instance.childEnv,shell:false,windowsHide:true,stdio:'ignore'});
      p.once('error',ended);p.once('exit',ended);
    }catch{ended();}
  });
  let closed=false;
  const close=async()=>{
    if(closed)return;closed=true;
    if(alive){
      p.kill();await Promise.race([exited,sleep(800)]);
      if(alive){p.kill('SIGKILL');await Promise.race([exited,sleep(800)]);}
    }
    try{fs.unlinkSync(file);fs.rmdirSync(dir);}catch{}
  };
  try{
    let ok=false;
    for(let i=0;alive&&i<20;i++){if(await exactRemoteRead(endpoint,token,null,150)){ok=true;break;}await sleep(100);}
    if(!ok||!alive)throw Error('Dedicated authenticated local app-server unavailable; refusing implicit daemon fallback');
    return {
      endpoint,token,exited,available:()=>alive&&!closed,
      readExact:native=>alive&&!closed?exactRemoteRead(endpoint,token,native):Promise.resolve(false),
      discover:async()=>{
        if(!alive||closed)throw Error('Queue service unavailable');
        return discoverCodex(endpoint,token);
      },
      close
    };
  }catch(e){await close();throw e;}
}
