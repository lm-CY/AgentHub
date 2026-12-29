"""Windows offline installer. Only explicit installation enables login startup."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys

from . import __version__
from .supervisor import APP,BUNDLE,DEFAULT,STATE,setup,running
from .winprocess import autostart


def verify(base):
    lines=(base/'SHA256SUMS.txt').read_text(encoding='utf-8').splitlines()
    wanted={'SHA256SUMS.txt'}
    for item in lines:
        expected,rel=item.split('  ',1)
        path=(base/rel).resolve()
        if not path.is_relative_to(base) or path.is_symlink() or rel in wanted:
            raise ValueError('Unexpected bundle path')
        with path.open('rb') as f:
            if hashlib.file_digest(f,'sha256').hexdigest()!=expected:
                raise ValueError('校验失败 '+rel)
        wanted.add(rel)
    if {p.relative_to(base).as_posix() for p in base.rglob('*') if p.is_file()}!=wanted:
        raise ValueError('请重新解压到空目录，检测到安装包外的文件。')


def install(root,login,show):
    verify(BUNDLE)
    dest=root/'releases'/__version__
    if dest.exists() or (root/STATE).exists() or (root/'hub/hub.sqlite3').exists():
        raise ValueError('检测到已有安装，请直接使用现有的启动入口，升级前先备份。')
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    if running(root):raise ValueError('已经运行')
    dest.parent.mkdir(exist_ok=True)
    shutil.copytree(BUNDLE,dest)
    verify(dest.resolve())
    setup(root)
    py=dest/'runtime/python/python.exe'
    def run(*args):
        subprocess.run([str(py),'-B','-X','utf8','-m','agenthub.supervisor',*args,
                        '--data',str(root)],cwd=dest,check=True,timeout=32)
    run('start')
    if login:run('autostart','--login','on')
    if show:run('open')
    print('安装位置',dest)
    print('DSH 插件入口',dest/'app/adapters/dsh/index.js')
    print('DSH 客户端配置',root/'dsh.client.json')


def main():
    p=argparse.ArgumentParser(description='AgentHub Windows 本机离线安装')
    p.add_argument('--data',type=Path,default=DEFAULT)
    p.add_argument('--no-open',action='store_true')
    p.add_argument('--no-login',action='store_true')
    p.add_argument('--verify',action='store_true')
    args=p.parse_args()
    if os.name!='nt':p.error('需要 Windows x64')
    if args.verify:
        verify(BUNDLE)
        print('AgentHub',__version__,'OK')
        return
    install(args.data.resolve(),not args.no_login,not args.no_open)


if __name__=='__main__':main()
