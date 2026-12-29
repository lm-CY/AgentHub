"""Local operator CLI: no admin RPC, no bearer values in command output."""
import argparse, hmac, json, os, re, sqlite3, sys, time
from pathlib import Path
from contextlib import closing
from . import store as st, plugins
def parser():
    p=argparse.ArgumentParser(description=__doc__);cmd=p.add_subparsers(dest='cmd',required=True)
    def command(name):
        k=cmd.add_parser(name);k.add_argument('--root',required=True);return k
    command('init')
    k=command('add-instance');k.add_argument('--name',required=True);k.add_argument('--prefix',required=True)
    k.add_argument('--gateway-file',required=True);k.add_argument('--hub-port',type=int,default=38585)
    k.add_argument('--gateway-port',type=int,required=True)
    for target in (k, command('bind-plugin')):
        binding = target is not k
        if binding: target.add_argument('--instance',required=True)
        group=target.add_mutually_exclusive_group(required=binding)
        group.add_argument('--plugin',metavar='MANIFEST')
        group.add_argument('--builtin',choices=plugins.BUILTINS)
    command('plugins')
    k=command('export-client');k.add_argument('--gateway-file',required=True);k.add_argument('--client-file',required=True)
    for x in ['allow','revoke']:
        k=command(x);k.add_argument('source');k.add_argument('target')
    k=command('session-state');k.add_argument('uid');k.add_argument('state',choices=['active','archived','retired'])
    command('pause');command('resume');command('audit');command('directory');command('permissions')
    k=command('reconcile');k.add_argument('ref');k.add_argument('decision',choices=['host_accepted','abandon'])
    k=command('settings');k.add_argument('key',choices=sorted(set(st.DEFAULTS)-{'version','schema','paused'}));k.add_argument('value',type=int)
    return p
def run(a):
    root=Path(a.root).resolve()
    if a.cmd=='init':
        st.initialize(root);return {'initialized':True}
    try: key=json.loads((root/'admin.json').read_text(encoding='utf-8'))['credential']
    except (KeyError,ValueError,OSError): raise st.Fault('ADMIN_UNAVAILABLE','Admin credential file is missing or invalid',403)
    now=time.time()
    with closing(st.connection(root)) as db,st.transaction(db):
        st.need(isinstance(key,str) and hmac.compare_digest(st.digest(key),st.meta(db,'admin_digest')),'ADMIN_UNAVAILABLE',status=403)
        st.sweep(db,now)
        if a.cmd=='plugins':
            return [dict(instance_id=i,name=n,prefix=p,plugin=plugins.get(db,i))
                    for i,n,p in db.execute("SELECT id,name,prefix FROM instances ORDER BY name,id")]
        if a.cmd in ('add-instance','bind-plugin'):
            try:
                manifest=(plugins.builtin(a.builtin) if getattr(a,'builtin',None) else
                          plugins.load(a.plugin) if getattr(a,'plugin',None) else None)
            except ValueError as exc:
                raise st.Fault('INVALID_PLUGIN',str(exc)) from None
            if a.cmd=='bind-plugin':
                return plugins.bind_db(db,a.instance,manifest)
        if a.cmd=='add-instance':
            st.need(0<a.hub_port<65536 and 0<a.gateway_port<65536 and a.hub_port!=a.gateway_port,'INVALID','A distinct TCP port is required for the gateway')
            f=Path(a.gateway_file).resolve()
            instance,key=st.add_instance(db,a.name,a.prefix)
            if manifest is not None: plugins.bind_db(db,instance,manifest)
            config={'instance_id':instance,'instance_token':key,'prefix':a.prefix,'name':a.name,
                'gateway_token':st.token(),'state_dir':str(f.parent/(f.stem+'.state')),
                'hub_url':f'http://127.0.0.1:{a.hub_port}','listen_port':a.gateway_port}
            if manifest is not None:
                config['plugin']=manifest
            st.securefile(f,config)
            return {'instance_id':instance,'gateway_file':str(f)}
        if a.cmd=='export-client':
            cfg=json.loads(Path(a.gateway_file).read_text(encoding='utf-8'))
            st.need(type(cfg) is dict and type(cfg.get('instance_token')) is str and
                st.scalar(db,'SELECT credential FROM instances WHERE id=?',(cfg.get('instance_id'),))==st.digest(cfg['instance_token']),
                'WRONG_INSTANCE','Gateway config does not belong to this hub')
            st.securefile(a.client_file,{'listen_port':cfg['listen_port'],'gateway_token':cfg['gateway_token']})
            return {'client_file':str(Path(a.client_file).resolve()),'instance_id':cfg['instance_id']}
        if a.cmd in ('allow','revoke'):
            st.grant(db,a.source,a.target,a.cmd=='allow',now)
        elif a.cmd=='session-state': st.lifecycle(db,a.uid,a.state,now)
        elif a.cmd in ('pause','resume'):
            db.execute("UPDATE meta SET value=? WHERE key='paused'",('1' if a.cmd=='pause' else '0',))
            st.event(db,now,'admin',None,a.cmd)
        elif a.cmd=='audit':
            return {'paused':bool(st.num(db,'paused')),
             'counts':dict(db.execute('SELECT state,count(*) FROM messages GROUP BY state')),
             'outstanding':[dict(r) for r in db.execute("""SELECT id,source,target,state,reason,attempts,updated FROM messages
                WHERE state NOT IN ('delivered','failed','cancelled') ORDER BY seq""")],
             'events':[dict(r) for r in db.execute('SELECT at,kind,ref,code FROM events ORDER BY seq DESC LIMIT 100')]}
        elif a.cmd=='directory':return [dict(r) for r in db.execute('SELECT uid,instance,native,short,display,workspace,state FROM sessions ORDER BY short')]
        elif a.cmd=='permissions':return [dict(r) for r in db.execute('SELECT source,target FROM grants ORDER BY source,target')]
        elif a.cmd=='reconcile': st.reconcile(db,a.ref,a.decision,now)
        elif a.cmd=='settings':
            limits={'policy_ttl':(1,300),'lease_seconds':(2,600),'queue_ttl':(1,7*86400*52),'queue_capacity':(1,100000),
                'attempt_limit':(1,30),'rate_count':(1,1000),'rate_seconds':(1,600),'chain_limit':(1,32),'purge_after':(0,7*86400*52),'driver_ttl':(1,60)}
            lo,hi=limits[a.key];st.need(lo<=a.value<=hi,'INVALID',f'Value must be between {lo} and {hi}')
            db.execute('UPDATE meta SET value=? WHERE key=?',(str(a.value),a.key));st.bump(db)
        return {'ok':True}
def main():
    try:print(json.dumps(run(parser().parse_args()),ensure_ascii=True,indent=2))
    except (st.Fault,FileExistsError,OSError,sqlite3.Error) as e:
        print(json.dumps({'error':e.code if isinstance(e,st.Fault) else type(e).__name__,
                          'message':str(e) if isinstance(e,st.Fault) else 'local operation failed; check path and permissions'}),file=sys.stderr);sys.exit(1)
if __name__=='__main__': main()

