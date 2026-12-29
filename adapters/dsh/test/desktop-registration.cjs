/** Optional integration test for the Windows DSH 0.3.0-rc.4 Desktop distribution.
 * Run via Node, with DSH_DESKTOP_EXE and PYTHON pinned to local executables.
 * No production profile, remote model or UI. Only disposable test sessions.
 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {pathToFileURL} = require('node:url');
const {spawn,spawnSync} = require('node:child_process');
const {once} = require('node:events');
const {setTimeout:wait} = require('node:timers/promises');
const {randomUUID} = require('node:crypto');
const repo = path.resolve(__dirname,'../../..');

async function until(check, what) {
  for(let i=0;i<180;i++){
    if(await check())return;
    await wait(80);
  }
  throw Error('Timeout: '+what);
}
async function host(){
  const root = process.env.TEST_ROOT;
  assert.equal(process.env.ELECTRON_RUN_AS_NODE,'1');
  assert.equal(path.dirname(process.env.DSH_HOME),root);
  assert.equal(fs.readFileSync(path.join(root,'test-id'),'utf8'),process.env.TEST_ID);
  const install = path.join(path.dirname(process.execPath),'resources/app.asar/dsh');
  const anchor = path.join(install,'package.json');
  const requireHost = require('node:module').createRequire(anchor);
  const ds = name=>requireHost('@deepseek-ai/'+name);
  assert.equal(ds('dsh/package.json').version,'0.3.0-rc.4');
  const {initProfile,loadProfileDirectory,loadLayeredEnv} = ds('dsh-app-boot');
  const {runProfile} = ds('dsh/profile-boot');
  const dir = path.join(root,'home/profiles/desktop'), work=path.join(root,'试点工作区');
  assert(!fs.existsSync(dir));
  fs.mkdirSync(work);
  process.chdir(work);
  const pkg = '@agenthub-local/dsh';
  initProfile(dir,['@deepseek-ai/dsh-base','@deepseek-ai/dsh-web-app','@deepseek-ai/dsh-desktop-host',pkg]);
  const dst = path.join(dir,'node_modules',pkg);
  fs.mkdirSync(dst,{recursive:true});
  for(const f of ['index.js','package.json','driver.mjs','discovery.mjs','cordis.patch.yml','common.mjs','resource-tools.mjs']){
    fs.copyFileSync(path.join(repo,'adapters',['common.mjs','resource-tools.mjs'].includes(f)?'':'dsh',f),path.join(dst,f));
  }
  const config=path.join(dir,'package.json'), pack=JSON.parse(fs.readFileSync(config));
  pack.dependencies={...pack.dependencies,[pkg]:JSON.parse(fs.readFileSync(path.join(dst,'package.json'))).version};
  fs.writeFileSync(config,JSON.stringify(pack));
  const disable=['session-title-llm','session-telemetry-otel','desktop-product-telemetry','product-analytics',
                 'llm-deepseek','llm-deepseek-account','remote-config','schedule','hmr'];
  fs.writeFileSync(path.join(dir,'cordis.patch.yml'),
    '- id: agent-default-model\n  config:\n    provider: fixture\n    model: stub\n'+
    disable.map(id=>'- id: '+id+'\n  disabled: true\n').join(''));
  const profile=loadProfileDirectory('dsh',dir,anchor);
  const {ctx,shutdown}=await runProfile({environment:loadLayeredEnv('dsh'),profile:'desktop',
    resolvedProfile:{profile,installAnchor:anchor},patchFiles:[],args:['--no-open','--host','127.0.0.1','--port','0']});
  try{
    assert.equal(path.resolve(ctx.profileContext.home),process.env.DSH_HOME);
    await until(()=>ctx.get('workspaceRegistry')&&ctx.get('sessionController')&&ctx.get('tools')?.get('agenthub_whoami'),'plugin loading');
    assert.equal(ctx.agentDefaultModel.currentSelection().provider,'fixture');
    const calls=[];
    class Local extends ds('dsh-llm').LlmAdapter{
      async *stream(o){
        assert.equal(o.provider,'fixture');assert.equal(o.model,'stub');
        calls.push({id:o.sessionId,m:JSON.stringify(o.messages)});
        yield {type:'block-start',index:0,blockType:'text'};
        yield {type:'text-delta',index:0,text:'fixture'};
        yield {type:'block-end',index:0,block:{type:'text',text:'fixture'}};
        yield {type:'usage',usage:{inputTokens:1,outputTokens:1}};
        yield {type:'finish',reason:{kind:'stop'}};
      }
    }
    ctx.llm.registerAdapter(['fixture'],new Local());
    const reg=ctx.workspaceRegistry, ctl=ctx.sessionController;
    const workspace=(await reg.resolveByPath(work))||await reg.create(work,'AgentHub-OptIn');
    const agents=[];
    for(let i=0;i<3;i++){
      const {sessionId}=await ctl.create({workspaceId:workspace.id});
      const {agent}=await ctl.resolveAgent(sessionId);
      assert.equal(agent.id,sessionId);
      agents.push(agent);
    }
    const [a,b,c]=agents;
    // Use a real, disposed Session to check the attributed host-only projection.
    // Looking up the title must not reopen it or trigger a model request.
    const cold=await ctx.agents.create({sessionId:'session-'+randomUUID(),agentOptions:{provider:'fixture',model:'stub'},meta:{cwd:work}});
    const coldId=cold.agent.id;
    const coldTitle='归档前的冷标题 '+randomUUID().slice(-6);
    ctx.sessionTitle.rename(cold.agent.session,coldTitle);
    await ctx.sessions.flush(cold.agent.session);
    await ctx.sessionProjectionCache.write(cold.agent.session);
    await cold.dispose();
    assert(!ctx.sessions.get(coldId));
    const {discoverDsh}=await import(pathToFileURL(path.join(dst,'discovery.mjs')).href);
    const coldRow=(await discoverDsh(ctx)).sessions.find(s=>s.native===coldId);
    assert.equal(coldRow?.display,coldTitle);
    assert(!ctx.sessions.get(coldId));
    assert.equal(calls.length,0);
    await reg.archiveSession(coldId);
    assert(!(await discoverDsh(ctx)).sessions.some(s=>s.native===coldId));
    console.log('PASS disposed DSH session: attributed title restored from cache, no activation, archive excluded');
    const tool=(agent,name,args={})=>ctx.tools.get('agenthub_'+name,agent).execute(args,{agent});
    for(const agent of agents)assert.equal((await tool(agent,'whoami')).registered,false);
    await assert.rejects(tool(b,'list'),{code:'NOT_REGISTERED'});
    const A=await tool(a,'register',{name:'项目协作'});
    assert.equal((await tool(a,'whoami')).short,A.short);
    // ToolDefinition.execute alone skips DSH's schema validation and rendering.
    async function throughHost(agent,name,args={}){
      const id=randomUUID();
      const {results}=await ctx.tools.execute({
        agent,signal:AbortSignal.timeout(8000),
        calls:[{type:'tool-call',id,name:'agenthub_'+name,arguments:JSON.stringify(args)}]
      });
      assert.equal(results.length,1);
      assert.equal(results[0].callId,id);
      const {result}=results[0];
      if(result.isError)throw Error(JSON.stringify(result.error));
      assert.deepEqual(JSON.parse(result.content[0].text),result.value);
      return result.value;
    }
    async function listThroughHost(agent,query){
      const result=await throughHost(agent,'list',query===undefined?{}:{query});
      assert(Array.isArray(result.items));
      return result.items;
    }
    assert.deepEqual((await listThroughHost(a)).map(x=>x.uid),[A.uid]);
    assert.deepEqual(await listThroughHost(a,'no-matching-'+randomUUID()),[]);
    console.log('PASS Desktop 0.3.0-rc.4 real workspace: three unregistered sessions, one explicit registration, no grants');
    // Persist local synthetic history so the native session index can see B.
    const deliver=(await import(pathToFileURL(path.join(dst,'driver.mjs')).href)).makeDelivery(ctx,ds('dsh-llm').createUserMessage);
    const seed='synthetic-history-'+randomUUID();
    assert.equal((await deliver(b.id,{id:'fixture',from_uid:'local',to_uid:'fixture',body:seed})).persisted,true);
    await until(()=>calls.some(o=>o.id===b.id&&o.m.includes(seed))&&b.status==='idle','local history');
    await ctx.sessions.flush(b.session);
    await wait(500);
    const before=calls.length;
    const script=[
      'import sys,json,pathlib',
      'from agenthub.console import AddressBook',
      'hub, gw, native, first, seed = sys.argv[1:]',
      'book=AddressBook(hub,[gw])',
      'instance=json.loads(pathlib.Path(gw).read_text(encoding="utf8"))["instance_id"]',
      'd=book.directory()',
      'assert len(d["sessions"]) == 1 and not d["grants"]',
      'p=book.discover(instance)',
      'assert seed not in str(p) and book.directory()["sessions"] == d["sessions"]',
      'matches=[s for s in p["sessions"] if s["native"]==native]',
      'assert len(matches)==1, "Expected B among %d candidates" % len(p["sessions"])',
      's=matches[0]',
      'added=book.register(dict(instance=instance,native=native,name="项目协作",ticket=s["ticket"],expires=p["expires"]))',
      'd=book.directory()',
      'assert len(d["sessions"])==2 and not d["grants"]',
      'print(json.dumps(added))'
    ].join('\n');
    const p=spawn(process.env.PYTHON,['-B','-c',script,path.join(root,'hub'),path.join(root,'dsh.json'),b.id,A.uid,seed],
                  {cwd:repo,stdio:['ignore','pipe','inherit'],windowsHide:true,timeout:20000});
    let output='';p.stdout.on('data',b=>output+=b);
    assert.equal((await once(p,'close'))[0],0);
    assert.equal(calls.length,before);
    const B=JSON.parse(output);
    assert.equal((await tool(b,'whoami')).uid,B.uid);
    assert.equal((await tool(c,'whoami')).registered,false);
    assert.notEqual(A.short,B.short);assert.equal(A.display,B.display);
    const send=()=>tool(a,'send',{to:B.short,body:'direct registration test',request_id:randomUUID()});
    await assert.rejects(send(),{code:'DENIED'});
    console.log('PASS Desktop sessionController.list: manual registration, same names, no prompt in candidate, no wake or automatic grant');
    const allow=spawnSync(process.env.PYTHON,['-B','-m','agenthub.admin','allow','--root',path.join(root,'hub'),A.uid,B.uid],
                          {cwd:repo,windowsHide:true,timeout:6000});
    assert.equal(allow.status,0);
    const visible=await listThroughHost(a,'项目协作');
    assert.deepEqual(visible.map(x=>x.uid).sort(),[A.uid,B.uid].sort());
    assert(visible.every(x=>!('native' in x)));
    assert.deepEqual((await listThroughHost(b)).map(x=>x.uid),[B.uid]);
    console.log('PASS Desktop ToolsService.execute: schema + render, empty, self, same-name authorized pair and reverse filtering');
    const create=spawnSync(process.env.PYTHON,['-B','-c',[
      'from agenthub import resources,store',
      'import sys,time,contextlib',
      'with contextlib.closing(store.connection(sys.argv[1])) as db, store.transaction(db):',
      '    data=dict(action="create",scope="demo",name="build",members=sys.argv[2:])',
      '    print(resources.admin(db,data,time.time())["resources"][0]["id"])',
    ].join('\n'),path.join(root,'hub'),A.uid,B.uid],{cwd:repo,windowsHide:true,timeout:6000,encoding:'utf8'});
    assert.equal(create.status,0,create.stderr);
    const resource_id=create.stdout.trim();
    const ask=purpose=>({resource_id,purpose,mode:'exclusive',request_id:randomUUID(),queue:true,wake:false});
    const change=id=>({lease_id:id,request_id:randomUUID()});
    const first=(await throughHost(a,'resource_acquire',ask('构建'))).lease;
    assert.equal(first.state,'HELD');
    const queued=(await throughHost(b,'resource_acquire',ask('回归'))).lease;
    assert.equal(queued.state,'WAITING');
    assert.equal((await throughHost(a,'resource_renew',change(first.id))).lease.state,'HELD');
    assert.equal((await throughHost(a,'resource_release',{...change(first.id),note:'构建完成'})).lease.state,'RELEASED');
    const notice=(await throughHost(b,'resource_inbox')).notifications.find(n=>n.kind==='OFFERED');
    assert.equal(notice.lease_id,queued.id);assert.equal(notice.note,'构建完成');
    assert((await throughHost(b,'resource_ack',{notification_id:notice.id})).acknowledged);
    assert.equal((await throughHost(b,'resource_confirm',change(queued.id))).lease.state,'HELD');
    const tail=(await throughHost(a,'resource_acquire',ask('检查'))).lease;
    assert.equal((await throughHost(a,'resource_cancel',change(tail.id))).lease.state,'CANCELLED');
    await throughHost(b,'resource_release',change(queued.id));
    assert.equal((await throughHost(b,'resource_status',{resource_id})).resources[0].state,'FREE');
    console.log('PASS Desktop resource tools via native output validation: acquire, queue, renew, release, inbox, ack, confirm, cancel and status');
    const {lease:post}=await throughHost(a,'resource_post',{name:'Search',purpose:'Change ranking',minutes:5,request_id:randomUUID()});
    assert.equal(post.kind,'temporary');
    const ticket=(await throughHost(b,'resource_acquire',{resource_id:post.resource_id,purpose:'Verify',request_id:randomUUID()})).lease;
    assert.equal(ticket.state,'WAITING');
    await throughHost(a,'resource_release',change(post.id));
    assert.equal((await throughHost(b,'resource_confirm',change(ticket.id))).lease.state,'HELD');
    await throughHost(b,'resource_release',change(ticket.id));
    assert(!(await throughHost(a,'resource_status',{})).resources.some(r=>r.id===post.resource_id));
    console.log('PASS Desktop native resource_post with numeric estimate, shared temporary card, handoff and auto-retirement');
    const receipt=await send();
    assert.equal(receipt.state,'delivered');
    await until(()=>calls.some(o=>o.id===b.id&&o.m.includes(receipt.id))&&b.status==='idle','B direct');
    assert(!calls.some(o=>o.id!==b.id&&o.m.includes(receipt.id)));
    for(const agent of agents)await reg.archiveSession(agent.id);
    assert.equal((await reg.resolveByPath(work)).id,workspace.id);
    assert(await reg.delete(workspace.id));
    assert(!reg.get(workspace.id));
    console.log('PASS Desktop explicit grant, direct delivery to B only, test workspace removed');
  }finally{await shutdown.shutdown(0);}
}

async function main(){
  const exe=process.env.DSH_DESKTOP_EXE,py=process.env.PYTHON;
  assert(process.platform==='win32'&&path.isAbsolute(exe)&&path.isAbsolute(py));
  const root=fs.mkdtempSync(path.join(require('node:os').tmpdir(),'agenthub-desktop-optin-'));
  const home=path.join(root,'home'),hub=path.join(root,'hub'),gw=path.join(root,'dsh.json'),client=path.join(root,'client.json');
  const nonce=randomUUID();
  fs.writeFileSync(path.join(root,'test-id'),nonce);
  const env={PATH:process.env.PATH,SystemRoot:process.env.SystemRoot,TEMP:root,TMP:root,HOME:home,USERPROFILE:home,
    LOCALAPPDATA:path.join(home,'local'),APPDATA:path.join(home,'roaming'),PYTHON:py,PYTHONUTF8:'1',PYTHONDONTWRITEBYTECODE:'1'};
  const kids=[],sockets=[];
  try{
    fs.mkdirSync(home);
    for(let n=0;n<2;n++){
      const s=require('node:net').createServer();
      sockets.push(s);
      s.listen(0,'127.0.0.1');await once(s,'listening');
    }
    const [hp,gp]=sockets.map(s=>String(s.address().port));
    await Promise.all(sockets.map(s=>new Promise(ok=>s.close(ok))));
    for(const args of [['init'],['add-instance','--builtin','dsh','--name','dsh-test','--prefix','DSH','--hub-port',hp,'--gateway-port',gp,'--gateway-file',gw],
                       ['export-client','--gateway-file',gw,'--client-file',client]]){
      const r=spawnSync(py,['-B','-m','agenthub.admin',...args,'--root',hub],{env,cwd:repo,windowsHide:true,timeout:9000});
      assert.equal(r.status,0,String(r.stderr));
    }
    for(const [port,...args] of [[hp,'agenthub.server','--root',hub,'--port',hp],[gp,'agenthub.gateway','--config',gw]]){
      kids.push(spawn(py,['-B','-m',...args],{cwd:repo,env,windowsHide:true,stdio:'ignore'}));
      await until(()=>fetch('http://127.0.0.1:'+port+'/health').then(r=>r.ok).catch(()=>false),args[0]);
    }
    const child=spawn(exe,['--expose-internals',__filename,'--isolated-child'],{cwd:root,windowsHide:true,timeout:50000,
       env:{...env,ELECTRON_RUN_AS_NODE:'1',DSH_HOME:home,DSH_TELEMETRY_DISABLED:'1',TEST_ID:nonce,TEST_ROOT:root,
         DSH_INSTALL_DIR:path.join(path.dirname(exe),'resources/app.asar/dsh'),AGENTHUB_GATEWAY_FILE:client}});
    kids.push(child);
    for(const stream of [child.stdout,child.stderr]){
      const lines=require('node:readline').createInterface({input:stream});
      lines.on('line',line=>{if(/^(PASS |TEST ERROR |AssertionError:)/.test(line))console.log(line.slice(0,250));});
    }
    assert.equal((await once(child,'close'))[0],0,'Desktop test failed');
  }finally{
    for(const s of sockets)if(s.listening)s.close();
    for(const p of kids.reverse())if(p.exitCode===null&&p.signalCode===null){const exit=once(p,'exit');p.kill();await exit;}
    assert.equal(path.dirname(root),path.resolve(require('node:os').tmpdir()));
    assert.equal(fs.readFileSync(path.join(root,'test-id'),'utf8'),nonce);
    await fs.promises.rm(root,{recursive:true,force:true,maxRetries:8,retryDelay:200});
  }
}
if(process.argv[2]==='--isolated-child'){
  host().then(()=>process.exit(0)).catch(e=>{console.error('TEST ERROR '+e.message.slice(0,120)+' '+e.stack.split('\n').slice(1,4).map(x=>x.split('/').at(-1).split('\\').at(-1)).join(' '));process.exit(1);});
}else main().catch(e=>{console.error(e.message);process.exitCode=1;});
