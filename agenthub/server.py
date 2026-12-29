"""Loopback instance service. All administration is local CLI-only."""
import argparse, json, os, socket, sqlite3, sys, time
from . import resources
from . import __version__
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
from .store import Fault, connection, need
from .core import dispatch

MAX_REQUEST=64*1024
class Server(ThreadingHTTPServer):
    daemon_threads=True
    timer_db=None
    def service_actions(self):
        if self.timer_db is not None:
            try: resources.tick(self.timer_db,time.time())
            except sqlite3.Error:
                # The next service tick or authenticated transaction retries.
                sys.stderr.write("AgentHub resource sweep deferred.\n")
    def handle_error(self,request,client_address):
        # Never emit request headers, bearer, bodies, or native outputs.
        sys.stderr.write("AgentHub connection closed without response.\n")
class Handler(BaseHTTPRequestHandler):
    server_version='AgentHub/'+__version__
    sys_version=''
    def log_message(self,*args): pass
    def setup(self):
        super().setup()
        self.connection.settimeout(10)
    def reply(self,code,data):
        encoded=json.dumps(data,ensure_ascii=True,separators=(',',':')).encode()
        self.send_response(code)
        self.send_header('Content-Type','application/json; charset=utf-8')
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Content-Length',str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)
    def local(self):
        host=self.headers.get('Host','').lower()
        return host in (f'127.0.0.1:{self.server.server_port}',f'localhost:{self.server.server_port}') and not self.headers.get('Origin')
    def do_GET(self):
        if not self.local() or self.path!='/health':
            return self.reply(404,{'ok':False,'error':'NOT_FOUND'})
        try:
            with closing(connection(self.server.root)) as db:
                db.execute("SELECT 1 FROM instances LIMIT 1").fetchone()
        except (Fault,sqlite3.Error,OSError):
            return self.reply(503,{'ok':False,'error':'DATABASE_BUSY_OR_UNAVAILABLE'})
        self.reply(200,{'ok':True,'protocol':1})
    def do_POST(self):
        try:
            need(self.local() and self.path=='/rpc','NOT_FOUND',status=404)
            auth=self.headers.get('Authorization','')
            need(auth.startswith('Bearer ') and 8<len(auth)<=207,'UNAUTHORIZED',status=401)
            need(self.headers.get_content_type()=='application/json','CONTENT_TYPE',status=415)
            raw=self.headers.get('Content-Length','')
            need(raw.isascii() and raw.isdecimal() and len(raw)<8 and 0<int(raw)<=MAX_REQUEST,
                 'BAD_LENGTH',status=413)
            need('Transfer-Encoding' not in self.headers,'BAD_LENGTH')
            try: obj=json.loads(self.rfile.read(int(raw)).decode('utf-8'))
            except (ValueError,UnicodeError,RecursionError): raise Fault('INVALID_JSON')
            need(type(obj) is dict and set(obj)=={'op','args'},'INVALID','Expected op and args')
            with closing(connection(self.server.root)) as db:
                result=dispatch(db,auth[7:],obj.get('op'),obj.get('args'))
            self.reply(200,{'ok':True,'result':result})
        except Fault as e: self.reply(e.status,{'ok':False,'error':e.code,'message':e.message})
        except sqlite3.Error: self.reply(503,{'ok':False,'error':'DATABASE_BUSY_OR_UNAVAILABLE'})
        except (OSError,TimeoutError): pass
        except Exception:
            self.reply(500,{'ok':False,'error':'INTERNAL_ERROR'})
def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root',required=True);p.add_argument('--port',type=int,default=38585)
    a=p.parse_args()
    # Keep WAL attached until shutdown. Closing the last handle per RPC
    # repeatedly deletes/recreates the WAL and shared files on Windows.
    # This idle handle never holds a transaction and is not shared by threads.
    with closing(connection(a.root)) as keeper:
        keeper.execute('SELECT 1 FROM instances LIMIT 1').fetchall()
        keeper.execute('PRAGMA busy_timeout=50')
        with Server(('127.0.0.1',a.port),Handler) as s:
            s.root=a.root
            s.timer_db=keeper
            print(f'AgentHub listening on http://127.0.0.1:{s.server_port}',flush=True)
            try:s.serve_forever()
            except KeyboardInterrupt: pass
if __name__=='__main__': main()

