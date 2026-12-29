import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import http from 'node:http';
import readline from 'node:readline';
import cp from 'node:child_process';
import {EventEmitter,once} from 'node:events';
import {PassThrough} from 'node:stream';
import {syncBuiltinESMExports} from 'node:module';
import {setTimeout as sleep} from 'node:timers/promises';
import {fileURLToPath} from 'node:url';
import {resourceArgs,resourceTools} from './resource-tools.mjs';
import {installTools} from './dsh/index.js';
import {serveDriver} from './common.mjs';
import {configuredInstance} from './codex/receiver-core.mjs';
import {startQueueService} from './codex/queue-service.mjs';
import {issue,claim} from './antigravity/tickets.mjs';
import {randomUUID} from 'node:crypto';

const here=path.dirname(fileURLToPath(import.meta.url));
const sample={
  post:{name:'Search',scope:'Demo',purpose:'Check indexing',minutes:20,request_id:'post-1'},
  status:{resource_id:'res:my-id'},
  acquire:{resource_id:'res:my-id',purpose:'更新构建',request_id:'1',queue:true,wake:false,mode:'exclusive'},
  confirm:{lease_id:'lease:one',request_id:'2'},
  renew:{lease_id:'lease:one',request_id:'3'},
  release:{lease_id:'lease:one',request_id:'4',note:'已更新，请重新读取'},
  cancel:{lease_id:'lease:two',request_id:'5'},
  inbox:{},
  ack:{notification_id:'note:one'}
};

test('DSH exposes only cooperative resource actions bound to trusted session identity',async()=>{
  const tools=new Map(),calls=[];
  const agent={id:'dsh-test',session:{id:'dsh-test',header:{}}};
  const ctx={get:k=>k==='workspaceRegistry'?{archivedSessionIds:[]}:null,tools:{register:t=>tools.set(t.name,t)}};
  installTools(ctx,t=>t,async()=>({rpc(op,native,args){
    calls.push({op,native,args});
    return {ok:true};
  }}));
  assert.equal(resourceTools.length,9);
  assert(!tools.has('agenthub_resource_force_release'));
  assert(!tools.has('agenthub_resource_create'));
  for(const definition of resourceTools){
    const {action}=definition, tool=tools.get('agenthub_resource_'+action);
    assert(tool);
    const args=sample[action];
    for(const forbidden of ['uid','owner','native','action','caller','admin','instance','sender']){
      await assert.rejects(tool.execute({...args,[forbidden]:'someone-else'},{agent}),/Unknown resource argument/);
    }
    await assert.rejects(tool.execute(args,{agent:{...agent,id:'other'}}),/mismatch/);
    for(const key of definition.required){
      const incomplete={...args};delete incomplete[key];
      await assert.rejects(tool.execute(incomplete,{agent}),/Missing/);
      assert.equal(tool.parameters[key].required,true);
    }
    assert.deepEqual(await tool.execute(args,{agent}),{ok:true});
    assert.deepEqual(calls.at(-1),{op:'resource',native:'dsh-test',args:{action,...args}});
  }
  assert.equal(calls.length,9);
});

test('temporary posts have bounded estimates and cannot set permissions or paths',()=>{
  const t=resourceTools.find(x=>x.action==='post');
  for(const minutes of [0,-1,0.5,1441,'10',null,NaN])assert.throws(()=>resourceArgs(t,{...sample.post,minutes}));
  for(const patch of [{paths:['one']},{members:['other']},{wake:true},{name:'a'.repeat(81)}])
    assert.throws(()=>resourceArgs(t,{...sample.post,...patch}));
});

test('resource schemas reject bad mode, nonboolean flags, spoofed actions and byte overflows',()=>{
  const def=resourceTools.find(x=>x.action==='acquire');
  for(const invalid of [{purpose:' '},{request_id:''},{queue:1},{wake:'false'},{mode:'force'},
    {purpose:'汉'.repeat(101)},{purpose:'\0'},{action:'admin'},{resource_id:[]}]){
    assert.throws(()=>resourceArgs(def,{...sample.acquire,...invalid}));
  }
  assert.equal(resourceArgs(def,{...sample.acquire,purpose:'汉'.repeat(100)}).action,'acquire');
  assert.throws(()=>resourceArgs({action:'delete'},{}));
});

test('late gateway starts and reconnects on a single callback port; close prevents future attachment',async t=>{
  let calls=0,inFlight=0,peak=0;
  const ports=new Set(),transactions=[];
  const client={async rpc(op,native,{port,token},signal){
    assert.equal(op,'attach_driver');assert.equal(native,null);
    assert(!signal.aborted);
    calls++;ports.add(port);transactions.push(token);
    peak=Math.max(++inFlight,peak);
    try{
      if(calls===1)throw Error('gateway not yet running');
      if(calls===2)await sleep(330);
    }finally{inFlight--;}
  }};
  const driver=await serveDriver(client,()=>assert.fail(),{reattachMs:250,retryInitial:true});
  t.after(()=>driver.close());
  for(let i=0;calls<3&&i<50;i++)await sleep(50);
  assert(calls>=3);
  assert.equal(ports.size,1);
  assert.equal(new Set(transactions).size,1);
  assert.equal(peak,1);
  await driver.close();
  const old=calls;await sleep(350);assert.equal(calls,old);
  await assert.rejects(serveDriver({rpc:async()=>{throw Error('fail first');}},()=>assert.fail()),/fail first/);
});

function temp(t){
  const dir=fs.mkdtempSync(path.join(os.tmpdir(),'agenthub-resource-test-'));
  t.after(()=>fs.promises.rm(dir,{recursive:true,force:true,maxRetries:5,retryDelay:200}));
  return dir;
}
const runtime=dir=>configuredInstance({AGENTHUB_CODEX_BIN:process.execPath,AGENTHUB_CODEX_HOME:dir,
    AGENTHUB_CODEX_USER_HOME:dir,PATH:process.env.PATH,SystemRoot:process.env.SystemRoot});

test('an unsupported CLI is rejected before creating an authenticated listener or token',async t=>{
  const dir=temp(t);
  await assert.rejects(startQueueService(runtime(dir)),{code:'UNSUPPORTED_CLI'});
  assert.deepEqual(fs.readdirSync(dir),[]);
});

test('unexpected queue child exit marks receiver unavailable and permits token cleanup',async t=>{
  const dir=temp(t),orig=cp.spawn,WebSocket=globalThis.WebSocket;
  const server=new EventEmitter();
  cp.spawn=(_exe,args)=>{
    if(args[0]==='app-server')return server;
    assert.deepEqual(args,['--version']);
    const check=Object.assign(new EventEmitter(),{stdout:new PassThrough(),stderr:new PassThrough()});
    queueMicrotask(()=>{check.emit('spawn');check.stdout.write('codex-cli 0.172.0-alpha.2');check.emit('close',0);});
    return check;
  };
  syncBuiltinESMExports();
  globalThis.WebSocket=class extends EventTarget{
    constructor(){super();queueMicrotask(()=>this.dispatchEvent(new Event('open')));}
    send(){this.dispatchEvent(new MessageEvent('message',{data:JSON.stringify({id:1,result:{}})}));}
    close(){}
  };
  try{
    const service=await startQueueService(runtime(dir));
    assert(service.available());
    server.emit('exit',5);
    await service.exited;
    assert(!service.available());
    await service.close();
    assert.deepEqual(fs.readdirSync(dir),[]);
  }finally{
    globalThis.WebSocket=WebSocket;
    cp.spawn=orig;syncBuiltinESMExports();
  }
});

test('generic MCP requires host conversation metadata and offers resource-only participation without Codex',async t=>{
  const dir=temp(t),calls=[];
  const token='mock-token-only-0123456789';
  const server=http.createServer(async(req,res)=>{
    assert.equal(req.headers.authorization,'Bearer '+token);
    let data='';for await(const chunk of req)data+=chunk;
    calls.push(JSON.parse(data));
    res.end(JSON.stringify({ok:true,result:{resources:[]}}));
  });
  server.listen(0,'127.0.0.1');await once(server,'listening');
  t.after(()=>server.close());
  const cfg=path.join(dir,'pilot.json');
  fs.writeFileSync(cfg,JSON.stringify({listen_port:server.address().port,gateway_token:token}),{mode:0o600});
  const child=cp.spawn(process.execPath,[path.join(here,'generic/mcp.mjs')],{
    cwd:dir,windowsHide:true,stdio:['pipe','pipe','inherit'],
    env:{AGENTHUB_GATEWAY_FILE:cfg,SystemRoot:process.env.SystemRoot,HOME:dir,TEMP:dir,TMP:dir}
  });
  t.after(()=>child.kill());
  const lines=readline.createInterface({input:child.stdout});
  let id=0;
  async function call(method,params){
    const next=once(lines,'line',{signal:AbortSignal.timeout(5000)});
    child.stdin.write(JSON.stringify({jsonrpc:'2.0',id:++id,method,params})+'\n');
    return JSON.parse((await next)[0]).result;
  }
  assert.equal((await call('initialize',{protocolVersion:'2025-06-18'})).serverInfo.name,'agenthub-resources');
  const {tools}=await call('tools/list',{});
  assert.equal(tools.length,11);
  assert(tools.some(t=>t.name==='resource_post'));
  assert(!tools.some(s=>s.name==='agent_send'||s.name==='resource_create'));
  const invoke=(_meta,args={})=>call('tools/call',{name:'resource_status',arguments:args,_meta});
  const host={'io.agenthub/nativeSessionId':'host-session-123'};
  for(const meta of [{},{sessionId:'transport-session'},{threadId:'ambiguous'}])assert((await invoke(meta)).isError);
  assert((await invoke(host,{uid:'fake'})).isError);
  assert.equal(calls.length,0);
  assert.equal((await invoke(host)).isError,false);
  assert.deepEqual(calls,[{op:'resource',native:'host-session-123',args:{action:'status'}}]);
  child.stdin.end();
});

function pre(caller,tool='resource_status',args={}){
  return {conversationId:caller,rootConversationId:caller,hookEventName:'PreToolUse',
    toolCall:{name:'mcp_agenthub_'+tool,args,id:'tool-1'}};
}
test('Antigravity synthetic hook: exact tool, root conversation and argument binding with single use and expiry',t=>{
  const dir=temp(t),id=randomUUID();
  const event=pre(id,'resource_acquire',sample.acquire);
  assert.deepEqual(issue({...event,toolCall:{...event.toolCall,name:'call_mcp_tool'}},dir),{});
  assert.deepEqual(issue({...event,toolCall:{...event.toolCall,name:'mcp_other_resource_acquire'}},dir),{});
  for(const bad of [{...event,rootConversationId:randomUUID()},{...event,hookEventName:'PostToolUse'},
    {...event,rootConversationId:undefined},pre('not-a-uuid'),pre(id,'agent_whoami',{native:id}),
    pre(id,'resource_acquire',{...sample.acquire,action:'clear'}),pre(id,'resource_status',{agenthub_ticket:'forged'})]){
    assert.equal(issue(bad,dir).decision,'deny');
  }
  assert.deepEqual(fs.readdirSync(dir),[]);
  const {overwrite}=issue(event,dir),args={...sample.acquire,...overwrite};
  assert.deepEqual(Object.keys(overwrite),['agenthub_ticket']);
  assert.equal(claim(dir,'resource_acquire',args),id);
  assert.throws(()=>claim(dir,'resource_acquire',args),/ticket/);
  const mismatch=issue(event,dir).overwrite;
  assert.throws(()=>claim(dir,'resource_acquire',{...sample.acquire,...mismatch,purpose:'other'}),/ticket/);
  assert.throws(()=>claim(dir,'resource_acquire',{...sample.acquire,...mismatch}),/ticket/);
  const different=issue(pre(id,'resource_status'),dir).overwrite;
  assert.throws(()=>claim(dir,'resource_inbox',different),/ticket/);
  const old=issue(event,dir).overwrite;
  const f=path.join(dir,'ah-'+old.agenthub_ticket+'.pending');
  const record=JSON.parse(fs.readFileSync(f,'utf8'));
  assert(!JSON.stringify(record).includes(sample.acquire.purpose));
  fs.writeFileSync(f,JSON.stringify({...record,created:Date.now()-60000}));
  assert.throws(()=>claim(dir,'resource_acquire',{...sample.acquire,...old}),/ticket/);
  assert.deepEqual(fs.readdirSync(dir),[]);
});

test('Antigravity synthetic PreToolUse executable + MCP stdio: unverified calls fail closed',async t=>{
  const dir=temp(t),calls=[],token='mock-token-only-0123456789',caller=randomUUID();
  const env={SystemRoot:process.env.SystemRoot,HOME:dir,TEMP:dir,TMP:dir};
  const event=pre(caller,'resource_status');
  const hook=cp.spawnSync(process.execPath,[path.join(here,'antigravity/hook.mjs'),dir],{
    cwd:dir,env,windowsHide:true,input:JSON.stringify(event),encoding:'utf8',timeout:5000});
  assert.equal(hook.status,0,hook.stderr);
  const patch=JSON.parse(hook.stdout);
  assert.deepEqual(Object.keys(patch),['overwrite']);
  const server=http.createServer(async(req,res)=>{
    assert.equal(req.headers.authorization,'Bearer '+token);
    let data='';for await(const chunk of req)data+=chunk;
    calls.push(JSON.parse(data));res.end(JSON.stringify({ok:true,result:{resources:[]}}));
  });
  server.listen(0,'127.0.0.1');await once(server,'listening');
  t.after(()=>server.close());
  const cfg=path.join(dir,'pilot.json');
  fs.writeFileSync(cfg,JSON.stringify({listen_port:server.address().port,gateway_token:token}),{mode:0o600});
  const child=cp.spawn(process.execPath,[path.join(here,'antigravity/mcp.mjs')],{
    cwd:dir,windowsHide:true,stdio:['pipe','pipe','inherit'],
    env:{...env,AGENTHUB_GATEWAY_FILE:cfg,AGENTHUB_TICKET_DIR:dir}
  });
  t.after(()=>child.kill());
  const lines=readline.createInterface({input:child.stdout});
  let id=0;
  async function invoke(args){
    const next=once(lines,'line',{signal:AbortSignal.timeout(5000)});
    child.stdin.write(JSON.stringify({jsonrpc:'2.0',id:++id,method:'tools/call',
      params:{name:'resource_status',_meta:{threadId:randomUUID()},arguments:args}})+'\n');
    return JSON.parse((await next)[0]).result;
  }
  assert((await invoke({})).isError);
  assert((await invoke({native:caller})).isError);
  assert((await invoke({agenthub_ticket:'x'.repeat(64)})).isError);
  assert.equal(calls.length,0);
  assert(!(await invoke(patch.overwrite)).isError);
  assert((await invoke(patch.overwrite)).isError);
  assert.deepEqual(calls,[{op:'resource',native:caller,args:{action:'status'}}]);
  child.stdin.end();
});
