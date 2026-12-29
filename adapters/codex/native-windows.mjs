// Disposable loopback-only Windows CLI integration. No model account or user profile.
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import assert from 'node:assert/strict';
import {spawn,spawnSync,fork,execFile} from 'node:child_process';
import {promisify} from 'node:util';
import {once} from 'node:events';
import net from 'node:net';
import http from 'node:http';
import {randomUUID} from 'node:crypto';
import {setTimeout as wait} from 'node:timers/promises';
import {configuredInstance,makeReceiver} from './receiver-core.mjs';
import {startQueueService,exactRemoteRead} from './queue-service.mjs';
import {makeClient,serveDriver} from '../common.mjs';
const repo=fileURLToPath(new URL('../../',import.meta.url));
const base=fs.mkdtempSync(path.join(os.tmpdir(),'agenthub-native-'));
assert.equal(path.dirname(base),path.resolve(os.tmpdir()));
const home=path.join(base,'home'),ch=path.join(home,'.codex'),cwd=path.join(base,'work 中文'),tmp=path.join(base,'tmp');
for(const p of [home,ch,cwd,tmp])fs.mkdirSync(p,{mode:0o700});
const bin=process.env.CODEX_TEST_BIN;
const inst=configuredInstance({AGENTHUB_CODEX_HOME:ch,AGENTHUB_CODEX_USER_HOME:home,AGENTHUB_CODEX_BIN:bin,PATH:process.env.PATH,SystemRoot:process.env.SystemRoot,WINDIR:process.env.WINDIR,TEMP:tmp,TMP:tmp,TMPDIR:tmp});
const py=process.env.PYTHON;
const env={...inst.childEnv,APPDATA:path.join(home,'Roaming'),LOCALAPPDATA:path.join(home,'Local'),PYTHONUTF8:'1',PYTHONDONTWRITEBYTECODE:'1'};
Object.assign(inst.childEnv,env);
const output=(key,data)=>console.log(key,JSON.stringify(data));
const conf=path.join(base,'cdx.client.json');
const config=(port=1)=>[
  'model = "fixture-only"','model_provider = "fixture"','approval_policy = "never"','sandbox_mode = "read-only"',
  '[analytics]','enabled = false','[model_providers.fixture]','name = "Local fixture"','base_url = "http://127.0.0.1:'+port+'/v1"','wire_api = "responses"','requires_openai_auth = false',
  '[mcp_servers.agenthub]','command = '+JSON.stringify(process.execPath),'args = ['+JSON.stringify(path.join(repo,'adapters/codex/mcp.mjs'))+']',
  'env = { AGENTHUB_GATEWAY_FILE = '+JSON.stringify(conf)+' }'
].join('\n')+'\n';
let service,ws,driver,external;
const kids=[],pending=new Map();
let seq=0;
async function connect(){
  service=await startQueueService(inst);
  ws=new WebSocket(service.endpoint,{headers:{Authorization:'Bearer '+service.token}});
  await new Promise((ok,no)=>{ws.onopen=ok;ws.onerror=no;});
  ws.onmessage=ev=>{
    const m=JSON.parse(ev.data);
    if(m.method&&/queue|turn\/started|turn\/completed/.test(m.method))output('event',[m.method,m.params.threadId,m.params.data?.length,m.params.turn?.status]);
    if(m.method){if(m.id!==undefined)ws.send(JSON.stringify({jsonrpc:'2.0',id:m.id,error:{code:-32601,message:'unsupported in isolated test'}}));return;}
    pending.get(m.id)?.(m);
  };
  const res=await call('initialize',{clientInfo:{name:'agenthub-test',version:'0.1'},capabilities:{experimentalApi:true}});
  ws.send(JSON.stringify({jsonrpc:'2.0',method:'initialized'}));
  assert.equal(fs.realpathSync.native(res.codexHome),fs.realpathSync.native(ch));
  output('isolated app-server',{homeVerified:true,version:res.userAgent.split(' ')[0]});
}
function call(method,params){
  return new Promise((ok,no)=>{
    const id=++seq;
    const timer=setTimeout(()=>{pending.delete(id);no(Error(method+':timeout'));},20000);
    pending.set(id,m=>{clearTimeout(timer);pending.delete(id);if(m.error)no(Error(method+': '+m.error.message));else ok(m.result);});
    ws.send(JSON.stringify({jsonrpc:'2.0',id,method,params}));
  });
}
async function startThread(){
  return (await call('thread/start',{cwd,ephemeral:false,model:'fixture-only',modelProvider:'fixture',sandbox:'read-only',approvalPolicy:'never'})).thread.id;
}
async function stop(){
  ws?.close();
  await service?.close();
}
const hub=path.join(base,'hub');
const cdx=path.join(base,'cdx.json');
const dsh=path.join(base,'dsh.json'),dclient=path.join(base,'dsh.client.json');
async function receive(child){
  const controller=new AbortController();
  const timer=setTimeout(()=>controller.abort(),16000);
  const options={signal:controller.signal};
  try{return await Promise.race([once(child,'message',options).then(([m])=>m),
    once(child,'exit',options).then(([code])=>{throw Error('DSH fixture exited: '+code);})]);}
  finally{clearTimeout(timer);controller.abort();}
}
async function openDSH(id=''){
  const child=fork(path.join(repo,'adapters/dsh/test/native-kernel.mjs'),['--fixture-peer'],{
    cwd,windowsHide:true,env:{...env,DSH_TEST_INSTALL:process.env.DSH_TEST_INSTALL,
      AGENTHUB_FIXTURE_STORAGE:path.join(base,'dsh-data'),AGENTHUB_TEST_DSH_ID:id,AGENTHUB_GATEWAY_FILE:dclient}});
  kids.push(child);
  const info=await receive(child);
  return {...info,async run(op,args={},other=false){const r=receive(child);child.send({op,args,other,text:args.text});return r;},
    async close(){const done=once(child,'exit',{signal:AbortSignal.timeout(8000)});child.send({op:'stop'});assert.equal((await done)[0],0);}};
}
const admin=(...args)=>{
  const p=spawnSync(py,['-m','agenthub.admin',...args,'--root',hub],{cwd:repo,env,encoding:'utf8',windowsHide:true,timeout:9000});
  assert.equal(p.status,0,p.stderr||p.error?.message);
  return JSON.parse(p.stdout);
};
async function addFromAddressBook(gateway,native,name){
  // An asynchronous child lets the in-process native discovery HTTP server
  // answer while the real operator interface fetches, signs and rechecks.
  const script = [
    'import sys, json',
    'from pathlib import Path',
    'from agenthub.console import AddressBook',
    'root, config, native, name = sys.argv[1:]',
    'book = AddressBook(root, [config])',
    'instance = json.loads(Path(config).read_text(encoding="utf-8"))["instance_id"]',
    'before = book.directory()',
    'candidates = book.discover(instance)',
    'assert before["sessions"] == book.directory()["sessions"]',
    'matches = [s for s in candidates["sessions"] if s["native"] == native]',
    'assert len(matches) == 1, "Missing exact target among %d candidates" % len(candidates["sessions"])',
    'added = book.register(dict(instance=instance, native=native, name=name, ticket=matches[0]["ticket"], expires=candidates["expires"]))',
    'after = book.directory()',
    'assert len(after["sessions"]) == len(before["sessions"]) + 1',
    'assert before["grants"] == after["grants"]',
    'print(json.dumps(added))'
  ].join('\n');
  const {stdout}=await promisify(execFile)(py,['-B','-c',script,hub,gateway,native,name],
    {cwd:repo,env,windowsHide:true,encoding:'utf8',timeout:25000});
  return JSON.parse(stdout);
}
function createResource(a,b){
  // Administrative access is restricted to this script's disposable hub.
  const script=[
    'from agenthub import resources,store',
    'import sys,time,json,contextlib',
    'with contextlib.closing(store.connection(sys.argv[1])) as db, store.transaction(db):',
    '    plan=dict(action="create",scope="Fixture",name="Module",members=sys.argv[2:],wake=True)',
    '    print(json.dumps(resources.admin(db,plan,time.time())["resources"][0]["id"]))'
  ].join('\n');
  const p=spawnSync(py,['-B','-c',script,hub,a,b],{cwd:repo,env,encoding:'utf8',timeout:6000,windowsHide:true});
  assert.equal(p.status,0,p.stderr);
  return JSON.parse(p.stdout);
}
async function exerciseResources(a,A,b,peer,D){
  const resource_id=createResource(A.uid,D.uid);
  const ask=(purpose,extra={})=>({resource_id,purpose,mode:'exclusive',request_id:randomUUID(),...extra});
  const change=(lease_id,extra={})=>({lease_id,request_id:randomUUID(),...extra});
  const first=ask('修正逻辑'),note='交接完成，先刷新版本';
  assert.equal((await tool(b,'resource_status',{resource_id},true)).code,'RESOURCE_DENIED');
  const {lease:holder}=await tool(a,'resource_acquire',first);
  assert.equal(holder.state,'HELD');
  assert.equal((await tool(a,'resource_acquire',first)).lease.id,holder.id);
  assert.equal((await tool(a,'resource_renew',change(holder.id))).lease.state,'HELD');
  const {lease:queued}=await peer.run('resource_acquire',ask('检查结果',{queue:true,wake:true}));
  assert.equal(queued.state,'WAITING');assert.equal(queued.position,1);
  assert.equal((await tool(a,'resource_release',change(queued.id),true)).code,'RESOURCE_STALE');
  assert.equal((await tool(a,'resource_release',change(holder.id,{note}))).lease.state,'RELEASED');
  const notice=await until(async()=>{
    const {notifications}=await peer.run('resource_inbox');
    return notifications.find(n=>n.kind==='OFFERED'&&n.delivery==='delivered');
  },'DSH resource notice');
  assert.equal(notice.lease_id,queued.id);assert.equal(notice.note,note);
  await peer.run('observed',{text:notice.id});
  assert.equal((await peer.run('resource_ack',{notification_id:notice.id})).acknowledged,true);
  const offered=(await peer.run('resource_status',{resource_id})).resources[0];
  assert.equal(offered.state,'OFFERED');
  assert.equal((await peer.run('resource_confirm',change(queued.id))).lease.state,'HELD');
  assert.equal((await tool(a,'resource_acquire',ask('不要预约',{queue:false}),true)).code,'RESOURCE_BUSY');
  const {lease:tail}=await tool(a,'resource_acquire',ask('重新申请'));
  assert.equal(tail.state,'WAITING');
  assert.equal((await tool(a,'resource_cancel',change(tail.id))).lease.state,'CANCELLED');
  assert.equal((await peer.run('resource_release',change(queued.id))).lease.state,'RELEASED');
  assert.equal((await tool(a,'resource_status',{resource_id})).resources[0].state,'FREE');
  console.log('PASS native Codex MCP + DSH resource tools: UID checks, HELD, queue, release, delivered wake, handoff note, confirmation, cancel, FREE');
}
async function until(check,what){
  for(let i=0;i<100;i++){
    const result=await check();
    if(result)return result;
    await wait(100);
  }
  throw Error('Timeout: '+what);
}
async function listenPorts(count){
  const sockets=[];
  for(let i=0;i<count;i++){
    const s=net.createServer();
    await new Promise((ok,no)=>{s.once('error',no);s.listen(0,'127.0.0.1',ok);});
    sockets.push(s);
  }
  const ports=sockets.map(s=>s.address().port);
  await Promise.all(sockets.map(s=>new Promise(ok=>s.close(ok))));
  return ports;
}
async function launch(port,...args){
  const p=spawn(py,['-m',...args],{cwd:repo,env,windowsHide:true,stdio:['ignore','ignore','inherit']});
  kids.push(p);
  await until(()=>fetch('http://127.0.0.1:'+port+'/health').then(r=>r.ok).catch(()=>false),args[0]);
  assert.equal(p.exitCode,null);
  return p;
}
async function tool(threadId,tool,args={},deny=false){
  // Do not supply _meta. Only the actual Codex host may attach it.
  const r=await call('mcpServer/tool/call',{threadId,server:'agenthub',tool,arguments:args});
  const data=JSON.parse(r.content[0].text);
  if(Boolean(r.isError)!==deny)throw Error(tool+': '+(data.error||'unexpected success'));
  return data;
}
async function snapshot(ids){
  const rows=[];
  for(const threadId of ids){
    const q=await call('thread/queue/list',{threadId});
    assert(!q.nextCursor);
    rows.push(q.data.map(item=>JSON.parse(item.input[0].text.split('\n').at(-1))));
  }
  return rows;
}
const inputs=[];
const blocker=Promise.withResolvers();
const hold='hold-'+randomUUID();
const stub=http.createServer(async(req,res)=>{
  if(req.method!=='POST'||!req.url.endsWith('/responses')){res.writeHead(404).end();return;}
  const data=[];for await(const chunk of req)data.push(chunk);
  const payload=JSON.parse(Buffer.concat(data));
  assert.equal(payload.model,'fixture-only');
  inputs.push(JSON.stringify(payload.input));
  if(inputs.at(-1).includes(hold))await blocker.promise;
  const item={type:'message',id:'msg_'+randomUUID(),status:'completed',role:'assistant',content:[{type:'output_text',text:'Local test response only',annotations:[]}]};
  const r={id:'resp_'+randomUUID(),model:'fixture-only',object:'response',created_at:Math.floor(Date.now()/1000),status:'completed',output:[item],usage:{input_tokens:1,output_tokens:1,total_tokens:2}};
  res.writeHead(200,{'Content-Type':'text/event-stream'});
  const emit=(type,args)=>res.write('event: '+type+'\ndata: '+JSON.stringify({type,...args})+'\n\n');
  emit('response.created',{response:{...r,status:'in_progress',output:[]}});
  emit('response.output_item.added',{output_index:0,item:{...item,status:'in_progress',content:[]}});
  emit('response.output_item.done',{output_index:0,item});
  emit('response.completed',{response:r});res.end();
});
async function history(ids){
  return Promise.all(ids.map(async threadId=>{
    const {thread}=await call('thread/read',{threadId,includeTurns:true});
    assert.equal(thread.id,threadId);
    assert.equal(thread.name,'同名测试');
    assert.equal(fs.realpathSync.native(thread.cwd),fs.realpathSync.native(cwd));
    const turns=thread.turns;
    assert(turns.every(t=>t.status==='completed'),JSON.stringify(turns.map(t=>[t.status,t.error?.message?.slice(0,100)])));
    return turns.flatMap(t=>t.items.filter(i=>i.type==='userMessage').map(i=>JSON.parse(i.content[0].text.split('\n').at(-1))));
  }));
}
async function idle(id){
  await until(async()=>{
    const {thread}=await call('thread/read',{threadId:id,includeTurns:true});
    return thread.turns.length && thread.turns.at(-1).status!=='inProgress';
  },'native idle '+id);
}
try{
  await new Promise(ok=>stub.listen(0,'127.0.0.1',ok));
  const [hp,gp,dp]=await listenPorts(3);
  admin('init');
  admin('add-instance','--builtin','codex','--name','codex-test','--prefix','CDX','--gateway-file',cdx,'--hub-port',String(hp),'--gateway-port',String(gp));
  admin('export-client','--gateway-file',cdx,'--client-file',conf);
  let central=await launch(hp,'agenthub.server','--root',hub,'--port',String(hp));
  await launch(gp,'agenthub.gateway','--config',cdx);
  admin('add-instance','--builtin','dsh','--name','dsh-test','--prefix','DSH','--gateway-file',dsh,'--hub-port',String(hp),'--gateway-port',String(dp));
  admin('export-client','--gateway-file',dsh,'--client-file',dclient);
  await launch(dp,'agenthub.gateway','--config',dsh);
  fs.writeFileSync(path.join(ch,'config.toml'),config(stub.address().port));
  await connect();
  const wrong=await exactRemoteRead(service.endpoint,'incorrect',null,1200);
  assert.equal(wrong,false);
  const recv=makeReceiver(inst,service);
  const missing=await recv(randomUUID(),{id:'fixture',mode:'queue',body:'absent'});
  output('negative',missing);
  assert.equal(missing.reason,'exact_thread_unreadable_in_pinned_home');
  driver=await serveDriver(makeClient(conf),recv,{discover:service.discover});
  const ids=[];
  for(let i=0;i<5;i++){
    const id=await startThread();
    ids.push(id);
    output('thread/start',id);
    await call('thread/name/set',{threadId:id,name:'同名测试'});
    assert(await service.readExact(id));
    assert.equal((await tool(id,'agent_whoami')).registered,false);
    assert.equal((await tool(id,'agent_list',{},true)).code,'NOT_REGISTERED');
    assert.equal((await tool(id,'resource_status',{},true)).code,'NOT_REGISTERED');
    assert.equal((await tool(id,'agent_whoami')).registered,false);
  }
  assert.equal(new Set(ids).size,5);
  assert.deepEqual(admin('directory'),[]);
  for(const id of ids){
    const entry=await tool(id,'agent_register',{name:'同名测试'});
    const identity=await tool(id,'agent_whoami');
    assert.equal(identity.registered,true);
    assert.equal(identity.uid,entry.uid);
    assert.equal(identity.display,'同名测试');
    assert.equal(identity.short,entry.short);
    assert(!('native' in identity));
    assert.deepEqual((await tool(id,'agent_list')).map(x=>x.uid),[entry.uid]);
  }
  assert.deepEqual(admin('permissions'),[]);
  console.log('PASS actual Codex MCP whoami and denied list left directory empty; explicit registration granted no access');
  const [a,b,c]=ids;
  const dir=admin('directory');
  const [A,B,C]=ids.map(id=>dir.find(d=>d.native===id));
  assert(A&&B&&C&&dir.length===5);
  output('MCP identities verified from host',ids);
  admin('allow',A.uid,B.uid);
  assert.deepEqual(await snapshot(ids),ids.map(()=>[]));
  await tool(c,'agent_send',{to:B.uid,body:'denied',request_id:randomUUID()},true);
  let peer=await openDSH();
  const {reg:D,other:E,native}=peer;
  admin('allow',D.uid,E.uid);
  admin('allow',A.uid,D.uid);
  admin('allow',D.uid,A.uid);
  assert.equal(new Set([...dir.map(d=>d.uid),D.uid,...peer.others]).size,10);
  assert.equal(admin('directory').length,10);
  const manualId=await startThread();
  await call('turn/start',{threadId:manualId,input:[{type:'text',text:'Local-only synthetic setup for directory selection',text_elements:[]}]});
  await idle(manualId);
  await call('thread/name/set',{threadId:manualId,name:'同名测试'});
  assert.equal((await tool(manualId,'agent_whoami')).registered,false);
  const manualCodex=await addFromAddressBook(cdx,manualId,'人工登记');
  const manualIdentity=await tool(manualId,'agent_whoami');
  assert.equal(manualIdentity.uid,manualCodex.uid);
  assert.equal(manualIdentity.display,'人工登记');
  assert.deepEqual((await tool(manualId,'agent_list')).map(x=>x.uid),[manualCodex.uid]);
  await tool(manualId,'agent_send',{to:B.uid,body:'denied',request_id:randomUUID()},true);
  console.log('PASS Codex signed address book selection visible in live MCP, no implicit grants.');
  const manualDsh=await addFromAddressBook(dsh,peer.candidate,'人工登记');
  const checkManual=await peer.run('check_manual');
  assert.equal(checkManual.identity.uid,manualDsh.uid);
  assert.equal(checkManual.identity.display,'人工登记');
  assert.deepEqual(checkManual.peers.map(x=>x.uid),[manualDsh.uid]);
  assert.equal(admin('directory').length,12);
  console.log('PASS DSH signed address book selection visible in native plugin, no implicit grants.');
  await exerciseResources(a,A,b,peer,D);
  const post={name:'Search',scope:'AgentHub test',purpose:'Index',minutes:15,request_id:randomUUID()};
  const {lease:mine}=await tool(a,'resource_post',post);
  assert.equal(mine.kind,'temporary');
  assert.equal((await tool(a,'resource_post',post)).lease.id,mine.id);
  const {lease:theirs}=await peer.run('resource_acquire',{resource_id:mine.resource_id,purpose:'Verify',request_id:randomUUID()});
  assert.equal(theirs.state,'WAITING');
  await tool(a,'resource_release',{lease_id:mine.id,request_id:randomUUID(),note:'index ready'});
  assert((await peer.run('resource_inbox')).notifications.some(n=>n.kind==='OFFERED'&&n.lease_id===theirs.id));
  assert.equal((await peer.run('resource_confirm',{lease_id:theirs.id,request_id:randomUUID()})).lease.state,'HELD');
  await peer.run('resource_release',{lease_id:theirs.id,request_id:randomUUID()});
  assert(!(await tool(a,'resource_status')).resources.some(r=>r.id===mine.resource_id));
  console.log('PASS temporary card: native Codex post, idempotent retry, DSH queue, offer, confirmation, final removal');
  await peer.run('list');
  await tool(a,'agent_list');
  await tool(b,'agent_list');
  const offline=once(central,'exit');central.kill();await offline;
  console.log('PASS 5 opt-in + 1 operator-added identity per host, 12 total. Central now offline.');
  const send={to:B.short,body:'甲→乙 '+randomUUID(),request_id:randomUUID()};
  const msg=await tool(a,'agent_send',send);
  output('send',msg);
  assert.equal(msg.state,'delivered');
  assert.equal((await tool(a,'agent_send',send)).id,msg.id);
  await idle(b);
  const got=await history(ids);
  assert.deepEqual(got.map(r=>r.map(m=>m.id)),[[],[msg.id],[],[],[]]);
  assert(inputs.some(i=>i.includes(send.body)));
  const reply=await tool(b,'agent_reply',{ref:got[1][0].id,body:'乙→甲 '+randomUUID(),request_id:randomUUID()});
  output('reply',reply);
  assert.equal(reply.state,'delivered');
  await tool(b,'agent_reply',{ref:msg.id,body:'duplicate',request_id:randomUUID()},true);
  await idle(a);
  const q=await history(ids);
  output('verified histories',q);
  assert.deepEqual(q.map(r=>r.map(x=>x.id)),[[reply.id],[msg.id],[],[],[]]);
  assert.equal(q[1][0].body,send.body);
  assert.equal(q[0][0].reply_to,msg.id);
  assert.deepEqual(admin('audit').counts,{});
  const local=await peer.run('send',{to:E.short,body:'DSH direct',request_id:randomUUID()});
  assert.equal(local.route,'direct');
  await peer.run('observed',{text:local.id},true);
  assert.deepEqual(admin('audit').counts,{});
  console.log('PASS real DSH + Codex direct with hub down, central mailbox empty');
  await peer.close();
  central=await launch(hp,'agenthub.server','--root',hub,'--port',String(hp));
  assert.equal((await tool(a,'agent_status',{ref:msg.id})).reply_received,true);
  const first=await tool(a,'agent_send',{to:D.uid,body:'Codex to offline DSH',request_id:randomUUID()});
  assert(['accepted','waiting_peer'].includes(first.state));
  const exit=once(central,'exit');central.kill();await exit;
  await launch(hp,'agenthub.server','--root',hub,'--port',String(hp));
  peer=await openDSH(native);
  assert.equal(peer.reg.uid,D.uid);
  output('DSH recovered original',await peer.run('observed',{text:first.id}));
  await until(async()=>(await tool(a,'agent_status',{ref:first.id})).state==='delivered','offline DSH acceptance');
  output('offline DSH receipt',await tool(a,'agent_status',{ref:first.id}));
  await driver.close();driver=null;await stop();
  const back=await peer.run('reply',{ref:first.id,body:'DSH to offline Codex',request_id:randomUUID()});
  assert(['accepted','waiting_peer'].includes(back.state));
  await connect();
  assert.deepEqual(await history(ids.slice(0,2)),q.slice(0,2));
  console.log('PASS native CLI direct, duplicate, unauthorized, one-shot reply and history reload after app-server restart.');
  driver=await serveDriver(makeClient(conf),makeReceiver(inst,service),{discover:service.discover});
  await until(async()=>(await peer.run('status',{ref:back.id})).state==='delivered','offline Codex acceptance');
  output('offline Codex receipt',await peer.run('status',{ref:back.id}));
  const pendingMail=await snapshot([a,b]);
  output('cold pending queues',pendingMail);
  assert.deepEqual(pendingMail.map(t=>t.map(m=>m.id)),[[back.id],[]]);
  assert.equal(pendingMail[0][0].reply_to,first.id);
  await driver.close();driver=null;await stop();
  await connect();
  assert.deepEqual(await snapshot([a,b]),pendingMail);
  console.log('PASS cold queue survives restart, exact A only');
  await call('thread/resume',{threadId:a,cwd,model:'fixture-only',modelProvider:'fixture',sandbox:'read-only',approvalPolicy:'never'});
  await until(async()=>inputs.some(i=>i.includes(back.id)),'cold queue consumed on resume');
  await idle(a);
  assert.deepEqual((await history([a,b])).map(t=>t.map(m=>m.id)),[[reply.id,back.id],[msg.id]]);
  assert.equal((await tool(a,'agent_whoami')).uid,A.uid);
  assert.equal((await tool(a,'agent_status',{ref:first.id})).reply_received,true);
  await peer.close();
  assert.deepEqual(admin('audit').counts,{delivered:2});
  output('PASS both offline directions with DSH restart, hub restart, Codex restart and explicit resume',admin('audit').counts);
  // The receiving app-server and the host with open threads are separate in
  // real installations. Verify visibility on the host side, not just the sender.
  await call('thread/resume',{threadId:b,cwd,model:'fixture-only',modelProvider:'fixture',sandbox:'read-only',approvalPolicy:'never'});
  external=await startQueueService(inst);
  assert.notEqual(service.endpoint,external.endpoint);
  driver=await serveDriver(makeClient(conf),makeReceiver(inst,external),{discover:external.discover});
  const delayed=await tool(a,'agent_send',{to:B.uid,body:hold,request_id:randomUUID()});
  output('separate receiver',delayed);
  assert.equal(delayed.state,'delivered');
  const pendingOrStarted=async()=>inputs.some(i=>i.includes(hold))||(await snapshot([b]))[0].some(e=>e.id===delayed.id);
  await until(pendingOrStarted,'external queue visibility');
  await wait(450);
  if(!inputs.some(i=>i.includes(hold))){
    const pending=(await snapshot([b]))[0];
    assert.deepEqual(pending.map(m=>m.id),[delayed.id]);
    console.log('Separate receiver: visible in owner queue; explicitly starting fixture turn');
    await call('thread/queue/start',{threadId:b});
  }
  await until(async()=>inputs.some(i=>i.includes(hold)),'blocked local turn');
  const busy=await tool(a,'agent_send',{to:B.uid,body:'queued while busy',request_id:randomUUID()});
  assert.equal(busy.state,'delivered');
  const during=await snapshot([a,b]);
  assert.deepEqual(during.map(t=>t.map(m=>m.id)),[[],[busy.id]]);
  output('PASS separate receiver and busy target; queue observed on owner',during);
  blocker.resolve();
  await until(async()=>inputs.some(i=>i.includes(busy.id)),'queued item consumed after busy turn');
  await idle(b);
  assert.deepEqual((await history([b]))[0].map(m=>m.id),[msg.id,delayed.id,busy.id]);
  console.log('PASS separate receiver, ordered consumption after previous turn');
  output('Local Responses fixture requests',inputs.length);
}finally{
  blocker.resolve();
  stub.close();stub.closeAllConnections();
  await driver?.close();await external?.close();await stop();
  for(const kid of kids.reverse()){if(kid.exitCode===null&&kid.signalCode===null){const done=once(kid,'exit');kid.kill();await done;}}
  await wait(1000);
  await fs.promises.rm(base,{recursive:true,force:true,maxRetries:8,retryDelay:250});
}
