#!/usr/bin/env python3
"""Official Codex local queue smoke test with synthetic HTTP responses and no real inference.
Runs only in a fresh temp root under this directory, never references existing sessions."""
import json, os, pathlib, subprocess, tempfile, threading, time, http.server, uuid, sys, shutil
ROOT = pathlib.Path(__file__).resolve().parent
BIN = os.environ.get('CODEX_TEST_BIN') or shutil.which('codex')
assert BIN and pathlib.Path(BIN).is_absolute(),'Set CODEX_TEST_BIN to absolute official executable'
requests=[]
class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def do_GET(self):
        self.send_response(404);self.end_headers()
    def do_POST(self):
        data=self.rfile.read(int(self.headers.get('Content-Length','0')))
        req=json.loads(data); requests.append(req)
        ident='resp_'+uuid.uuid4().hex
        item={'type':'message','id':'msg_'+uuid.uuid4().hex,'status':'completed','role':'assistant','content':[{'type':'output_text','text':'Fixture response only','annotations':[]}]}
        response={'id':ident,'object':'response','created_at':int(time.time()),'status':'completed','model':'fixture-only','output':[item],'usage':{'input_tokens':1,'output_tokens':1,'total_tokens':2,'input_tokens_details':{'cached_tokens':0},'output_tokens_details':{'reasoning_tokens':0}}}
        evs=[('response.created',{'response':{**response,'status':'in_progress','output':[]}}),
             ('response.output_item.added',{'output_index':0,'item':{**item,'status':'in_progress','content':[]}}),
             ('response.output_item.done',{'output_index':0,'item':item}),
             ('response.completed',{'response':response})]
        out=b''.join(('event: '+typ+'\ndata: '+json.dumps({'type':typ,**val})+'\n\n').encode() for typ,val in evs)
        self.send_response(200);self.send_header('Content-Type','text/event-stream');self.send_header('Content-Length',str(len(out)));self.end_headers();self.wfile.write(out)

def main():
  with tempfile.TemporaryDirectory(prefix='isolated-',dir=ROOT) as tmp:
    tmp=pathlib.Path(tmp); home=tmp/'home'; codex=home/'.codex'; cwd=tmp/'work'
    for p in (home,codex,cwd,tmp/'runtime'):p.mkdir(mode=0o700,exist_ok=True)
    server=http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    url=f'http://127.0.0.1:{server.server_port}/v1'
    (codex/'config.toml').write_text(f'''model = "fixture-only"
model_provider = "fixture"
approval_policy = "never"
sandbox_mode = "read-only"
[model_providers.fixture]
name = "isolated fixture"
base_url = "{url}"
wire_api = "responses"
requires_openai_auth = false
[analytics]
enabled = false
''')
    env={'HOME':str(home),'CODEX_HOME':str(codex),'PATH':'/usr/bin:/bin','LANG':'C.UTF-8','TMPDIR':str(tmp/'runtime'),'XDG_RUNTIME_DIR':str(tmp/'runtime'),'NO_PROXY':'127.0.0.1,localhost'}
    def cli(*args):
      return subprocess.run([BIN,*args],cwd=cwd,env=env,timeout=60,capture_output=True,text=True)
    ids=[]
    for n in range(3):
      r=cli('exec','--json','--skip-git-repo-check','-C',str(cwd),f'Initial fixture {n}')
      print('create',n,'rc=',r.returncode,'stderr_tail=',r.stderr[-700:])
      print('stdout tail',r.stdout[-1000:])
      assert r.returncode==0
      records=[json.loads(s) for s in r.stdout.splitlines() if s.startswith('{')]
      ids.append(next(e['thread_id'] for e in records if e['type']=='thread.started'))
    # No native wake flag, same home. Queue A and B exactly; C is untouched.
    for i,j in [(0,1),(1,0)]:
      token=f'fixture-send-{i}-to-{j}-{uuid.uuid4().hex}'
      # Test receiver-core against real CLI and exact thread/read.
      e={'id':token,'to_uid':ids[j],'from_uid':ids[i],'body':token,'mode':'queue'}
      js=f"import {{configuredInstance,makeReceiver}} from {json.dumps(str(ROOT/'receiver-core.mjs'))};import {{startQueueService}} from {json.dumps(str(ROOT/'queue-service.mjs'))};const instance=configuredInstance();const service=await startQueueService(instance);try{{console.log(JSON.stringify(await makeReceiver(instance,service)({json.dumps(ids[j])},{json.dumps(e)})))}}finally{{await service.close()}}"
      driver_env={**env,'AGENTHUB_CODEX_HOME':str(codex),'AGENTHUB_CODEX_USER_HOME':str(home),'AGENTHUB_CODEX_BIN':BIN}
      result=subprocess.run(['/usr/bin/node','--input-type=module','-e',js],cwd=cwd,env=driver_env,timeout=60,capture_output=True,text=True) if pathlib.Path('/usr/bin/node').exists() else subprocess.run([os.environ['TEST_NODE'],'--input-type=module','-e',js],cwd=cwd,env=driver_env,timeout=60,capture_output=True,text=True)
      print('queue',i,'to',j,result.returncode,result.stdout,result.stderr[-300:])
      assert result.returncode==0
      assert json.loads(result.stdout)['outcome']=='accepted'
    print('fixture HTTP requests after queue: ',len(requests))
    print('IDs',ids)
    # No filesystem reading of session rollouts: inspect only documented app-server calls where possible.
    server.shutdown()
if __name__=='__main__':
    if os.environ.get('AGENTHUB_ISOLATED_FIXTURE')!='EMPTY_DISPOSABLE_HOST':
        raise SystemExit('Refusing exec fixture without explicit empty-disposable-host confirmation; do not run on production desktop.')
    main()
