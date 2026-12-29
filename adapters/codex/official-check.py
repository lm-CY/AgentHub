#!/usr/bin/env python3
"""Read-only official CLI capability check in a new empty Codex home; no turn creation."""
import json, os, pathlib, subprocess, tempfile, uuid, select, sys, time, socket, secrets, shutil
root=pathlib.Path(__file__).resolve().parent
bin=os.environ.get('CODEX_TEST_BIN') or shutil.which('codex')
assert bin and pathlib.Path(bin).is_absolute(),'Set CODEX_TEST_BIN to absolute official executable'
with tempfile.TemporaryDirectory(prefix='negative-',dir=root) as t:
    p=pathlib.Path(t); home=p/'home'; ch=home/'.codex'; work=p/'work'; rt=p/'runtime'
    for d in (home,ch,work,rt):d.mkdir(mode=0o700)
    env={'HOME':str(home),'CODEX_HOME':str(ch),'TMPDIR':str(rt),'XDG_RUNTIME_DIR':str(rt),'PATH':'/usr/bin:/bin','LANG':'C.UTF-8'}
    (ch/'config.toml').write_text('model = "fixture-only"\nmodel_provider = "fixture"\n[model_providers.fixture]\nname = "isolated fixture"\nbase_url = "http://127.0.0.1:1/v1"\nwire_api = "responses"\nrequires_openai_auth = false\n[analytics]\nenabled = false\n')
    def run(*args):return subprocess.run([bin,*args],env=env,cwd=work,input='',capture_output=True,text=True,timeout=10)
    v=run('--version'); assert v.returncode==0; print(v.stdout.strip())
    h=run('queue','--help'); assert h.returncode==0 and '--thread <THREAD>' in h.stdout and '--resume' in h.stdout
    proc=subprocess.Popen([bin,'app-server','--listen','stdio://'],env=env,cwd=work,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True)
    try:
        def send(x):proc.stdin.write(json.dumps(x)+'\n');proc.stdin.flush()
        def reply(id):
            while select.select([proc.stdout],[],[],10)[0]:
                line=proc.stdout.readline()
                if not line:break
                obj=json.loads(line)
                if obj.get('id')==id:return obj
            raise RuntimeError('No app-server reply')
        send({'jsonrpc':'2.0','id':1,'method':'initialize','params':{'clientInfo':{'name':'fixture','version':'0.1.0'}}})
        assert 'result' in reply(1);send({'jsonrpc':'2.0','method':'initialized'})
        print('PASS official app-server initialize')
        absent=str(uuid.uuid4())
        send({'jsonrpc':'2.0','id':2,'method':'thread/read','params':{'threadId':absent,'includeTurns':False}})
        assert 'error' in reply(2)
        print('PASS official app-server rejects missing exact UUID in isolated home')
        if '--start' in sys.argv:
            send({'jsonrpc':'2.0','id':3,'method':'thread/start','params':{'cwd':str(work),'ephemeral':False,'model':'fixture-only','modelProvider':'fixture','sandbox':'read-only','approvalPolicy':'never'}})
            r=reply(3); print('Official no-turn thread/start result:',json.dumps(r.get('error') or {'id':r['result']['thread']['id']}))
    finally:proc.terminate();proc.wait(timeout=5)


    node=os.environ.get('TEST_NODE') or shutil.which('node')
    js=f"import {{configuredInstance,makeReceiver}} from {json.dumps(str(root/'receiver-core.mjs'))};import {{startQueueService,exactRemoteRead}} from {json.dumps(str(root/'queue-service.mjs'))};const inst=configuredInstance();const service=await startQueueService(inst);try{{if(await exactRemoteRead(service.endpoint,'wrong-token',null,200))throw Error('wrong token authenticated');console.log(JSON.stringify(await makeReceiver(inst,service)({json.dumps(absent)},{{id:'fixture',body:'never sent',mode:'queue'}})))}}finally{{await service.close()}}"
    if node:
        driver_env={**env,'AGENTHUB_CODEX_HOME':str(ch),'AGENTHUB_CODEX_USER_HOME':str(home),'AGENTHUB_CODEX_BIN':bin}
        r=subprocess.run([node,'--input-type=module','-e',js],env=driver_env,cwd=work,capture_output=True,text=True,timeout=15)
        print('actual receiver negative target:',r.stdout.strip(),r.stderr[-300:])
        assert r.returncode==0 and json.loads(r.stdout)['outcome']=='not_sent'
        print('PASS actual receiver authenticated private app-server exact read and fail-closed missing UUID')
    # Local-only capability-token websocket, explicit remote endpoint and same pinned home.
    sock=socket.socket(socket.AF_INET,socket.SOCK_STREAM);sock.bind(('127.0.0.1',0));port=sock.getsockname()[1];sock.close()
    token=secrets.token_urlsafe(32); token_file=p/'capability';token_file.write_text(token);token_file.chmod(0o600)
    addr=f'ws://127.0.0.1:{port}'
    ps=subprocess.Popen([bin,'app-server','--listen',addr,'--ws-auth','capability-token','--ws-token-file',str(token_file)],env=env,cwd=work,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
    try:
        for _ in range(30):
            try:
                x=socket.create_connection(('127.0.0.1',port),.05);x.close();break
            except OSError:pass
            if ps.poll() is not None:break
            time.sleep(.1)
        assert ps.poll() is None,'private app-server websocket did not start: '+ps.stderr.read().decode()
        authenticated={**env,'AGENTHUB_FIXTURE_TOKEN':token}
        r=subprocess.run([bin,'queue','--thread',absent,'--message','AgentHub fixture only','--remote',addr,'--remote-auth-token-env','AGENTHUB_FIXTURE_TOKEN'],env=authenticated,cwd=work,input='',capture_output=True,text=True,timeout=10)
        print('explicit private websocket queue rc=',r.returncode,'stderr=',r.stderr[-400:])
        assert r.returncode!=0 and 'no rollout found' in r.stderr
        print('PASS official explicit private authenticated loopback queue rejects absent target')
    finally:
        if ps.poll() is None:ps.terminate();ps.wait(timeout=5)
