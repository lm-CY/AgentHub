import test from 'node:test';
import assert from 'node:assert/strict';
import {serveDriver} from './common.mjs';
import {createDshDiscovery,discoverDsh} from './dsh/discovery.mjs';
import {discoverCodex} from './codex/queue-service.mjs';

async function fixture(t,discover){
  let endpoint;
  const client={async rpc(op,native,args){
    assert.equal(op,'attach_driver');
    assert.equal(native,null);
    endpoint=args;
  }};
  const driver=await serveDriver(client,()=>assert.fail('discovery attempted delivery'),{discover});
  t.after(()=>driver.close());
  return async (body={},headers={})=>{
    const res=await fetch('http://127.0.0.1:'+endpoint.port+'/discover',{
      method:'POST',headers:{authorization:'Bearer '+endpoint.token,'Content-Type':'application/json',...headers},
      body:JSON.stringify(body)
    });
    const text=await res.text();
    assert(Buffer.byteLength(text)<=120*1024);
    return {status:res.status,...JSON.parse(text)};
  };
}

test('discovery runs only on an authenticated, explicit empty-object request',async t=>{
  const sample={native:'d-1',display:'研发',workspace:'test'};
  let calls=0;
  const get=await fixture(t,async()=>{
    calls++;
    return {sessions:[{...sample,token:'secret',preview:'body',other:{}}],truncated:false};
  });
  assert.equal((await get({},{authorization:'Bearer wrong'})).status,401);
  assert.equal((await get({},{origin:'https://invalid.example'})).status,401);
  for(const body of [null,[],{native:'d-1'},{extra:true}])assert.equal((await get(body)).status,400);
  assert.equal(calls,0);
  assert.deepEqual((await get()).result,{sessions:[sample],truncated:false});
  assert.equal(calls,1);
  await get();
  assert.equal(calls,2);
});

test('unsupported, failing or ambiguous discovery returns no partial results or exception data',async t=>{
  assert.equal((await (await fixture(t,undefined))()).status,501);
  const one={native:'a',display:'SecretName',workspace:'D:'};
  for(const entries of [[one,one],[one,{...one,native:' a'}],null]){
    const get=await fixture(t,async()=>{
      if(!entries)throw Error('do not disclose');
      return {sessions:entries,truncated:false};
    });
    assert.deepEqual(await get(),{status:503,ok:false,error:'DISCOVERY_UNAVAILABLE'});
  }
});

test('discovery enforces count, UTF-8 cell bounds and serialized JSON size without partial Unicode',async t=>{
  let display='x',workspace='dir';
  const get=await fixture(t,async()=>({sessions:Array.from({length:105},(_,i)=>({native:String(i),display,workspace})),truncated:false}));
  const first=await get();
  assert.equal(first.result.sessions.length,100);
  assert(first.result.truncated);
  display='😃'.repeat(400);workspace='\\'.repeat(2000);
  const {result}=await get();
  assert(result.sessions.length>0&&result.sessions.length<100&&result.truncated);
  assert(Buffer.byteLength(result.sessions[0].display)<=512);
  assert(Buffer.byteLength(result.sessions[0].workspace)<=1500);
  assert(!result.sessions[0].display.includes('�'));
});

test('DSH list uses metadata, skips archive and children, and never activates a session',async()=>{
  const items=['a','b','c','d','e','f'].map(sessionId=>({sessionId,cwd:'项目',projections:{values:{title:'fallback body'}}}));
  items[2].origin='subagent';
  items[3].parentSessionId='a';
  items[4].formatStatus='migration-required';
  const services={
    sessionController:{list:async()=>({items}),resolveAgent:()=>assert.fail('must not wake')},
    sessions:{get:id=>id==='a'?{id}:undefined},
    sessionTitle:{get:()=>({source:{kind:'user'},title:'我的标题'})},
    workspaceRegistry:{archivedSessionIds:['f']}
  };
  const host={get:k=>services[k]};
  assert.deepEqual(await discoverDsh(host),{
    sessions:[{native:'a',display:'我的标题',workspace:'项目'},{native:'b',display:'DSH · b',workspace:'项目'}],truncated:false
  });
  services.sessionTitle.get=()=>({title:'fallback body',source:{kind:'fallback'}});
  assert.equal((await discoverDsh(host)).sessions[0].display,'DSH · a');
  delete services.workspaceRegistry;
  await assert.rejects(discoverDsh(host));
});

test('DSH embedded host can list only known live top-level sessions',async()=>{
  const agent=(id,header)=>({id,session:{id,header}});
  const services={workspaceRegistry:{archivedSessionIds:['old']},agents:{list:()=>[
    agent('side',{origin:'side'}),agent('sub',{origin:'subagent'}),agent('old',{}),agent('live',{cwd:'C:\\项目'})
  ]}};
  assert.deepEqual((await discoverDsh({get:k=>services[k]})).sessions,
    [{native:'live',display:'DSH · live',workspace:'C:\\项目'}]);
});

test('explicit preview only; timeout gets its own sanitized HTTP reply',async t=>{
  const flags=[];
  const get=await fixture(t,async options=>{
    flags.push(options.fresh);
    throw Object.assign(Error('secret title'),{code:'DISCOVERY_TIMEOUT'});
  });
  for(const body of [{},{fresh:true},{fresh:false}])
    assert.deepEqual(await get(body),{status:504,ok:false,error:'DISCOVERY_TIMEOUT'});
  assert.equal((await get({fresh:0})).status,400);
  assert.deepEqual(flags,[true,true,false]);
});

function headerHost() {
  const records=['hot','cold','fallback','untitled','denied','archived','old','nested','child','foreign','no-path']
    .map(id=>({header:{id,cwd:'project'},live:id==='hot'}));
  records[6].formatStatus='migration-required';
  records[7].header.delegationDepth=1;
  records[8].header.origin='subagent';
  records[9].header.parentSession='cold';
  delete records[10].header.cwd;
  const decoded=[];
  const services={
    sessionQuery:{listSessions:async()=>records},
    remoteAccess:{allows:({kind,id})=>kind==='session'&&id!=='denied'},
    sessionController:{list:async()=>assert.fail('slow path'),resolveAgent:()=>assert.fail('woke session')},
    workspaceRegistry:{archivedSessionIds:['archived']},
    sessions:{get:id=>id==='hot'?{id}:undefined},
    sessionTitle:{get:()=>({source:{kind:'provider'},title:'已加载标题'})},
    sessionData:{getStatesFromCache(h,keys){
      assert.deepEqual(keys,['titleSnapshot']);decoded.push(h.id);
      if(h.id==='untitled')throw Error('missing cache');
      const snapshot=h.id==='cold'?{source:{kind:'user'},title:'缓存标题'}:
          {source:{kind:'fallback'},title:'secret prompt'};
      return {states:{titleSnapshot:snapshot}};
    }}
  };
  return {ctx:{get:k=>services[k]},services,records,decoded};
}

test('header-first discovery decodes only permitted cold top-level rows, never fallback bodies',async()=>{
  const {ctx,decoded}=headerHost();
  const rows=(await discoverDsh(ctx)).sessions;
  assert.deepEqual(rows.map(x=>x.display),['已加载标题','缓存标题','DSH · fallback','DSH · untitled']);
  assert.deepEqual(decoded,['cold','fallback','untitled']);
});

test('preview cache rechecks policy and archive, registration reads live, no stale after errors',async()=>{
  const {ctx,services,decoded,records}=headerHost();
  const discover=createDshDiscovery(ctx);
  await discover({fresh:false});
  services.workspaceRegistry.archivedSessionIds.push('hot');
  services.remoteAccess.allows=({id})=>id==='untitled';
  assert.deepEqual((await discover({fresh:false})).sessions.map(r=>r.native),['untitled']);
  assert.equal(decoded.length,3);
  records.pop();records.splice(3,1);
  assert.deepEqual((await discover()).sessions,[]);
  services.sessionQuery.listSessions=async()=>{throw Error('failure');};
  await assert.rejects(discover({fresh:true}),/failure/);
  await assert.rejects(discover({fresh:false}),/failure/);
});

test('no bypass when host authority is missing, refused or broken',async()=>{
  const {ctx,services,decoded}=headerHost();
  services.remoteAccess.allows=()=>{throw Error('denied')};
  await assert.rejects(discoverDsh(ctx),/denied/);
  delete services.remoteAccess;
  services.sessionController.list=async()=>({items:[{sessionId:'cold',projections:{values:{title:'secret'}}}]});
  assert.equal((await discoverDsh(ctx)).sessions[0].display,'DSH · cold');
  assert.equal(decoded.length,0);
  delete services.workspaceRegistry;
  await assert.rejects(discoverDsh(ctx),/archive/);
});

test('driver deadline aborts a hung listing and subsequent calls recover',async()=>{
  const {ctx,services}=headerHost();
  let captured;
  services.sessionQuery.listSessions=signal=>{captured=signal;return new Promise(()=>{});};
  const discover=createDshDiscovery(ctx,{timeoutMs:30});
  await assert.rejects(discover(),{code:'DISCOVERY_TIMEOUT'});
  assert.equal(captured.aborted,true);
  services.sessionQuery.listSessions=async()=>[];
  assert.deepEqual((await discover()).sessions,[]);
});

test('Codex discovery requests one filtered metadata page, no history or preview leaks',async t=>{
  const native='11111111-1111-1111-1111-111111111111';
  const base={id:native,source:'vscode',ephemeral:false,name:'Agent',preview:'secret',cwd:'工作区'};
  const data=[base,{...base,id:'22222222-2222-2222-2222-222222222222',name:null},
    ...[{id:'not-a-uuid'},{source:{subAgent:{}}},{parentThreadId:native},{archived:true},
      {attachedToThreadId:native},{ephemeral:true}].map(meta=>({...base,...meta}))];
  const calls=[];
  const Original=globalThis.WebSocket;
  t.after(()=>{globalThis.WebSocket=Original;});
  globalThis.WebSocket=class extends EventTarget{
    constructor(url,options){
      super();
      assert.equal(url,'ws://127.0.0.1:1234');
      assert.equal(options.headers.Authorization,'Bearer mock');
      queueMicrotask(()=>this.dispatchEvent(new Event('open')));
    }
    send(raw){
      const {id,method,params}=JSON.parse(raw);
      calls.push({method,params});
      if(!id)return;
      const result=method==='initialize'?{}:{data,nextCursor:'next'};
      queueMicrotask(()=>this.dispatchEvent(new MessageEvent('message',{data:JSON.stringify({id,result})})));
    }
    close(){}
  };
  const result=await discoverCodex('ws://127.0.0.1:1234','mock');
  assert.deepEqual(calls.map(c=>c.method),['initialize','initialized','thread/list']);
  assert.equal(calls[2].params.archived,false);
  assert.equal(calls[2].params.currentAccountOnly,true);
  assert.equal(calls[2].params.useStateDbOnly,true);
  assert.deepEqual(result,{truncated:true,sessions:[
    {native,display:'Agent',workspace:'工作区'},
    {native:data[1].id,display:'Codex · 22222222',workspace:'工作区'}
  ]});
});
