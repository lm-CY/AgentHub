"""Local per-user host, with separately supervised workers and optional adapters.
The Windows distribution uses its embedded interpreter and private Node runtime.
"""
from __future__ import annotations
import argparse
import contextlib
import hashlib
import http.client
import json
import os
from pathlib import Path
import queue
import re
import socket
import sqlite3
import subprocess as sp
import sys
import threading
import time
import webbrowser

from . import __version__, admin, plugins, store
from .winprocess import Job, autostart

APP = Path(__file__).resolve().parent.parent
BUNDLE = APP.parent
NODE = BUNDLE/'runtime/node/node.exe'
PY = Path(sys.executable).with_name('python.exe') if os.name=='nt' else Path(sys.executable)
FLAGS = getattr(sp,'CREATE_NO_WINDOW',0)
DEFAULT = Path(os.environ.get('LOCALAPPDATA',str(Path.home())))/'AgentHub'
STATE = 'components.json'


def save(path, data):
    tmp=path.with_name('.'+path.name+'.'+str(os.getpid())+'.tmp')
    try:
        tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
        os.replace(tmp,path)
    finally:
        tmp.unlink(missing_ok=True)


def read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def lock(root):
    handle=(root/'worker.lock').open('a+b')
    try:
        if os.name=='nt':
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(),msvcrt.LK_NBLCK,1)
        else:
            import fcntl
            fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def running(root):
    f=lock(root)
    if f is None:return True
    f.close()
    return False


def health(port):
    try:
        with contextlib.closing(http.client.HTTPConnection('127.0.0.1',port,timeout=.45)) as conn:
            conn.request('GET','/health')
            res=conn.getresponse()
            return res.status==200 and json.loads(res.read(2048)).get('ok') is True
    except (ValueError,OSError,AttributeError,http.client.HTTPException):
        return False


def free_port(preferred, used):
    for port in range(preferred,min(65536,preferred+512)):
        if port in used:continue
        try:
            with socket.socket() as s:
                s.bind(('127.0.0.1',port))
                used.add(port)
                return port
        except OSError:pass
    raise RuntimeError('未找到可用本机端口')


def setup(root, *, codex=None, dsh=True, port=38585):
    """Provision an empty user-local installation, or attach an existing pilot in place."""
    root.mkdir(parents=True,exist_ok=True,mode=0o700)
    if running(root):raise RuntimeError('请先停用原后台')
    cfgfile=root/'components.json'
    if cfgfile.exists():raise RuntimeError('此目录已经配置过，请直接启动')
    hub=root/'hub'
    existing=(hub/'hub.sqlite3').exists()
    if not existing:store.initialize(hub)
    confs=sorted(root.glob('*.gateway.json'))
    ports=set()
    if confs:
        hub_urls={read(f)['hub_url'] for f in confs}
        if len(hub_urls)!=1:raise RuntimeError('网关指向多个中枢')
        port=int(hub_urls.pop().rsplit(':',1)[1])
        ports={read(f)['listen_port'] for f in confs}|{port}
    else:
        port=free_port(port,ports)
    for tag,name,prefix,required in [('dsh','DSH Desktop','DSH',dsh),('codex','Codex Desktop','CDX',bool(codex))]:
        if required and not (root/(tag+'.gateway.json')).exists():
            add_gateway(root,tag,name,prefix,port,free_port(port+1,ports),builtin=tag)
    save(cfgfile,dict(hub_port=port,codex=str(codex) if codex else None,disabled=[]))


def check_tag(tag):
    if not tag or not re.fullmatch('[a-z][a-z0-9-]{0,30}',tag) or tag in ('hub','receiver'):
        raise ValueError('invalid instance tag')


def add_gateway(root,tag,name,prefix,hub_port,port,*,plugin=None,builtin=None):
    check_tag(tag)
    gateway=root/(tag+'.gateway.json')
    client=root/(tag+'.client.json')
    if gateway.exists() or client.exists():raise FileExistsError('已有同名实例')
    base=['--root',str(root/'hub'),'--gateway-file',str(gateway)]
    args=['add-instance',*base,'--name='+name,'--prefix='+prefix,'--hub-port',str(hub_port),'--gateway-port',str(port)]
    if plugin:args.extend(['--plugin',str(plugin)])
    if builtin:args.extend(['--builtin',builtin])
    created=admin.run(admin.parser().parse_args(args))
    admin.run(admin.parser().parse_args(['export-client',*base,'--client-file',str(client)]))
    return created['instance_id']


def receiver_approval(path,manifest):
    """An executable is trusted separately by the operator, never by the manifest."""
    if not manifest or manifest['receiver']!='managed':
        raise ValueError('只有 managed 插件可以指定独立接收器')
    path=Path(path)
    if (not path.is_absolute() or str(path).startswith(('//','\\\\'))
            or path.suffix!='.mjs' or ':' in str(path)[2:] or path.is_symlink()):
        raise ValueError('接收器必须是本机绝对路径的 .mjs 文件')
    path=path.resolve(strict=True)
    if str(path).startswith(('//','\\\\')) or path.suffix!='.mjs' or not path.is_file():
        raise ValueError('接收器必须是本机绝对路径的 .mjs 文件')
    with path.open('rb') as f:
        digest=hashlib.file_digest(f,'sha256').hexdigest()
    return dict(path=str(path),sha256=digest,manifest=store.digest(store.dump(manifest)))


def checked_instance(root,tag,*,need_client=True):
    """Do not pass a different instance's credentials to a managed receiver."""
    check_tag(tag)
    gateway=read(root/(tag+'.gateway.json'))
    client=root/(tag+'.client.json')
    if need_client and (client.is_symlink() or read(client)!=dict(listen_port=gateway['listen_port'],gateway_token=gateway['gateway_token'])):
        raise ValueError('客户端文件与网关不对应')
    ident=gateway['instance_id']
    with contextlib.closing(store.connection(root/'hub')) as db:
        valid=store.scalar(db,'SELECT 1 FROM instances WHERE id=? AND prefix=? AND credential=?',
                           (ident,gateway['prefix'],store.digest(gateway['instance_token'])))
    if not valid:raise ValueError('网关与当前中枢不对应')
    return ident


def configure_plugin(root,a):
    """Called only under the stopped supervisor's exclusive local lock."""
    check_tag(a.tag)
    settings=read(root/STATE)
    builtin=a.builtin
    manifest=plugins.load(a.plugin) if a.plugin else plugins.builtin(builtin) if builtin else None
    if a.codex:
        if a.receiver or a.tag!='codex' or a.plugin or builtin not in (None,'codex'):
            raise ValueError('--codex 仅供独立的内置 codex 实例使用')
        builtin='codex'
        manifest=plugins.builtin(builtin)
    approval=receiver_approval(a.receiver,manifest) if a.receiver is not None else None
    if a.action=='bind':
        if not manifest or a.name or a.prefix:
            raise ValueError('bind 必须指定插件且保持原实例名称和前缀')
        ident=checked_instance(root,a.tag,need_client=bool(approval or a.codex))
        plugins.bind(root/'hub',ident,manifest)
    else:
        name=a.name or (manifest and manifest['name'])
        prefix=a.prefix or (manifest and manifest['prefix'])
        if not name or not prefix:raise ValueError('请指定 --plugin，或 --name 和 --prefix')
        used={read(x)['listen_port'] for x in root.glob('*.gateway.json')}
        hp=settings['hub_port']
        if manifest and prefix!=manifest['prefix']:raise ValueError('实例和插件的前缀必须一致')
        ident=add_gateway(root,a.tag,name,prefix,hp,free_port(hp+1,used|{hp}),plugin=a.plugin,builtin=builtin)
    # Binding without an explicitly granted receiver revokes old launch permission.
    receivers=settings.setdefault('receivers',{})
    if approval:receivers[a.tag]=dict(approval,instance_id=ident)
    else:receivers.pop(a.tag,None)
    if a.tag=='codex':settings['codex']=a.codex
    save(root/STATE,settings)


def find_codex(configured):
    """Only use a pinned path or the current user's registered official Store package."""
    if not configured:return None
    if configured!='auto':
        candidate=Path(configured)
        if candidate.is_absolute() and candidate.name.lower()=='codex.exe' and candidate.is_file():
            return candidate
        if 'windowsapps' not in [p.lower() for p in candidate.parts]:return None
    if os.name!='nt':return None
    ps=Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe'
    script=("$c=Get-AppxPackage -Name OpenAI.Codex | Where-Object {$_.PublisherId -eq '2p2nqsd0c76g0'} | "
            "Sort-Object Version -Descending | Select-Object -First 1; if($c){$c.InstallLocation}")
    try:
        found=sp.run([str(ps),'-NoProfile','-NonInteractive','-Command',script],capture_output=True,
                     creationflags=FLAGS,timeout=6,check=True)
        path=Path(found.stdout.decode('utf-8').strip())/'app/resources/codex.exe'
        if path.is_absolute() and path.is_file():return path
    except (sp.SubprocessError,OSError,UnicodeError):pass
    return None


def child_env():
    # No model keys, CLI overrides or PATH dependencies for bundled executables.
    allow=('SystemRoot','WINDIR','TEMP','TMP','HOME','USERPROFILE','LOCALAPPDATA','APPDATA',
           'COMSPEC','PATHEXT','SystemDrive','PROGRAMDATA','PROGRAMFILES')
    env={k:os.environ[k] for k in allow if k in os.environ}
    env.update(PYTHONUTF8='1',PYTHONDONTWRITEBYTECODE='1')
    if os.name=='nt':
        system=Path(env['SystemRoot'])
        env['PATH']=os.pathsep.join(map(str,(system/'System32',system,system/'System32/WindowsPowerShell/v1.0')))
    return env


class Worker:
    def __init__(self, name, port, command, *, gateway=None, external=False):
        self.name,self.port,self.command=name,port,command
        self.gateway,self.external=gateway,external
        self.state='stopped'
        self.reason=''
        self.proc=self.job=None
        self.next=self.started=self.checked=0
        self.failures=self.consecutive=self.restarts=0

    def snapshot(self):
        return dict(name=self.name,state=self.state,reason=self.reason,restarts=self.restarts,
                    pid=self.proc.pid if self.proc else None)

    def close(self):
        try:
            if self.proc:
                if self.proc.stdin:
                    with contextlib.suppress(OSError):self.proc.stdin.close()
                    with contextlib.suppress(sp.TimeoutExpired):self.proc.wait(5)
                if self.proc.poll() is None:
                    self.proc.terminate()
                    self.proc.wait(4)
        finally:
            if self.job:self.job.close()
            self.proc=self.job=None
            self.state='stopped'
            self.reason=''
            self.next=self.consecutive=0

    def failure(self,now,reason):
        self.close()
        self.failures+=1
        self.state='retrying'
        self.reason=reason
        self.next=now+min(60,2**min(self.failures,6))

    def poll(self,now):
        if self.proc is not None:
            if self.proc.poll() is not None:
                self.failure(now,'进程已退出，将独立重试')
            elif self.port and now>=self.checked:
                self.checked=now+3
                if health(self.port):
                    self.state='running'
                    self.consecutive=0
                elif now-self.started>5:
                    self.consecutive+=1
                    if self.consecutive>=3:self.failure(now,'本机健康检查连续失败')
            elif not self.port and now-self.started>2:
                self.state='running'
            if self.state=='running' and now-self.started>60:self.failures=0
            return
        if now<self.next:return
        if self.port and health(self.port):
            self.state='retrying'
            self.reason='端口已占用，不接管其他进程'
            self.next=now+8
            return
        args,extra,reason=self.command()
        if not args:
            self.state='missing'
            self.reason=reason
            self.next=now+60
            return
        if self.failures:self.restarts+=1
        self.started=now
        self.next=self.checked=now+.3
        env=child_env()
        if self.external:
            env={k:env[k] for k in ('SystemRoot','WINDIR','TEMP','TMP') if k in env}
        self.proc=sp.Popen(args,env={**env,**extra},cwd=APP,creationflags=FLAGS,shell=False,
                           stdin=sp.PIPE if self.gateway and not self.external else sp.DEVNULL,
                           stdout=sp.DEVNULL,stderr=sp.DEVNULL)
        self.job=Job(self.proc)
        self.state='starting'
        self.reason=''


class Host:
    def __init__(self,root):
        self.root=root
        self.settings=read(root/STATE)
        self.commands=queue.SimpleQueue()
        self.tray=None
        self.gui=None
        self.visible=False
        self.active=True
        self.workers={}
        self.configs=[]
        self.last={}
        self.add('hub',self.settings['hub_port'],['agenthub.server','--root',str(root/'hub'),'--port',str(self.settings['hub_port'])])
        for cfg in sorted(root.glob('*.gateway.json')):
            name=cfg.name[:-len('.gateway.json')]
            try:
                check_tag(name)
                info=read(cfg)
                if info['hub_url']!='http://127.0.0.1:'+str(self.settings['hub_port']):raise ValueError
                gateway_port=info['listen_port']
                if type(gateway_port) is not int or not 1024<=gateway_port<=65535:raise ValueError
                self.add(name,gateway_port,['agenthub.gateway','--config',str(cfg)])
                self.configs.append(cfg)
            except (ValueError,KeyError,OSError,TypeError):
                self.log('ignored invalid gateway file '+cfg.name)
        self.disabled=set(self.settings.get('disabled',[]))-{'hub'}
        receivers=self.settings.get('receivers',{})
        for cfg in self.configs:
            tag=cfg.name[:-len('.gateway.json')]
            if tag in receivers:
                name='receiver:'+tag
                self.workers[name]=Worker(name,None,lambda tag=tag:self.external_receiver(tag),
                                          gateway=tag,external=True)
            elif tag=='codex' and self.settings.get('codex'):
                # Preserve the built-in adapter granted by pre-manifest installations.
                name='receiver'
                self.workers[name]=Worker(name,None,self.receiver,gateway=tag)
            else:continue
            if tag in self.disabled:self.disabled.add(name)

    def add(self,name,port,args):
        self.workers[name]=Worker(name,port,lambda:([str(PY),'-B','-X','utf8','-m',*args],{},''))

    def receiver(self):
        ident=checked_instance(self.root,'codex')
        manifest=plugins.lookup(self.root/'hub',ident)
        if manifest and (manifest['id']!='codex' or manifest['receiver']!='managed'):
            return None,{},'当前插件不使用内置 Codex 接收器'
        path=find_codex(self.settings['codex'])
        if not path:return None,{},'未找到可用的 Codex，消息保留在中枢'
        if not NODE.is_file():return None,{},'缺少独立 Node.js 运行时'
        if self.workers['codex'].state!='running':return None,{},'等待 Codex 网关'
        return [str(NODE),str(APP/'windows/receive.mjs')],dict(
            AGENTHUB_GATEWAY_FILE=str(self.root/'codex.client.json'),
            AGENTHUB_CODEX_HOME=str(Path.home()/'.codex'),
            AGENTHUB_CODEX_BIN=str(path),AGENTHUB_CODEX_USER_HOME=str(Path.home())),''

    def external_receiver(self,tag):
        approval=self.settings['receivers'][tag]
        if not NODE.is_file():return None,{},'缺少独立 Node.js 运行时'
        try:
            ident=checked_instance(self.root,tag)
            manifest=plugins.lookup(self.root/'hub',ident)
            checked=receiver_approval(approval['path'],manifest)
            if approval!=dict(checked,instance_id=ident):
                raise ValueError('approval mismatch')
        except (KeyError,TypeError,OSError,ValueError,store.Fault):
            return None,{},'接收器、插件或实例已变更，请核对后重新绑定'
        command=[str(NODE),'--',checked['path']]
        return command,dict(AGENTHUB_GATEWAY_FILE=str(self.root/(tag+'.client.json'))),''

    def log(self,text):
        try:
            logdir=self.root/'logs'
            logdir.mkdir(exist_ok=True)
            dest=logdir/'host.log'
            if dest.exists() and dest.stat().st_size>1_000_000:os.replace(dest,dest.with_suffix('.old'))
            with dest.open('a',encoding='utf-8') as f:print(time.strftime('%F %T'),text,file=f)
        except OSError:pass

    def summary(self):
        return {'version':__version__,'active':self.active,'tray':bool(self.tray and self.tray.added),
                'components':[w.snapshot() for w in self.workers.values()]}

    def dashboard(self):
        if not self.gui:
            from .console import AddressBook,make_server
            book=AddressBook(self.root/'hub',self.configs,runtime=self.summary)
            self.gui=make_server(book)
            threading.Thread(target=self.gui.serve_forever,daemon=True).start()
        webbrowser.open('http://'+self.gui.host+'/#'+self.gui.auth.decode().split()[1])

    def stop_workers(self):
        if self.gui:
            self.gui.shutdown()
            self.gui.server_close()
            self.gui=None
        for worker in reversed(list(self.workers.values())):
            try:worker.close()
            except Exception as e:self.log('stop '+worker.name+' '+type(e).__name__)

    def run(self,show_tray=True):
        if os.name=='nt' and show_tray:
            try:
                from .wintray import Tray
                self.tray=Tray(self.commands)
            except Exception as e:self.log('tray '+type(e).__name__)
        try:
            while True:
                now=time.monotonic()
                for op in ['stop','open','retry','pause','resume']:
                    flag=self.root/(op+'.request')
                    if flag.exists():
                        try:flag.unlink()
                        except OSError:continue
                        self.commands.put(op)
                while not self.commands.empty():
                    cmd=self.commands.get()
                    if cmd=='stop':return
                    if cmd=='pause':
                        self.active=False
                        self.stop_workers()
                    if cmd=='open':self.visible=True
                    if cmd in ('resume','open','retry'):
                        self.active=True
                        for w in self.workers.values():w.next=0
                if self.active:
                    for w in self.workers.values():
                        if w.name in self.disabled:
                            w.state='disabled'
                            continue
                        if w.gateway and not w.proc and self.workers[w.gateway].state!='running':continue
                        try:w.poll(now)
                        except Exception as e:
                            self.log(w.name+' '+type(e).__name__)
                            with contextlib.suppress(Exception):w.failure(now,'启动失败，稍后重试')
                    if self.visible and self.workers['hub'].state=='running':
                        self.visible=False
                        try:self.dashboard()
                        except Exception as e:self.log('dashboard '+type(e).__name__)
                if self.tray:
                    problems=sum(w.state in ('missing','retrying') for w in self.workers.values())
                    tip='服务已暂停' if not self.active else ('待恢复组件 '+str(problems) if problems else '本机通信与资源协调')
                    self.tray.pump('AgentHub · '+tip,self.active)
                state={'supervisor':os.getpid(),**self.summary()}
                if state!=self.last:
                    try:
                        save(self.root/'runtime-status.json',state)
                        self.last=state
                        self.log(' '.join(w.name+'='+w.state for w in self.workers.values()))
                    except OSError:pass
                time.sleep(.25)
        finally:
            self.stop_workers()
            if self.tray:self.tray.close()
            (self.root/'runtime-status.json').unlink(missing_ok=True)


def active_status(root):
    if running(root):
        try:return read(root/'runtime-status.json')
        except (OSError,ValueError):return {'active':False,'components':[]}
    return {'active':False,'components':[]}


def watch(root,show_tray):
    """Restart a crashed supervisor; a deliberate tray/CLI exit returns zero."""
    cmd=[str(PY),'-B','-X','utf8','-m','agenthub.supervisor','serve','--data',str(root)]
    if not show_tray:cmd.append('--no-tray')
    failures=0
    while True:
        started=time.monotonic()
        proc=sp.Popen(cmd,cwd=APP,env=child_env(),creationflags=FLAGS,stdin=sp.DEVNULL,
                      stdout=sp.DEVNULL,stderr=sp.DEVNULL)
        if proc.wait()==0 or (root/'stop.request').exists():return
        failures=1 if time.monotonic()-started>90 else failures+1
        if failures>=6:return
        time.sleep(min(30,2**failures))
        if running(root) or (root/'stop.request').exists():return


def main():
    p=argparse.ArgumentParser(description='AgentHub 本机服务')
    p.add_argument('action',choices=['init','add','bind','watch','serve','start','open','pause','resume','retry','stop','status','autostart'])
    p.add_argument('--data',type=Path,default=DEFAULT)
    p.add_argument('--no-tray',action='store_true')
    p.add_argument('--codex',help='explicit Codex executable or auto')
    p.add_argument('--without-dsh',action='store_true')
    p.add_argument('--port',type=int,default=38585)
    p.add_argument('--login',choices=['on','off','status'],default='status')
    p.add_argument('--tag')
    p.add_argument('--name')
    p.add_argument('--prefix')
    group=p.add_mutually_exclusive_group()
    group.add_argument('--plugin',type=Path,metavar='MANIFEST',help='add/bind a declarative plugin manifest')
    group.add_argument('--builtin',choices=plugins.BUILTINS,help='add/bind a shipped plugin manifest')
    p.add_argument('--receiver',type=Path,metavar='ABSOLUTE.mjs',
                   help='explicitly authorize a trusted local Node.js receiver for this instance')
    a=p.parse_args()
    root=a.data.resolve()
    if a.action not in ('add','bind') and (a.plugin or a.builtin or a.receiver):
        p.error('插件参数仅限 add 或 bind 使用')
    if a.action=='init':
        setup(root,codex=a.codex,dsh=not a.without_dsh,port=a.port)
        return
    if not (root/STATE).is_file():p.error('未初始化。请先运行安装或 init。')
    if a.action=='status':
        print(json.dumps(active_status(root),ensure_ascii=False))
        return
    if a.action=='autostart':
        print('login:',autostart(root,a.login))
        return
    if a.action in ('add','bind'):
        owner=lock(root)
        if not owner:p.error('请先停止后台')
        with owner:
            try:configure_plugin(root,a)
            except (ValueError,store.Fault) as exc:p.error(str(exc))
            except (OSError,sqlite3.Error,KeyError,TypeError) as exc:
                p.error('请检查实例、路径和文件权限 ('+type(exc).__name__+')')
        return
    if a.action=='watch':
        watch(root,not a.no_tray)
        return
    if a.action=='serve':
        owner=lock(root)
        if not owner:return
        try:
            (root/'stop.request').unlink(missing_ok=True)
            Host(root).run(not a.no_tray)
        finally:owner.close()
        return
    if a.action in ('start','open') and not running(root):
        cmd=[str(PY),'-B','-X','utf8','-m','agenthub.supervisor','watch','--data',str(root)]
        if a.no_tray:cmd.append('--no-tray')
        sp.Popen(cmd,cwd=APP,env=child_env(),creationflags=FLAGS,stdin=sp.DEVNULL,stdout=sp.DEVNULL,stderr=sp.DEVNULL)
        for _ in range(60):
            if running(root):break
            time.sleep(.1)
        if not running(root):raise RuntimeError('Supervisor start failed')
    if a.action=='start':
        if not active_status(root).get('active'):(root/'resume.request').touch()
        for _ in range(100):
            if any(c['name']=='hub' and c['state']=='running' for c in active_status(root)['components']):return
            time.sleep(.15)
        raise RuntimeError('Hub failed to start. See logs/host.log')
    if not running(root):
        if a.action=='stop':(root/'stop.request').touch()
        return
    (root/(a.action+'.request')).touch()
    if a.action=='stop':
        for _ in range(150):
            if not running(root):return
            time.sleep(.15)
        raise RuntimeError('Timed out stopping supervisor')


if __name__=='__main__':main()
