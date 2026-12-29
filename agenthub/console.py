"""Optional local operator address book. Start only on the trusted user's machine."""
import argparse
import contextlib
import hmac
import json
import secrets
import sqlite3
import sys
import tempfile
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import gateway, store as st
from . import resources, plugins

ASSETS = Path(__file__).parent / "web"
ROUTES = {"/": ("index.html", "text/html"), "/ui.js": ("ui.js", "text/javascript"),
          "/resources.js": ("resources.js", "text/javascript"),
          "/resources.css": ("resources.css", "text/css"),
          "/ui.css": ("ui.css", "text/css")}
TTL = 180
DISCOVERY_GATEWAY_TIMEOUT = 16
DISCOVERY_ERRORS = {
    "DISCOVERY_TIMEOUT": 504,
    "DRIVER_UNAVAILABLE": 503,
    "DRIVER_CHANGED": 409,
    "DISCOVERY_UNSUPPORTED": 501,
    "DISCOVERY_UNAVAILABLE": 503,
    "INVALID_DISCOVERY": 502,
}


def only(obj, *fields):
    st.need(type(obj) is dict and set(obj) == set(fields), "INVALID")


label = st.registration_label


class AddressBook:
    """The browser cannot provide a gateway URL, bearer, or unverified native ID."""
    def __init__(self, root, files=(), demo=False, runtime=None):
        self.root = Path(root).resolve()
        self.runtime = runtime
        self.key = secrets.token_bytes(32)
        self.targets = {}
        self.demo = demo
        with self.database() as db:
            for file in files:
                cfg = json.loads(Path(file).read_text(encoding="utf-8"))
                ident, port = cfg.get("instance_id"), cfg.get("listen_port")
                token = cfg.get("instance_token")
                st.need(isinstance(ident, str) and ident not in self.targets
                        and type(port) is int and 1024 <= port <= 65535 and isinstance(token, str)
                        and self.owns(db, ident, token), "WRONG_GATEWAY")
                self.targets[ident] = (port, token)

    @staticmethod
    def owns(db, ident, token):
        digest = st.scalar(db, "SELECT credential FROM instances WHERE id=?", (ident,))
        return bool(digest and hmac.compare_digest(st.digest(token), digest))

    @contextlib.contextmanager
    def database(self):
        try:
            credential = json.loads((self.root / "admin.json").read_text(encoding="utf-8"))["credential"]
        except (OSError, ValueError, KeyError, TypeError):
            raise st.Fault("ADMIN_UNAVAILABLE", status=403) from None
        with contextlib.closing(st.connection(self.root)) as db, st.transaction(db):
            st.need(isinstance(credential, str) and
                    hmac.compare_digest(st.digest(credential), st.meta(db, "admin_digest")),
                    "ADMIN_UNAVAILABLE", status=403)
            yield db

    def directory(self):
        with self.database() as db:
            instances = []
            now = time.time()
            for row in db.execute("SELECT id,name,prefix,driver FROM instances ORDER BY name,id"):
                ident = row["id"]
                plugin=plugins.get(db,ident)
                instances.append(dict(id=ident, name=row["name"], prefix=row["prefix"],
                                      plugin=plugin,
                                      can_discover=(self.demo or ident in self.targets) and plugins.allows(plugin,'discovery'),
                                      driver_recent=0 <= now-row["driver"] < st.num(db, "driver_ttl")))
            sessions = [dict(r) for r in db.execute(
                "SELECT uid,short,instance,native,display,workspace,state FROM sessions ORDER BY display,short")]
            grants = [list(r) for r in db.execute("SELECT source,target FROM grants ORDER BY source,target")]
            return dict(instances=instances, sessions=sessions, grants=grants, demo=self.demo,
                        version=st.num(db, "version"), runtime=self.runtime() if self.runtime else None)

    def fetch(self, instance, *, fresh=True):
        """No network I/O inside a SQLite transaction. Discovery is strictly on demand."""
        st.need(type(fresh) is bool, "INVALID")
        with self.database() as db:
            plugins.require(plugins.get(db,instance),'discovery')
        if self.demo:
            with self.database() as db:
                prefix = st.scalar(db, "SELECT prefix FROM instances WHERE id=?", (instance,))
                st.need(prefix, "UNKNOWN_INSTANCE")
            return {"sessions": [dict(native=f"demo-{prefix}-{i:08d}", display=name, workspace=work)
                                 for i,(name,work) in enumerate(DEMO_ROWS,1)], "truncated":False}
        st.need(instance in self.targets, "NO_GATEWAY", status=409)
        port, token = self.targets[instance]
        with self.database() as db:
            st.need(self.owns(db, instance, token), "WRONG_GATEWAY", status=403)
        try:
            result = gateway.request_discovery(
                gateway.http_json, f"http://127.0.0.1:{port}/operator/discover",
                gateway.discovery_token(token), fresh=fresh, timeout=DISCOVERY_GATEWAY_TIMEOUT)
        except (gateway.TransportTimeout, TimeoutError):
            raise st.Fault("DISCOVERY_TIMEOUT", status=504) from None
        except gateway.TransportError:
            raise st.Fault("GATEWAY_UNAVAILABLE", status=503) from None
        except gateway.RPCError as exc:
            code = exc.code if exc.code in DISCOVERY_ERRORS else "DISCOVERY_FAILED"
            raise st.Fault(code, status=DISCOVERY_ERRORS.get(code,503)) from None
        only(result, "sessions", "truncated")
        rows = result["sessions"]
        st.need(type(rows) is list and len(rows) <= 100 and type(result["truncated"]) is bool, "BAD_DIRECTORY")
        seen = set()
        for row in rows:
            only(row, "native", "display", "workspace")
            native = st.textfield(row["native"], "native", 256)
            st.need(native not in seen and native.isprintable(), "BAD_DIRECTORY")
            seen.add(native)
            st.textfield(row["display"], "display", 512, True)
            st.textfield(row["workspace"], "workspace", 1500, True)
        return result

    def sign(self, instance, row, expires):
        return hmac.digest(self.key, st.dump([instance,row,expires]).encode(), "sha256").hex()

    def discover(self, instance, *, fresh=True):
        result = self.fetch(instance, fresh=fresh)
        expires = int(time.time()) + TTL
        with self.database() as db:
            known = {r["native"] for r in db.execute("SELECT native FROM sessions WHERE instance=?", (instance,))}
        return {"sessions": [dict(r, ticket=self.sign(instance, r, expires))
                             for r in result["sessions"] if r["native"] not in known],
                "truncated": result["truncated"], "expires": expires}

    def register(self, data):
        only(data, "instance", "native", "name", "expires", "ticket")
        instance = st.textfield(data["instance"], "instance", 128)
        native = st.textfield(data["native"], "native", 256)
        name = label(data["name"])
        expires, ticket = data["expires"], data["ticket"]
        st.need(type(expires) is int and time.time() < expires <= time.time()+TTL
                and type(ticket) is str and ticket.isascii() and len(ticket)==64, "STALE_SELECTION", status=409)
        # Check again against the actual driver. Renames, moves and lost sessions
        # require a new choice. No discovery records are stored in the hub.
        rows = self.fetch(instance, fresh=True)["sessions"]
        row = next((r for r in rows if r["native"] == native), None)
        st.need(row and hmac.compare_digest(ticket, self.sign(instance, row, expires)),
                "STALE_SELECTION", status=409)
        with self.database() as db:
            st.need(time.time() < expires, "STALE_SELECTION", status=409)
            plugins.require(plugins.get(db,instance),'discovery')
            st.need(not st.scalar(db, "SELECT 1 FROM sessions WHERE instance=? AND native=?",
                                  (instance,native)), "ALREADY_REGISTERED", status=409)
            return st.register(db,instance,dict(native=native,display=name,workspace=row["workspace"]),time.time())

    def change(self, op, data):
        with self.database() as db:
            st.need(type(data.get("version")) is int and data["version"] == st.num(db,"version"),
                    "STALE_DIRECTORY", status=409)
            uid = st.textfield(data.get("uid"), "uid", 128)
            s = db.execute("SELECT * FROM sessions WHERE uid=?",(uid,)).fetchone()
            st.need(s and s["state"]!='retired', "STALE_DIRECTORY", status=409)
            now = time.time()
            if op == "rename":
                only(data,"uid","version","name")
                name = label(data["name"])
                st.register(db,s["instance"],dict(native=s["native"],display=name,workspace=s["workspace"]),now)
                st.event(db,now,"session",uid,"operator_rename")
            elif op == "state":
                only(data,"uid","version","state","confirm")
                state = data["state"]
                st.need(state in ("active","archived","retired"),"INVALID")
                st.need(state != "retired" or data["confirm"] == s["short"],"CONFIRM_REQUIRED")
                st.lifecycle(db,uid,state,now)
                st.event(db,now,"session",uid,state)
            elif op == "pair":
                only(data,"uid","version","other","outgoing","incoming")
                other = st.textfield(data["other"],"other",128)
                st.need(uid != other and s["state"] == 'active' and
                        st.scalar(db,"SELECT state FROM sessions WHERE uid=?",(other,))=='active', "BAD_UID")
                for src,dst,on in [(uid,other,data["outgoing"]), (other,uid,data["incoming"])]:
                    st.need(type(on) is bool, "INVALID")
                    if st.active_pair(db,src,dst) != on:
                        st.grant(db,src,dst,on,now)
            else:
                raise st.Fault("INVALID")
        return {"saved": True}

    def dispatch(self, op, data):
        st.need(type(data) is dict, "INVALID")
        if op == "resource":
            with self.database() as db:
                return resources.admin(db, data, time.time())
        if op == "directory":
            only(data)
            return self.directory()
        if op == "discover":
            st.need(set(data) in ({"instance"},{"instance","fresh"}), "INVALID")
            return self.discover(st.textfield(data["instance"],"instance",128),
                                 fresh=data.get("fresh",True))
        if op == "register":
            return self.register(data)
        if op in {"rename","state","pair"}:
            return self.change(op,data)
        raise st.Fault("NOT_FOUND",status=404)


class Handler(BaseHTTPRequestHandler):
    server_version = "AgentHub"
    def log_message(self,*args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(DISCOVERY_GATEWAY_TIMEOUT + 2)

    def reply(self, code, obj, mime="application/json"):
        payload = obj if isinstance(obj,bytes) else st.dump(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type",mime+"; charset=utf-8")
        self.send_header("Content-Length",str(len(payload)))
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Referrer-Policy","no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; object-src 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(payload)

    def local(self):
        return self.headers.get_all("Host")==[self.server.host]

    def do_GET(self):
        if not self.local() or self.path not in ROUTES:
            return self.reply(404,{})
        name, mime = ROUTES[self.path]
        self.reply(200,(ASSETS/name).read_bytes(),mime)

    def do_POST(self):
        try:
            st.need(self.local() and self.path.startswith("/api/") and
                    self.headers.get_all("Origin")==["http://"+self.server.host] and
                    len(self.headers.get_all("Authorization",[]))==1 and
                    hmac.compare_digest(self.headers["Authorization"].encode(), self.server.auth),
                    "FORBIDDEN",status=403)
            size = self.headers.get("Content-Length","")
            limit = 192*1024 if self.path == '/api/resource' else 8192
            st.need(size.isascii() and size.isdigit() and len(size)<=6 and 0<int(size)<=limit and
                    len(self.headers.get_all("Content-Length",[]))==1 and not self.headers.get("Transfer-Encoding")
                    and self.headers.get_content_type()=="application/json", "INVALID")
            data = json.loads(self.rfile.read(int(size)).decode('utf-8'))
            result = self.server.book.dispatch(self.path[5:], data)
            self.reply(200,{"result": result})
        except st.Fault as e:
            self.reply(e.status,{"error":e.code})
        except (ValueError,TypeError,RecursionError):
            self.reply(400,{"error":"INVALID"})
        except (OSError,sqlite3.Error):
            self.reply(503,{"error":"UNAVAILABLE"})


def make_server(book, port=0):
    server = ThreadingHTTPServer(("127.0.0.1",port),Handler)
    server.book = book
    server.host = f"127.0.0.1:{server.server_port}"
    server.auth = ("Bearer "+secrets.token_urlsafe(32)).encode()
    return server


DEMO_ROWS = [("系统配置","示例工作区"),("架构设计","北辰计划"),("回归测试","北辰计划"),
             ("接口联调","原型验证"),("接口联调","开发沙盒"),("开发记录","工作台")]


def demo_book(root):
    st.initialize(root)
    with contextlib.closing(st.connection(root)) as db,st.transaction(db):
        now = time.time()
        members = []
        for name, prefix, rows in [("Codex Desktop","CDX",[2,3,4]),("DSH Desktop","DSH",[1,4])]:
            instance,_ = st.add_instance(db,name,prefix)
            plugins.bind_db(db,instance,plugins.builtin('codex' if prefix=='CDX' else 'dsh'))
            for i in rows:
                title, work = DEMO_ROWS[i-1]
                members.append(st.register(db,instance,dict(native=f"demo-{prefix}-{i:08d}",
                                    display=title,workspace=work),now)["uid"])
        for i,j in [(0,1),(1,0),(0,3),(2,4)]:
            st.grant(db,members[i],members[j],True,now)
        resources.seed_demo(db, members, now)
        posted=resources.agent(db,members[0],dict(action='post',name='搜索模块',
            purpose='调整搜索排序',minutes=20,request_id='demo-post'),now)
        resources.agent(db,members[1],dict(action='acquire',resource_id=posted['lease']['resource_id'],
            purpose='复核搜索结果',request_id='demo-wait'),now)
        resources.agent(db,members[2],dict(action='post',name='过期示例',
            purpose='检查接口日志',minutes=1,request_id='demo-late'),now-300)
    return AddressBook(root,demo=True)


def main():
    p=argparse.ArgumentParser(description="AgentHub 本机通讯录。关闭终端或按 Ctrl+C 退出。")
    mode=p.add_mutually_exclusive_group(required=True)
    mode.add_argument('--root',type=Path)
    mode.add_argument('--demo',action='store_true',help='在一次性目录中预览，不连接任何真实宿主')
    p.add_argument('--gateway-file',type=Path,action='append',default=[],help='每个可手动添加的实例指定一份网关配置')
    p.add_argument('--no-open',action='store_true',help='仅在本机终端打印临时管理链接')
    a=p.parse_args()
    if a.demo and a.gateway_file:
        p.error('演示模式不能连接实例')
    with contextlib.ExitStack() as stack:
        try:
            if a.demo:
                temp=stack.enter_context(tempfile.TemporaryDirectory(prefix="agenthub-demo-"))
                book=demo_book(Path(temp))
            else:
                book=AddressBook(a.root,a.gateway_file)
            server=stack.enter_context(make_server(book))
        except (st.Fault,OSError,ValueError,sqlite3.Error) as e:
            sys.exit("启动失败，请核对中枢和实例配置。"+(e.code if isinstance(e,st.Fault) else type(e).__name__))
        url="http://"+server.host+"/#"+server.auth.decode().split()[1]
        print("AgentHub 本机通讯录已启动，按 Ctrl+C 退出。请勿分享临时链接。",flush=True)
        if a.no_open or not webbrowser.open(url):
            print(url,flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__=='__main__':
    main()
