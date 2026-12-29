"""Run under the embedded Windows Python. Completely disposable data and no model or real CLI."""
from pathlib import Path
import json
import os
import signal
import subprocess
import sys
import tempfile
import time

from agenthub.console import AddressBook
from agenthub.gateway import http_json
from agenthub import supervisor as sv


def wait(fn, label, timeout=20):
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        value=fn()
        if value:return value
        time.sleep(.15)
    raise TimeoutError(label)


def run(base):
    python=Path(sys.executable)
    assert python.resolve().parent==sv.BUNDLE/'runtime/python'
    assert not any('WindowsApps' in x for x in sys.path)
    env=sv.child_env()
    for k in ('USERPROFILE','APPDATA','LOCALAPPDATA','HOME'):
        env[k]=str(base)
    assert not any('windowsapps' in x.lower() or 'codex.exe' in x.lower() for x in env.values())
    assert not any((Path(x)/'codex.exe').exists() for x in env['PATH'].split(';'))
    root=base/'test data 预约'
    def cli(action,*args):
        subprocess.run([str(python),'-B','-X','utf8','-m','agenthub.supervisor',action,'--data',str(root),
                        '--no-tray',*args],cwd=base,env=env,check=True,timeout=28)
    def state():
        return {c['name']:c for c in sv.active_status(root)['components']}
    def ready(name,old=None):
        st=state().get(name,{})
        return st.get('state')=='running' and st.get('pid')!=old
    def rpc(tag,uid,op,**args):
        conf=sv.read(root/f'{tag}.client.json')
        return http_json('http://127.0.0.1:'+str(conf['listen_port'])+'/rpc',conf['gateway_token'],
                         dict(op=op,native=uid,args=args),timeout=4)
    def simulate_exit(name):
        # PID comes only from our private temp directory. Verify the exact child
        # belongs to this isolated supervisor before ending a fault-test worker.
        import ctypes as ct
        from ctypes import wintypes as w
        api=ct.WinDLL('kernel32',use_last_error=True)
        api.OpenProcess.restype=w.HANDLE
        api.QueryFullProcessImageNameW.argtypes=[w.HANDLE,w.DWORD,w.LPWSTR,ct.POINTER(w.DWORD)]
        api.TerminateProcess.argtypes=[w.HANDLE,w.UINT]
        api.CloseHandle.argtypes=[w.HANDLE]
        def pid():
            if name=='supervisor':return sv.active_status(root).get('supervisor')
            return state()[name]['pid']
        original=pid()
        process=api.OpenProcess(0x1001,False,original)
        assert process
        try:
            buf=ct.create_unicode_buffer(4096)
            n=w.DWORD(len(buf))
            assert api.QueryFullProcessImageNameW(process,0,buf,ct.byref(n))
            assert Path(buf.value).samefile(python)
            assert pid()==original and sv.running(root)
            assert api.TerminateProcess(process,55)
        finally:api.CloseHandle(process)
        if name=='supervisor':
            wait(lambda:pid() and pid()!=original and ready('hub') and ready('dsh'),'watchdog restart')
            return
        wait(lambda:ready(name,original),name+' restart')
        assert state()[name]['restarts']>=1

    cli('init','--port','39615')
    cli('add','--tag','other','--builtin','generic','--name','Second fake harness','--prefix','OTH')
    try:
        cli('start')
        wait(lambda:ready('other') and ready('dsh'),'only local gateways')
        start=state()
        assert set(start)=={'hub','dsh','other'}
        cli('start')
        assert state()['hub']['pid']==start['hub']['pid']
        print('PASS private Python, isolated PATH/home, DSH + second synthetic gateway, no Codex or Node required')
        a=rpc('dsh','sa','register',display='A')
        b=rpc('other','sb','register',display='B')
        book=AddressBook(root/'hub',list(root.glob('*.gateway.json')))
        assert {i['plugin']['id'] for i in book.directory()['instances']}=={'dsh','generic'}
        book.dispatch('pair',dict(uid=a['uid'],other=b['uid'],outgoing=True,incoming=False,version=book.directory()['version']))
        rid=book.dispatch('resource',dict(action='create',name='共享编译',scope='test',members=[a['uid'],b['uid']]))['resources'][0]['id']
        def res(tag,native,action,**args):
            return rpc(tag,native,'resource',action=action,**args)
        first=res('dsh','sa','acquire',resource_id=rid,purpose='build',request_id='a')['lease']
        second=res('other','sb','acquire',resource_id=rid,purpose='verify',request_id='b')['lease']
        assert (first['state'],second['state'])==('HELD','WAITING')
        simulate_exit('other')
        assert start['hub']['pid']==state()['hub']['pid'] and start['dsh']['pid']==state()['dsh']['pid']
        res('dsh','sa','release',lease_id=first['id'],note='build ready',request_id='release')
        simulate_exit('hub')
        assert state()['dsh']['pid']==start['dsh']['pid']
        offer=res('other','sb','inbox')['notifications'][0]
        assert offer['kind']=='OFFERED' and offer['note']=='build ready'
        assert res('other','sb','confirm',lease_id=second['id'],request_id='confirm')['lease']['state']=='HELD'
        res('other','sb','release',lease_id=second['id'],request_id='release')
        print('PASS gateway and hub fault isolation, automatic restart, durable offer, authorized handoff, confirmation and release')
        post=res('dsh','sa','post',name='临时检查',purpose='build',minutes=10,request_id='p')['lease']
        queued=res('other','sb','acquire',resource_id=post['resource_id'],purpose='verify',request_id='q')['lease']
        assert queued['state']=='WAITING'
        simulate_exit('supervisor')
        assert rpc('dsh','sa','whoami')['uid']==a['uid']
        assert rpc('other',None,'plugin_info')['plugin']['id']=='generic'
        res('dsh','sa','release',lease_id=post['id'],request_id='p-done')
        assert res('other','sb','confirm',lease_id=queued['id'],request_id='claim-temp')['lease']['state']=='HELD'
        res('other','sb','release',lease_id=queued['id'],request_id='q-done')
        assert [item['id'] for item in res('dsh','sa','status')['resources']]==[rid]
        print('PASS plugin bindings and temporary queue survive supervisor restart; confirmation and automatic retirement')
        print('PASS supervisor crash recovery under login watchdog; database identity retained')
        cli('pause')
        wait(lambda:state().get('hub',{}).get('state')=='stopped','pause')
        cli('resume')
        wait(lambda:ready('hub') and ready('dsh'),'resume')
        cli('stop')
        cli('add','--tag','codex','--prefix','CDX','--name','missing','--codex',str(base/'absent/codex.exe'))
        cli('start')
        wait(lambda:state().get('receiver',{}).get('state')=='missing','missing Codex')
        assert ready('dsh') and ready('other') and ready('hub')
        assert rpc('dsh','sa','whoami')['uid']==a['uid']
        assert res('dsh','sa','status')['resources'][0]['state']=='FREE'
        print('PASS pause, resume, missing optional Codex receiver does not interrupt registration or resource status')
    finally:
        cli('stop')
        assert not sv.running(root)


if __name__=='__main__':
    with tempfile.TemporaryDirectory(prefix='agenthub-isolation-') as folder:
        run(Path(folder))
