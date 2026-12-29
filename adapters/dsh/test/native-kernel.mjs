// Opt-in real public DSH kernel test; no external provider, real account or model.
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {mkdtemp,rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join,resolve} from 'node:path';
import {fileURLToPath} from 'node:url';
import {spawn,spawnSync} from 'node:child_process';
import {once} from 'node:events';
import {createServer} from 'node:net';
import {makeDelivery} from '../driver.mjs';
import {apply} from '../index.js';
import {makeClient,serveDriver} from '../../common.mjs';
const repo=fileURLToPath(new URL('../../../',import.meta.url));
if(!process.env.DSH_TEST_INSTALL)throw Error('Point DSH_TEST_INSTALL at a disposable public npm installation (see README), never your actual DSH profile');
const anchor=createRequire(resolve(process.env.DSH_TEST_INSTALL,'package.json')).resolve('@deepseek-ai/dsh/package.json');
const require=createRequire(anchor), pkg=n=>require('@deepseek-ai/'+n);
assert.equal(require('@deepseek-ai/dsh/package.json').version,'0.4.0-rc.1');
const {Context}=pkg('cordis'),{AgentRegistry}=pkg('dsh-agent'),{AgentLoop}=pkg('dsh-agent-loop');
const SessionDataService=pkg('dsh-session-data-persisted').default,Jsonl=pkg('dsh-session-persistence-jsonl');
const {SessionStore}=pkg('dsh-session-store'),SessionProjections=pkg('dsh-session-projection').default,SystemPrompt=pkg('dsh-system-prompt').default;
const {ToolsService}=pkg('dsh-tools'),ToolRegistry=pkg('dsh-tool-registry-native');
const {LlmRuntime,LlmAdapter,createUserMessage}=pkg('dsh-llm');
const peerMode=process.argv[2]==='--fixture-peer'&&typeof process.send==='function';
const temp=peerMode?await mkdtemp(join(tmpdir(),'dsh-fixture-')):await mkdtemp(join(tmpdir(),'agenthub-real-dsh-'));const ctx=new Context();
const fixtureRoot=peerMode?process.env.AGENTHUB_FIXTURE_STORAGE:temp;
const handles=[], children=[];let block,cleanup,peerDriver;const calls=[];
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
const until=async(f,label='condition')=>{for(let i=0;i<300;i++){try{const r=await f();if(r)return r;}catch{} await sleep(20);}throw Error('timed out: '+label);};
class Stub extends LlmAdapter {
 async *stream(o){
   // Every model call is this deterministic in-process stub. No network method exists.
   assert.equal(o.provider,'fixture');assert.equal(o.model,'stub');
   calls.push({sessionId:o.sessionId,messages:o.messages});
   if(block)await block.promise;
   yield {type:'block-start',index:0,blockType:'text'};
   yield {type:'text-delta',index:0,text:'stub response'};
   yield {type:'block-end',index:0,block:{type:'text',text:'stub response'}};
   yield {type:'usage',usage:{inputTokens:1,outputTokens:1}};
   yield {type:'finish',reason:{kind:'stop'}};
 }
}
const py=process.env.PYTHON||'python3';
const env={PATH:process.env.PATH,HOME:temp,PYTHONPATH:repo,PYTHONDONTWRITEBYTECODE:'1'};
if(process.platform==='win32')Object.assign(env,{SystemRoot:process.env.SystemRoot,USERPROFILE:temp,TEMP:temp,TMP:temp,PYTHONUTF8:'1'});
const admin=(...args)=>{const r=spawnSync(py,['-m','agenthub.admin',...args,'--root',join(temp,'hub')],{cwd:repo,env,encoding:'utf8'});assert.equal(r.status,0,r.stderr);return JSON.parse(r.stdout);};
function service(mod,...args){const p=spawn(py,['-m',mod,...args],{cwd:repo,env,stdio:'ignore'});children.push(p);}
async function reservePorts(){const sockets=[];for(let i=0;i<3;i++){const s=createServer();await new Promise(r=>s.listen(0,'127.0.0.1',r));sockets.push(s);}const ports=sockets.map(s=>s.address().port);await Promise.all(sockets.map(s=>new Promise(r=>s.close(r))));return ports;}
try{
 for(const [p,c] of [[Jsonl,{root:join(fixtureRoot,'sessions'),compression:'none'}],[SessionDataService,{}],[SessionStore,{}],[SessionProjections,{}],[AgentRegistry,{}],[SystemPrompt,{}],[ToolsService,{}],[ToolRegistry,{}],[LlmRuntime,{}],[AgentLoop,{agents:[],maxParallelToolCalls:1}]])ctx.plugin(p,c);
 for(const [p,c] of [[pkg('dsh-storage').default,{}],[pkg('dsh-storage-json'),{root:join(fixtureRoot,'workspace-state')}],[pkg('dsh-storage-domain'),{backend:'json'}],[pkg('dsh-workspace').default,{}]])ctx.plugin(p,c);
 await until(()=>ctx.get('agentLoop')&&ctx.get('agents')&&ctx.get('workspaceRegistry'),'native services');ctx.llm.registerAdapter(['fixture'],new Stub());
 const opts={agentOptions:{provider:'fixture',model:'stub'}};
 const make=async()=>{const h=await ctx.agents.create(opts);handles.push(h);return h.agent;};
 const a=await make(),b=await make();const tools=new Map();
 // Real workspace registry. Desktop-only session resolution uses a narrow adapter.
 const host={get(k){if(k==='sessionController')return{async resolveAgent(id){const agent=ctx.agents.get(id);if(agent)return {agent};const h=await ctx.agents.resume({...opts,resumeSessionId:id});handles.push(h);return {agent:h.agent};}};if(k==='profileContext')return{installAnchor:anchor};return ctx.get(k);},
 tools:{register(t){ctx.tools.register(t);tools.set(t.name,t);}},effect(fn){cleanup=fn();}};
 const deliver=makeDelivery(host,createUserMessage),body=(id,mode='auto')=>({id,from_uid:'A',to_uid:'B',mode,body:'synthetic '+id});
 const observed=(agent,text)=>calls.some(c=>c.sessionId===agent&&JSON.stringify(c.messages).includes(text));
 if(peerMode){
   const saved=process.env.AGENTHUB_TEST_DSH_ID;
   const agent=saved?(await host.get('sessionController').resolveAgent(saved)).agent:a;
   assert(!saved||agent.id===saved);
   // The kernel can discard a never-used blank session on exit. Persist a
   // real synthetic turn before the restart test, without touching JSONL.
   if(!saved){
     assert.equal((await deliver(agent.id,body('seed'))).persisted,true);
     await until(()=>observed(agent.id,'synthetic seed')&&agent.status==='idle','durable DSH seed');
     await ctx.sessions.flush(agent.session);
   }
   apply(host,{gatewayFile:process.env.AGENTHUB_GATEWAY_FILE});
   const run=(name,args,source=agent)=>tools.get('agenthub_'+name).execute(args,{agent:source});
   const identity=await run('whoami',{});
   assert.equal(identity.registered,Boolean(saved));
   if(!saved){
     await assert.rejects(run('list',{}),{code:'NOT_REGISTERED'});
     assert.equal((await run('whoami',{})).registered,false);
   }
   const reg=saved?identity:await run('register',{name:'同名测试',workspace:'synthetic'});
   assert.equal((await run('whoami',{})).uid,reg.uid);
   const others=[b,await make(),await make(),await make()];
   const otherRegs=[];
   for(const source of others)otherRegs.push(await run('register',{display:'同名测试',workspace:'synthetic'},source));
   const candidate=await make();
   assert.equal((await run('whoami',{},candidate)).registered,false);
   process.send({reg,other:otherRegs[0],others:otherRegs.map(s=>s.uid),native:agent.id,candidate:candidate.id});
   for(;;) {
     const [m]=await once(process,'message');
     if(m.op==='stop')break;
     if(m.op==='check_manual'){
       process.send({identity:await run('whoami',{},candidate),peers:(await run('list',{},candidate)).items});
     }else if(m.op==='observed'){
       const target=m.other?b:agent;
       await until(()=>observed(target.id,m.text)&&target.status==='idle','DSH observed '+m.text);
       for(const source of [agent,...others])if(source.id!==target.id)assert(!observed(source.id,m.text));
       process.send({observed:target.id});
     }else{
       if(m.op.startsWith('resource_')){
         const {results:[{result}]}=await ctx.tools.execute({agent:m.other?b:agent,signal:AbortSignal.timeout(8000),
           calls:[{type:'tool-call',id:'resource-'+crypto.randomUUID(),name:'agenthub_'+m.op,arguments:JSON.stringify(m.args)}]});
         assert.equal(result.isError,false,JSON.stringify(result.error));
         assert.deepEqual(JSON.parse(result.content[0].text),result.value);
         process.send(result.value);
       }else{
         assert(['list','send','reply','status'].includes(m.op));
         process.send(await run(m.op,m.args,m.other?b:agent));
       }
     }
   }
   process.disconnect();
 }else{
 const before=(await deliver(a.id,body('idle')));assert.equal(before.method,'followup');assert.equal(before.persisted,true);await until(()=>observed(a.id,'synthetic idle')&&a.status==='idle','idle wake');
 block=Promise.withResolvers();await deliver(b.id,body('begin'));await until(()=>observed(b.id,'synthetic begin'),'busy stub');assert.equal(b.status,'running');
 const steer=await deliver(b.id,body('steer')),queue=await deliver(b.id,body('queue','queue'));assert.equal(steer.method,'steer');assert.equal(queue.method,'followup');assert.equal(steer.persisted,true);assert.equal(queue.persisted,true);block.resolve();block=null;
 await until(()=>observed(b.id,'synthetic steer')&&observed(b.id,'synthetic queue')&&b.status==='idle','native steer and queued wake');
 assert(!observed(a.id,'synthetic steer'));const id=a.id;await handles[0].dispose();assert(!ctx.agents.get(id));
 const cold=await deliver(id,body('cold'));assert.equal(cold.outcome,'accepted');assert.equal(cold.persisted,true);await until(()=>observed(id,'synthetic cold')&&ctx.agents.get(id)?.status==='idle','cold exact native resume');
 await ctx.workspaceRegistry.archiveSession(b.id);
 assert(ctx.workspaceRegistry.archivedSessionIds.includes(b.id));
 assert.equal((await deliver(b.id,body('archived'))).outcome,'rejected');assert(!observed(b.id,'synthetic archived'));
 await ctx.workspaceRegistry.unarchiveSession(b.id);
 assert(!ctx.workspaceRegistry.archivedSessionIds.includes(b.id));
 console.log('Native DSH kernel: idle, running steer, running queue, JSONL flush, cold resume and real WorkspaceRegistry archive/deny/unarchive passed.');
 // Start real hub and two gateways; actual DSH plugin entrypoint and its real defineTool
 // registrations; the CDX-side peer is a trusted synthetic callback, not Codex itself.
 const [hubPort,dshPort,peerPort]=await reservePorts();admin('init');const dshFile=join(temp,'dsh.json'),peerFile=join(temp,'peer.json');
 admin('add-instance','--name','dsh-fixture','--prefix','DSH','--gateway-file',dshFile,'--hub-port',String(hubPort),'--gateway-port',String(dshPort));
 admin('add-instance','--name','peer-fixture','--prefix','CDX','--gateway-file',peerFile,'--hub-port',String(hubPort),'--gateway-port',String(peerPort));
 service('agenthub.server','--root',join(temp,'hub'),'--port',String(hubPort));await until(async()=> (await fetch('http://127.0.0.1:'+hubPort+'/health')).ok,'hub health');
 service('agenthub.gateway','--config',dshFile);service('agenthub.gateway','--config',peerFile);
 for(const port of [dshPort,peerPort])await until(async()=> (await fetch('http://127.0.0.1:'+port+'/health')).ok,'gateway health');
 apply(host,{gatewayFile:dshFile});assert.equal(tools.size,15);
 const agent=ctx.agents.get(id),run=(name,args)=>tools.get('agenthub_'+name).execute(args,{agent});
 assert.equal((await run('whoami',{})).registered,false);
 await assert.rejects(run('list',{}),{code:'NOT_REGISTERED'});
 await assert.rejects(run('resource_status',{}),{code:'NOT_REGISTERED'});
 assert.deepEqual(admin('directory'),[]);
 const dsh=await run('register',{name:'synthetic duplicate',workspace:'fixture'});
 const identity=await run('whoami',{});
 assert.equal(identity.registered,true);assert.equal(identity.uid,dsh.uid);assert.equal(identity.short,dsh.short);
 assert(!('native' in identity));
 assert.deepEqual(admin('permissions'),[]);
 const list=async args=>{
   const {results:[{result}]}=await ctx.tools.execute({agent,signal:AbortSignal.timeout(8000),
     calls:[{type:'tool-call',id:'list-'+crypto.randomUUID(),name:'agenthub_list',arguments:JSON.stringify(args)}]});
   assert.equal(result.isError,false,JSON.stringify(result.error));
   assert.deepEqual(JSON.parse(result.content[0].text),result.value);
   return result.value.items.map(s=>s.uid).sort();
 };
 assert.deepEqual(await list({}),[dsh.uid]);
 assert.deepEqual(await list({query:'nothing-like-this'}),[]);
 console.log('Native DSH tools: whoami and denied list left directory empty; explicit registration granted no access.');
 const peer=makeClient(peerFile),records=[];peerDriver=await serveDriver(peer,async(native,envelope)=>{records.push({native,envelope});return{outcome:'accepted',persisted:true,method:'synthetic-peer',wake:'requested'};});
 const peerID='peer-native-fixture';const p=await peer.rpc('register',peerID,{display:'synthetic duplicate',workspace:'fixture'});admin('allow',dsh.uid,p.uid);admin('allow',p.uid,dsh.uid);
 assert.deepEqual(await list({query:'synthetic duplicate'}),[p.uid,dsh.uid].sort());
 console.log('PASS DSH kernel ToolsService.execute: validated and rendered self, empty and authorized cross-instance lists');
 const send=await run('send',{to:p.uid,body:'plugin actual tool sends',request_id:'req-plugin-send',native:b.id});
 await until(()=>records.find(r=>r.envelope.body==='plugin actual tool sends'),'peer record');assert.equal(records[0].native,peerID);assert.equal(records[0].envelope.from_uid,dsh.uid);
 await peer.rpc('reply',peerID,{ref:send.id,body:'peer sends exact reply',request_id:'req-plugin-reply'});
 await until(()=>observed(id,'peer sends exact reply')&&agent.status==='idle','native reply wake');assert(!observed(b.id,'peer sends exact reply'));
 console.log('Actual DSH plugin apply + native defineTool registrations + real hub/gateways: send and exact native reply passed.');
 console.log('Deterministic in-process model stub calls:',calls.length,'(no paid requests)');
 }
}finally{
 block?.resolve();await peerDriver?.close();cleanup?.();for(const h of handles)await h.dispose();
 for(const p of children.reverse()){if(p.exitCode===null){p.kill();await Promise.race([new Promise(r=>p.once('exit',r)),sleep(1000)]);if(p.exitCode===null&&p.signalCode===null)p.kill('SIGKILL');}}
 await rm(temp,{recursive:true,force:true});
}
