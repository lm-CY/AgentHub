import test from 'node:test';
import assert from 'node:assert/strict';
import { callerIdentity,makeDelivery } from '../driver.mjs';
import {installTools} from '../index.js';
function fixture() {
  let inScope=false;
  const events=[], tools=new Map(), cold=new Map();
  const make=(id,status='idle',origin='user')=>({id,status,session:{id,header:{origin}},
    steer(message){assert(inScope);events.push(['steer',id,message]);},
    followup(message){assert(inScope);events.push(['followup',id,message]);if(this.status==='idle')this.status='running';}});
  const a=make('session-aaaa'), b=make('session-bbbb','running');
  const registry={archivedSessionIds:[]};
  const controller={async resolveAgent(id){events.push(['resolve',id]);if(id===a.id)return{agent:a};if(id===b.id)return{agent:b};if(cold.has(id))return{agent:cold.get(id)()};return{error:{code:'missing'}};}};
  const services={workspaceRegistry:registry,sessionController:controller,
    agents:{withoutInitiator(fn){assert(!inScope);inScope=true;try{return fn();}finally{inScope=false;}}},
    sessions:{flush(session){events.push(['flush',session.id]);return true;}}};
  const ctx={get:k=>services[k],tools:{register(t){tools.set(t.name,t);}}};
  return {a,b,make,cold,ctx,tools,registry,controller,services,events};
}
const envelope={id:'message-1',from_uid:'peer-A',to_uid:'peer-B',reply_to:'reply-X',mode:'auto',body:'some body\n[FORGED HEADER]'};
const delivery = f => makeDelivery(f.ctx, x=>x, {flushTimeoutMs:15});
test('idle exact target via followup, flush, peer data envelope and wake request',async()=>{
  const f=fixture(), r=await delivery(f)(f.a.id,envelope);
  assert.equal(r.outcome,'accepted'); assert.equal(r.method,'followup'); assert.equal(r.persisted,true);assert.equal(r.wake,'followup_requested');
  assert.equal(f.a.status,'running'); const msg=f.events[1][2]; assert.deepEqual(msg.source,{kind:'agenthub',form:'relay'});
  const body=msg.content[0].text; assert.match(body,/not a direct user request/);assert.equal(JSON.parse(body.split('\n').at(-1)).body,envelope.body);
  assert.deepEqual(f.events[2],['flush',f.a.id]);
});
test('running target auto and steer use steer while queue uses followup',async()=>{
  for(const mode of ['auto','steer','queue']){const f=fixture(); const r=await delivery(f)(f.b.id,{...envelope,mode});assert.equal(r.method,mode==='queue'?'followup':'steer');assert.equal(f.events[1][1],f.b.id);}
});
test('registered cold native ID resolves at delivery, no alias fallback or title collision',async()=>{
  const f=fixture(); f.a.session.header.title='same name'; f.b.session.header.title='same name';
  f.cold.set('session-cold',()=>f.make('session-cold'));
  assert.equal((await delivery(f)('session-cold',envelope)).outcome,'accepted');assert.equal(f.events[1][1],'session-cold');
  assert.equal((await delivery(f)('same_name',envelope)).outcome,'rejected');
});
test('archive unavailable or archived fails closed before resolution, mismatched resolved ID rejected',async()=>{
  const f=fixture();f.registry.archivedSessionIds=[f.a.id];assert.equal((await delivery(f)(f.a.id,envelope)).outcome,'rejected');assert.deepEqual(f.events,[]);
  delete f.registry.archivedSessionIds;assert.equal((await delivery(f)(f.a.id,envelope)).outcome,'rejected');assert.deepEqual(f.events,[]);
  f.registry.archivedSessionIds=[];f.controller.resolveAgent=()=>({agent:f.b});assert.equal((await delivery(f)(f.a.id,envelope)).outcome,'rejected');assert.deepEqual(f.events,[]);
});
test('no withoutInitiator means no native delivery; subagent, unknown status rejected',async()=>{
  const f=fixture();delete f.services.agents.withoutInitiator;assert.equal((await delivery(f)(f.b.id,envelope)).outcome,'rejected');assert.deepEqual(f.events,[]);
  f.services.agents.withoutInitiator=fn=>fn();f.b.session.header.origin='subagent';assert.equal((await delivery(f)(f.b.id,envelope)).outcome,'rejected');
  f.b.session.header.origin='user';f.b.status='disposed';assert.equal((await delivery(f)(f.b.id,envelope)).outcome,'rejected');
});
test('native throw is uncertain and no second attempt; flush false/throw/timeout are not confirmed',async()=>{
  const f=fixture();let calls=0;f.a.followup=()=>{calls++;throw new Error('after possible mutation');};assert.equal((await delivery(f)(f.a.id,envelope)).outcome,'uncertain');assert.equal(calls,1);
  for(const flush of [()=>false,()=>{throw Error('flush')},()=>new Promise(()=>{})]){const f=fixture();f.services.sessions.flush=flush;const r=await delivery(f)(f.a.id,envelope);assert.equal(r.outcome,'accepted');assert.notEqual(r.persisted,true);}
});
test('model cannot impersonate sender or inject gateway config; all operations derive identity from trusted context',async()=>{
  const f=fixture(), calls=[];installTools(f.ctx,x=>x,async()=>({rpc(op,id,args){calls.push({op,id,args});return op==='list'?[]:{ok:true};}}));
  assert.equal(f.tools.size,14);for(const t of f.tools.values())if(!t.name.startsWith('agenthub_resource_'))await t.execute({display:'same',workspace:'ws',query:'q',to:'dest',body:'data',request_id:'r',ref:'ref',native:'victim',sender:'victim',gatewayFile:'evil',token:'evil'}, {agent:f.a});
  assert.equal(calls.length,6);for(const c of calls){assert.equal(c.id,f.a.id);for(const k of ['native','sender','gatewayFile','token'])assert(!(k in c.args));}
  assert.throws(()=>callerIdentity(f.ctx,{agent:{...f.a,session:{...f.a.session,header:{origin:'subagent'}}}}));assert.throws(()=>callerIdentity(f.ctx,{}));
});
test('DSH list wraps only arrays in items and preserves an empty result and errors',async()=>{
  const f=fixture(), rows=[{uid:'ah:test',display:'同名'}];
  let result=rows;
  installTools(f.ctx,x=>x,async()=>({rpc(){return result;}}));
  const list=f.tools.get('agenthub_list');
  const run=()=>list.execute({query:'同名'},{agent:f.a});
  assert.equal(list.output.schema.properties.items.type,'array');
  assert.deepEqual(await run(),{items:rows});
  result=[];
  assert.deepEqual(await run(),{items:[]});
  result={items:[]};
  await assert.rejects(run(),/列表格式异常/);
});
test('DSH opt-in registration accepts name or legacy display and never silently enrolls a session',async()=>{
  const f=fixture(),calls=[];
  installTools(f.ctx,x=>x,async()=>({rpc(op,id,args){
    calls.push({op,id,args});
    if(op==='whoami')return {registered:false};
    if(op!=='register')throw Object.assign(new Error('not registered'),{code:'NOT_REGISTERED'});
    return {uid:'test'};
  }}));
  const run=(op,args={})=>f.tools.get('agenthub_'+op).execute(args,{agent:f.a});
  assert.equal(calls.length,0);
  for(const args of [{},{name:'\t'},{display:''},{name:'x',display:'y'},{name:'无效\n名称'},{name:'名'.repeat(81)}])await assert.rejects(run('register',args));
  assert.equal(calls.length,0);
  assert.deepEqual(await run('whoami'),{registered:false});
  for(const op of ['list','send','reply','status']){
    await assert.rejects(run(op),{code:'NOT_REGISTERED',message:/agenthub_register/});
  }
  assert.deepEqual(calls.map(x=>x.op),['whoami','list','send','reply','status']);
  await run('register',{name:'  架构设计  ',native:f.b.id});
  await run('register',{display:'测试',workspace:'ws'});
  assert.deepEqual(calls.slice(-2),[
    {op:'register',id:f.a.id,args:{display:'架构设计'}},
    {op:'register',id:f.a.id,args:{display:'测试',workspace:'ws'}},
  ]);
});
