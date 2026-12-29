/** Disposable test with real DSH kernel, real supervisor-independent gateways,
 * real MCP stdio and synthetic Antigravity hook inputs. No Codex or cloud API. */
import assert from 'node:assert/strict';
import {spawn,spawnSync,fork} from 'node:child_process';
import {once} from 'node:events';
import {randomUUID} from 'node:crypto';
import fs from 'node:fs';
import net from 'node:net';
import path from 'node:path';
import readline from 'node:readline';
import os from 'node:os';
import {fileURLToPath} from 'node:url';
import {setTimeout as wait} from 'node:timers/promises';

const repo=fileURLToPath(new URL('../../',import.meta.url)),here=path.join(repo,'adapters','antigravity');
const py=process.env.PYTHON,install=process.env.DSH_TEST_INSTALL,node=process.execPath;
assert(py&&install&&path.isAbsolute(py)&&path.isAbsolute(install),'Use absolute PYTHON and DSH_TEST_INSTALL test paths');
const root=fs.mkdtempSync(path.join(os.tmpdir(),'agenthub-standalone-demo-'));
const tickets=path.join(root,'tickets'),hub=path.join(root,'hub');
const config=tag=>path.join(root,tag+'.gateway.json');
const client=tag=>path.join(root,tag+'.client.json');
const env={
  HOME:root,USERPROFILE:root,LOCALAPPDATA:root,APPDATA:root,TEMP:root,TMP:root,TMPDIR:root,
  PATH:process.platform==='win32'?path.join(process.env.SystemRoot,'System32'):'/usr/bin:/bin',
  SystemRoot:process.env.SystemRoot,PYTHONUTF8:'1',PYTHONDONTWRITEBYTECODE:'1'
};
const children=[],sockets=[];
function python(args){
  const r=spawnSync(py,['-B',...args],{cwd:repo,env,encoding:'utf8',timeout:9000,windowsHide:true});
  assert.equal(r.status,0,r.stderr||r.error?.message);
  return JSON.parse(r.stdout);
}
const admin=(...args)=>python(['-m','agenthub.admin',...args,'--root',hub]);
async function service(port,mod,...args){
  const p=spawn(py,['-B','-m',mod,...args],{cwd:repo,env,windowsHide:true,stdio:['ignore','ignore','inherit']});
  children.push(p);
  for(let i=0;i<120;i++){
    if(p.exitCode!==null)break;
    if(await fetch('http://127.0.0.1:'+port+'/health').then(r=>r.ok).catch(()=>false))return;
    await wait(100);
  }
  throw Error('Failed to start '+mod);
}
const receive=async (emitter,name)=> (await once(emitter,name,{signal:AbortSignal.timeout(16000)}))[0];
try{
  assert(!env.CODEX_HOME&&!env.CODEX_TEST_BIN&&!/codex/i.test(env.PATH));
  fs.mkdirSync(tickets,{mode:0o700});
  for(let i=0;i<3;i++){
    const socket=net.createServer();sockets.push(socket);
    socket.listen(0,'127.0.0.1');await once(socket,'listening');
  }
  const [hp,dp,ap]=sockets.map(s=>String(s.address().port));
  await Promise.all(sockets.map(s=>new Promise(ok=>s.close(ok))));
  admin('init');
  for(const [tag,prefix,port] of [['dsh','DSH',dp],['agy','AGY',ap]]){
    admin('add-instance','--builtin',tag==='dsh'?'dsh':'antigravity','--name',tag,'--prefix',prefix,'--gateway-file',config(tag),'--hub-port',hp,'--gateway-port',port);
    admin('export-client','--gateway-file',config(tag),'--client-file',client(tag));
  }
  await service(hp,'agenthub.server','--root',hub,'--port',hp);
  await service(dp,'agenthub.gateway','--config',config('dsh'));
  await service(ap,'agenthub.gateway','--config',config('agy'));
  const dsh=fork(path.join(repo,'adapters/dsh/test/native-kernel.mjs'),['--fixture-peer'],{
    cwd:root,windowsHide:true,env:{...env,DSH_TEST_INSTALL:install,
      AGENTHUB_FIXTURE_STORAGE:path.join(root,'sessions'),AGENTHUB_GATEWAY_FILE:client('dsh')}
  });
  children.push(dsh);
  const D=(await receive(dsh,'message')).reg;
  const callDsh=async(op,args={})=>{
    const reply=receive(dsh,'message');
    dsh.send({op:'resource_'+op,args});return await reply;
  };
  const server=spawn(node,[path.join(here,'mcp.mjs')],{cwd:root,windowsHide:true,
    stdio:['pipe','pipe','inherit'],env:{...env,AGENTHUB_GATEWAY_FILE:client('agy'),AGENTHUB_TICKET_DIR:tickets}});
  children.push(server);
  const lines=readline.createInterface({input:server.stdout});
  const call=async(method,params)=>{
    const id=randomUUID(),next=receive(lines,'line');
    server.stdin.write(JSON.stringify({jsonrpc:'2.0',id,method,params})+'\n');
    const r=JSON.parse(await next);assert.equal(r.id,id);return r.result;
  };
  await call('initialize',{protocolVersion:'2025-06-18',clientInfo:{name:'test-client',version:'1.0'}});
  const conversation=randomUUID();
  const tool=async(name,args={},denied=false)=>{
    const hookInput={conversationId:conversation,rootConversationId:conversation,hookEventName:'PreToolUse',
                     toolCall:{id:randomUUID(),name:'mcp_agenthub_'+name,args}};
    const hook=spawnSync(node,[path.join(here,'hook.mjs'),tickets],{cwd:root,env,timeout:5000,windowsHide:true,
      encoding:'utf8',input:JSON.stringify(hookInput)});
    assert.equal(hook.status,0);
    const patch=JSON.parse(hook.stdout);
    assert.deepEqual(Object.keys(patch),['overwrite']);
    const response=await call('tools/call',{name,arguments:{...args,...patch.overwrite}});
    const result=JSON.parse(response.content[0].text);
    assert.equal(response.isError,denied,result.error);
    return result;
  };
  assert.equal((await tool('agent_whoami')).registered,false);
  assert.equal((await tool('resource_status',{},true)).code,'NOT_REGISTERED');
  const A=await tool('agent_register',{name:'Test AGY'});
  assert.equal((await tool('agent_whoami')).uid,A.uid);
  assert.deepEqual((await tool('resource_status')).resources,[]);
  const rid=python(['-c',[
    'from agenthub import resources,store',
    'import sys,time,json,contextlib',
    'with contextlib.closing(store.connection(sys.argv[1])) as db, store.transaction(db):',
    '    plan=dict(action="create",scope="test",name="shared module",members=sys.argv[2:])',
    '    print(json.dumps(resources.admin(db,plan,time.time())["resources"][0]["id"]))'
  ].join('\n'),hub,D.uid,A.uid]);
  const request=purpose=>({resource_id:rid,purpose,request_id:randomUUID(),mode:'exclusive'});
  const change=id=>({lease_id:id,request_id:randomUUID()});
  const held=(await callDsh('acquire',request('build'))).lease;
  assert.equal(held.state,'HELD');
  const waiting=(await tool('resource_acquire',request('verify'))).lease;
  assert.equal(waiting.state,'WAITING');
  assert.equal((await tool('resource_release',change(held.id),true)).code,'RESOURCE_STALE');
  await callDsh('release',{...change(held.id),note:'not shared without messaging permission'});
  const offer=(await tool('resource_inbox')).notifications.find(n=>n.kind==='OFFERED');
  assert.equal(offer.lease_id,waiting.id);assert.equal(offer.note,'');
  assert.equal((await tool('resource_confirm',change(offer.lease_id))).lease.state,'HELD');
  await tool('resource_release',change(offer.lease_id));
  assert.equal((await callDsh('status',{resource_id:rid})).resources[0].state,'FREE');
  assert.deepEqual(admin('permissions'),[]);
  assert.deepEqual(admin('audit').counts,{});
  assert.deepEqual(fs.readdirSync(tickets),[]);
  console.log('PASS no Codex: DSH native kernel + synthetic Antigravity PreToolUse + stdio MCP + real hub and two gateways.');
  console.log('PASS HELD -> WAITING -> OFFERED -> HELD -> FREE; no cross-owner release, no unauthorized note, no messages or tickets left.');
  const closed=receive(dsh,'exit');dsh.send({op:'stop'});assert.equal(await closed,0);
  const end=receive(server,'exit');server.stdin.end();assert.equal(await end,0);
}finally{
  for(const s of sockets)if(s.listening)s.close();
  for(const p of children.reverse())if(p.exitCode===null&&p.signalCode===null){
    const exit=once(p,'exit');p.kill();await exit;
  }
  assert.equal(path.dirname(root),path.resolve(os.tmpdir()));
  await fs.promises.rm(root,{recursive:true,force:true,maxRetries:6,retryDelay:150});
}
