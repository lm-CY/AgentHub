"""Produce a Windows x64 offline application from verified upstream runtime archives.
No installation, client config, database, log or credentials are included.
"""
import argparse
import hashlib
import json
import re
import shutil
import urllib.request
import zipfile
from pathlib import Path

BASE=Path(__file__).resolve().parents[1]
VERSION="0.3.0"
NOTICES={
 "cpython-license.rst":(
  "https://raw.githubusercontent.com/python/cpython/v3.14.11/Doc/license.rst",
  "8a7329b25131f64b2bea284155f0824876b1af9f4a2f970e6335751d97dfa6dd"),
 "expat-COPYING.txt":(
  "https://raw.githubusercontent.com/python/cpython/v3.14.11/Modules/expat/COPYING",
  "31b15de82aa19a845156169a17a5488bf597e561b2c318d159ed583139b25e87"),
 "mpdecimal-COPYRIGHT.txt":(
  "https://raw.githubusercontent.com/python/cpython-source-deps/mpdecimal-4.0.0/COPYRIGHT.txt",
  "2713324211652ce4a60e6e21e54f9dc3004299e591b0933a352f1a89c5fb53c2"),
 "zlib-ng-LICENSE.md":(
  "https://raw.githubusercontent.com/python/cpython-source-deps/zlib-ng-2.2.5/LICENSE.md",
  "6c9f0d975b41afaa34d22f55bb8986ce69e5cb7ad327cb2b28820cd425edf5ee"),
 "openssl-LICENSE.txt":(
  "https://raw.githubusercontent.com/openssl/openssl/openssl-3.5.10/LICENSE.txt",
  "7d5450cb2d142651b8afa315b5f238efc805dad827d91ba367d8516bc9d49e7a")
}
DEPS={
 **NOTICES,
 "sqlite-dll-win-x64-3550000.zip":(
  "https://www.sqlite.org/2026/sqlite-dll-win-x64-3550000.zip",
  "7a33322371a02704554eace07eeb93d05f424533bd58ca4208c982d944e5e046"),
 "python-3.14.11-embed-amd64.zip":(
  "https://www.python.org/ftp/python/3.14.11/python-3.14.11-embed-amd64.zip",
  "52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964"),
 "node.exe":(
  "https://nodejs.org/dist/v24.22.3/win-x64/node.exe",
  "86fc4785327db5f5c7558dc6156c543b433c313e813a222e088086222ab4afa6"),
 "LICENSE":(
  "https://raw.githubusercontent.com/nodejs/node/v24.22.3/LICENSE",
  "5888dbb9a1d2b18f2c3e6c5f6af1b39de658372b402a0577b002777f14c62ace")
}
APP="""agenthub/__init__.py agenthub/admin.py agenthub/console.py agenthub/core.py
agenthub/store.py agenthub/gateway.py agenthub/server.py agenthub/resources.py agenthub/plugins.py
agenthub/supervisor.py agenthub/winprocess.py agenthub/wintray.py agenthub/installer.py agenthub/hub.ico
agenthub/web/index.html agenthub/web/ui.css agenthub/web/ui.js
agenthub/web/resources.css agenthub/web/resources.js
adapters/common.mjs adapters/mcp-server.mjs adapters/resource-tools.mjs adapters/plugin.mjs
adapters/generic/agenthub.json adapters/dsh/agenthub.json adapters/codex/agenthub.json adapters/antigravity/agenthub.json
adapters/dsh/driver.mjs adapters/dsh/discovery.mjs adapters/dsh/index.js
adapters/dsh/cordis.patch.yml adapters/dsh/package.json adapters/dsh/README.md
adapters/codex/mcp.mjs adapters/codex/queue-service.mjs adapters/codex/receiver-core.mjs
adapters/codex/receiver.mjs adapters/codex/README.md
adapters/generic/mcp.mjs adapters/generic/README.md windows/receive.mjs
adapters/antigravity/hook.mjs adapters/antigravity/mcp.mjs adapters/antigravity/tickets.mjs
adapters/antigravity/desktop.json adapters/antigravity/build-plugin.mjs
adapters/antigravity/receiver.mjs adapters/antigravity/sidecar.mjs
adapters/antigravity/README.md""".split()


def digest(file):
    h=hashlib.sha256()
    with file.open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''):h.update(chunk)
    return h.hexdigest()


def app_files():
    return APP


def copy_code(out):
    for rel in app_files():
        source=BASE/rel
        if not source.resolve().is_relative_to(BASE) or not source.is_file() or source.is_symlink():
            raise ValueError(rel)
        target=out/'app'/rel
        target.parent.mkdir(exist_ok=True,parents=True)
        shutil.copyfile(source,target)
    for f in ('common.mjs','resource-tools.mjs'):
        shutil.copyfile(out/'app/adapters'/f, out/'app/adapters/dsh'/f)
    for f in ('LICENSE','THIRD_PARTY_NOTICES.md'):
        for dest in (out, out/'app', out/'app/adapters/dsh'):
            shutil.copyfile(BASE/f, dest/f)
    for name in ('Install.cmd','AgentHub.cmd','Preview.cmd','WINDOWS.md'):
        shutil.copyfile(BASE/'windows'/name,out/name)
    guide=out/'WINDOWS.md'
    guide.write_text(guide.read_text(encoding='utf8').replace('](../','](app/'),encoding='utf8')
    for name in ('docs/RESOURCES.md','docs/PROTOCOL.md','docs/REGISTRATION.md','docs/resources.png','docs/address-book.png','README.md',
                 'README.en.md','docs/PLUGINS.md','docs/PLUGIN-SUPERVISOR.md','docs/plugins.png','docs/temporary.png',
                 'docs/ACCEPTANCE-0.2.md','docs/ACCEPTANCE-0.3.md','docs/ANTIGRAVITY.md',
                 'docs/DSH-LIST.md','docs/DSH-DISCOVERY.md','docs/MIGRATION.md','ACCEPTANCE.md','WINDOWS-ACCEPTANCE.md'):
        (out/'app/docs').mkdir(exist_ok=True)
        shutil.copyfile(BASE/name,out/'app'/name)
    for lang in ('README.md','README.en.md'):
        readme=out/'app'/lang
        readme.write_text(readme.read_text(encoding='utf8').replace('](windows/WINDOWS.md)','](../WINDOWS.md)'),encoding='utf8')
    report=out/'app/docs/ACCEPTANCE-0.2.md'
    report.write_text(report.read_text(encoding='utf8').replace('](../windows/WINDOWS.md)','](../../WINDOWS.md)'),encoding='utf8')
    for rel,link in [('docs/RESOURCES.md','../tests/test_resources.py'),
                     ('WINDOWS-ACCEPTANCE.md','adapters/codex/native-windows.mjs')]:
        f=out/'app'/rel
        f.write_text(re.sub(r'\[([^\]]+)\]\('+re.escape(link)+r'\)',r'\1（见源码包）',
                            f.read_text(encoding='utf8')),encoding='utf8')
    # Include only reviewed, synthetic validation records referenced by the documents.
    (out/'app/evidence').mkdir(exist_ok=True)
    for name in ('v030.txt','python-final.txt','node-win.txt','dsh-win.txt','native-win.txt','migration-match.json','migration-blocked.json',
                 'v020-ui.txt','v020-native.txt','v020-desktop.txt','v020-antigravity.txt','v020-python.txt','v020-node.txt','standalone-smoke.txt',
                 'registration-desktop.txt','registration-kernel.txt','registration-native.txt','registration-node.txt',
                 'registration-python.txt','registration-ui.txt','enumeration-python.txt','enumeration-node.txt',
                 'enumeration-native.txt','enumeration-desktop.txt','enumeration-ui.txt','list-before.txt',
                 'list-desktop.txt','list-kernel.txt','list-native.txt','list-node.txt'):
        shutil.copyfile(BASE/'evidence'/name,out/'app/evidence'/name)


def stage(out,cache):
    for name,(url,expected) in DEPS.items():
        file=cache/name
        if not file.exists():
            cache.mkdir(parents=True,exist_ok=True)
            with urllib.request.urlopen(url,timeout=90) as src,file.open('xb') as dst:
                shutil.copyfileobj(src,dst)
        if digest(file)!=expected:raise ValueError('Unexpected SHA-256 for '+name)
    out.mkdir(parents=True,exist_ok=False)
    runtime=out/'runtime'
    with zipfile.ZipFile(cache/'python-3.14.11-embed-amd64.zip') as z:
        z.extractall(runtime/'python')
    # Verify the newer x64 library against the publisher's SHA3-256 as well.
    sqlite=cache/'sqlite-dll-win-x64-3550000.zip'
    if hashlib.sha3_256(sqlite.read_bytes()).hexdigest()!='5f7a30b2c16df8173222e9f2d32713ee894c0b8bc71e378d5880043ed3820a14':
        raise ValueError('Bad SQLite upstream SHA3-256')
    with zipfile.ZipFile(sqlite) as z:
        (runtime/'python/sqlite3.dll').write_bytes(z.read('sqlite3.dll'))
    (runtime/'python/python314._pth').write_text("python314.zip\n.\n../../app\n",encoding='ascii')
    (runtime/'node').mkdir()
    for f in ('node.exe','LICENSE'):shutil.copyfile(cache/f,runtime/'node'/f)
    (runtime/'notices').mkdir()
    for f in NOTICES:shutil.copyfile(cache/f,runtime/'notices'/f)
    (runtime/'sources.json').write_text(json.dumps(DEPS,indent=2),encoding='utf-8')
    copy_code(out)


def seal(out,dest):
    paths=sorted(f for f in out.rglob('*') if f.is_file() and f!=out/'SHA256SUMS.txt')
    if any(f.is_symlink() or not f.resolve().is_relative_to(out.resolve())
           or f.suffix in {'.sqlite3','.sqlite','.log','.pyc'} for f in paths):
        raise ValueError('Unexpected runtime state')
    # Only package this build's explicitly staged content.
    manifest=out/'SHA256SUMS.txt'
    manifest.write_text(''.join(digest(f)+'  '+f.relative_to(out).as_posix()+'\n' for f in paths),encoding='utf8')
    prefix='AgentHub-'+VERSION+'/'
    with zipfile.ZipFile(dest,'x',compression=zipfile.ZIP_DEFLATED,compresslevel=6) as z:
        for f in [*paths,manifest]:
            z.write(f,prefix+f.relative_to(out).as_posix())
    with zipfile.ZipFile(dest) as z:
        if z.testzip() is not None:raise ValueError('ZIP CRC')
        for f in [*paths,manifest]:
            if hashlib.sha256(z.read(prefix+f.relative_to(out).as_posix())).hexdigest()!=digest(f):
                raise ValueError(f)
    print('Windows package verified',len(paths)+1,dest.stat().st_size,digest(dest))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--cache',type=Path,required=True)
    parser.add_argument('--stage',type=Path,required=True)
    parser.add_argument('--output',type=Path)
    opt=parser.parse_args()
    stage(opt.stage,opt.cache)
    if opt.output:seal(opt.stage,opt.output)
