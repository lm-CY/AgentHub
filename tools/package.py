"""Reproducibly package only reviewed source files, never a project/runtime directory."""
import argparse, gzip, hashlib, io, json, tarfile, zipfile
from pathlib import Path
FILES = """.gitignore
ACCEPTANCE.md
AgentHub.cmd
LICENSE
README.en.md
README.md
THIRD_PARTY_NOTICES.md
WINDOWS-ACCEPTANCE.md
adapters/codex/README.md
adapters/codex/agenthub.json
adapters/codex/native-windows.mjs
adapters/codex/isolated-test.py
adapters/codex/mcp.mjs
adapters/codex/official-check.py
adapters/codex/queue-service.mjs
adapters/codex/receiver-core.mjs
adapters/codex/receiver.mjs
adapters/codex/test.mjs
adapters/common.mjs
adapters/plugin.mjs
adapters/mcp-server.mjs
adapters/resource-tools.mjs
adapters/resources.test.mjs
adapters/antigravity/hook.mjs
adapters/antigravity/tickets.mjs
adapters/antigravity/mcp.mjs
adapters/antigravity/isolated-test.mjs
adapters/antigravity/README.md
adapters/antigravity/agenthub.json
adapters/antigravity/desktop.json
adapters/antigravity/build-plugin.mjs
adapters/antigravity/receiver.mjs
adapters/antigravity/sidecar.mjs
adapters/generic/mcp.mjs
adapters/generic/README.md
adapters/generic/agenthub.json
adapters/discovery.test.mjs
adapters/dsh/README.md
adapters/dsh/agenthub.json
adapters/dsh/cordis.patch.yml
adapters/dsh/driver.mjs
adapters/dsh/discovery.mjs
adapters/dsh/index.js
adapters/dsh/package.json
adapters/dsh/test/driver.test.mjs
adapters/dsh/test/desktop-registration.cjs
adapters/dsh/test/native-kernel.mjs
agenthub/__init__.py
agenthub/admin.py
agenthub/console.py
agenthub/core.py
agenthub/gateway.py
agenthub/hub.ico
agenthub/installer.py
agenthub/plugins.py
agenthub/supervisor.py
agenthub/winprocess.py
agenthub/wintray.py
agenthub/resources.py
agenthub/server.py
agenthub/store.py
agenthub/web/index.html
agenthub/web/ui.css
agenthub/web/ui.js
agenthub/web/resources.js
agenthub/web/resources.css
docs/MIGRATION.md
docs/PLUGINS.md
docs/PLUGIN-SUPERVISOR.md
docs/plugins.png
docs/temporary.png
docs/ACCEPTANCE-0.3.md
docs/ANTIGRAVITY.md
docs/PROTOCOL.md
docs/REGISTRATION.md
docs/DSH-DISCOVERY.md
docs/DSH-LIST.md
docs/address-book.png
docs/resources.png
docs/RESOURCES.md
docs/ACCEPTANCE-0.2.md
evidence/python-final.txt
evidence/node-win.txt
evidence/dsh-win.txt
evidence/native-win.txt
evidence/migration-match.json
evidence/migration-blocked.json
evidence/registration-desktop.txt
evidence/registration-kernel.txt
evidence/registration-native.txt
evidence/registration-node.txt
evidence/registration-python.txt
evidence/registration-ui.txt
evidence/enumeration-python.txt
evidence/enumeration-node.txt
evidence/enumeration-desktop.txt
evidence/enumeration-native.txt
evidence/enumeration-ui.txt
evidence/list-before.txt
evidence/list-desktop.txt
evidence/list-kernel.txt
evidence/list-native.txt
evidence/list-node.txt
evidence/standalone-smoke.txt
evidence/v020-antigravity.txt
evidence/v020-desktop.txt
evidence/v020-native.txt
evidence/v020-node.txt
evidence/v020-python.txt
evidence/v020-ui.txt
evidence/v030.txt
examples/migration-blocked.json
examples/migration-match.json
tests/e2e_helpers.py
tests/console-ui.cjs
tests/test_console.py
tests/test_core.py
tests/test_end_to_end.py
tests/test_gateway.py
tests/test_migration.py
tests/test_resources.py
tests/test_temporary.py
tests/test_plugins.py
tests/test_plugin_supervisor.py
tests/standalone_smoke.py
windows/AgentHub.cmd
windows/Install.cmd
windows/Preview.cmd
windows/WINDOWS.md
windows/receive.mjs
tools/windows_bundle.py
tools/migration.py
tools/package.py""".splitlines()
BASE=Path(__file__).resolve().parent.parent
PREFIX='AgentHub-v0.3.0/'
def sha(data):return hashlib.sha256(data).hexdigest()
def build_dsh(output,data):
    manifest = json.loads(data['adapters/dsh/package.json'])
    paths = ['package.json', *manifest['files']]
    assert manifest['version']=='0.3.0' and len(set(paths))==len(paths)
    shared = {'common.mjs':'adapters/common.mjs', 'resource-tools.mjs':'adapters/resource-tools.mjs',
              'LICENSE':'LICENSE', 'THIRD_PARTY_NOTICES.md':'THIRD_PARTY_NOTICES.md'}
    files = {'package/'+p:data[shared.get(p,'adapters/dsh/'+p)] for p in paths}
    with output.open('xb') as dest, gzip.GzipFile(fileobj=dest,mode='wb',filename='',mtime=0) as gz:
        with tarfile.open(fileobj=gz,mode='w') as t:
            for name,value in files.items():
                meta=tarfile.TarInfo(name)
                meta.size=len(value)
                t.addfile(meta,io.BytesIO(value))
    with tarfile.open(output,'r:gz') as t:
        assert t.getnames()==list(files)
        for name,value in files.items():
            assert t.extractfile(name).read()==value
    print(f'{len(files)} verified DSH plugin entries; {output.stat().st_size} bytes; sha256 {sha(output.read_bytes())}')

def build(output, dsh=None):
    data={}
    for name in FILES:
        src=BASE/name
        if src.is_symlink() or not src.is_file() or not src.resolve().is_relative_to(BASE):
            raise ValueError('Missing/invalid release entry: '+name)
        data[name]=src.read_bytes()
    data['SHA256SUMS.txt']=''.join(sha(v)+'  '+k+'\n' for k,v in sorted(data.items())).encode()
    with zipfile.ZipFile(output,'x',zipfile.ZIP_DEFLATED,compresslevel=9) as z:
        for name,value in sorted(data.items()):
            f=zipfile.ZipInfo(PREFIX+name,(2026,12,29,0,0,0))
            f.create_system=3;f.external_attr=0o100644<<16;f.compress_type=zipfile.ZIP_DEFLATED
            z.writestr(f,value,compress_type=zipfile.ZIP_DEFLATED,compresslevel=9)
    with zipfile.ZipFile(output) as z:
        assert z.testzip() is None
        assert set(z.namelist())=={PREFIX+k for k in data}
        for k,v in data.items():
            assert z.read(PREFIX+k)==v
    print(f'{len(data)} verified entries; {output.stat().st_size} bytes; sha256 {sha(output.read_bytes())}')
    if dsh: build_dsh(dsh,data)
if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('output',type=Path)
    p.add_argument('--dsh',type=Path,help='also build a standalone DSH plugin tgz')
    args=p.parse_args()
    build(args.output,args.dsh)

