"""Isolated fake native driver and HTTP process helpers for acceptance tests."""
from __future__ import annotations
import contextlib
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def get_ports(n):
    sockets = [socket.socket() for _ in range(n)]
    try:
        for s in sockets:
            s.bind(('127.0.0.1', 0))
        return [s.getsockname()[1] for s in sockets]
    finally:
        for s in sockets:
            s.close()


def http(port, path, token, data=None, timeout=5):
    headers = {'Authorization': 'Bearer ' + token}
    if data is not None:
        headers['Content-Type'] = 'application/json'
        data = json.dumps(data).encode()
    req = urllib.request.Request(f'http://127.0.0.1:{port}{path}', headers=headers, data=data)
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return json.load(e)
        except Exception:
            return {'ok': False, 'error': f'HTTP {e.code}'}


def eventually(check, label, timeout=16):
    end = time.monotonic() + timeout
    last = None
    while time.monotonic() < end:
        try:
            last = check()
            if last:
                return last
        except (urllib.error.URLError, ConnectionError, TimeoutError):
            pass
        time.sleep(0.15)
    raise AssertionError(f'timed out: {label}; last={last!r}')


class Service:
    def __init__(self, log, module, *args):
        self.log = Path(log)
        self.command = [sys.executable, '-m', module, *map(str, args)]
        self.process = None

    def start(self):
        assert self.process is None
        with self.log.open('ab') as f:
            self.process = subprocess.Popen(self.command, stdout=f, stderr=subprocess.STDOUT)
        return self

    def stop(self):
        if self.process:
            if self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(5)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(5)
            self.process = None

    def diagnostics(self):
        return f'--- {self.log.name} ---\n{self.log.read_text(errors="replace")[-6000:]}'


def command(*args):
    result = subprocess.run([sys.executable, '-m', 'agenthub.admin', *map(str,args)], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, f'admin command {args!r} failed: {result.stdout} {result.stderr}'
    return result.stdout


class FakeDriver:
    """No Codex/DSH runtime interaction, only strict authenticated /health and /deliver.

    records = successful native deliveries. attempts includes failed/uncertain calls.
    A not_sent outcome is explicitly safe to retry, while uncertain records a mock
    receipt first and then returns ambiguous persistence. This mimics a native queue
    call whose response is lost after acceptance; it does NOT assert real native durability.
    """
    def __init__(self, port):
        self.port = port
        self.token = secrets.token_urlsafe(32)
        self.records = []
        self.attempts = []
        self.outcomes = []
        self.hold_native = {}
        self.lock = threading.RLock()
        self.server = None
        self.thread = None

    def snapshot(self):
        with self.lock:
            return list(self.records)

    def start(self):
        driver = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def answer(self, status, response):
                raw = json.dumps(response).encode()
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                try: self.wfile.write(raw)
                except (BrokenPipeError,ConnectionResetError): pass  # probe ended as process stopped
            def authenticated(self):
                if self.headers.get('Authorization') != 'Bearer ' + driver.token:
                    self.answer(401, {'ok': False, 'error': 'unauthorized'})
                    return False
                return True
            def do_GET(self):
                if not self.authenticated(): return
                if self.path != '/health': self.answer(404, {'ok': False}); return
                self.answer(200, {'ok': True, 'result': {'ready': True}})
            def do_POST(self):
                if not self.authenticated(): return
                if self.path != '/deliver': self.answer(404, {'ok': False}); return
                data = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                if not {'native', 'envelope'} <= data.keys():
                    self.answer(400, {'ok': False, 'error': 'Bad native envelope'}); return
                with driver.lock:
                    driver.attempts.append(data)
                    outcome = driver.outcomes.pop(0) if driver.outcomes else 'accepted'
                    gate = driver.hold_native.get(data['native'])
                # Deliberate target-specific blocking outside the lock enables real concurrency.
                if gate and not gate.wait(8):
                    outcome = 'not_sent'
                with driver.lock:
                    if outcome in ('accepted', 'uncertain'):
                        driver.records.append(data)
                result = {'outcome': outcome, 'method': 'fake-native-queue', 'persisted': True if outcome=='accepted' else None if outcome=='uncertain' else False, 'wake': 'requested' if outcome=='accepted' else 'unknown' if outcome=='uncertain' else 'not_requested'}
                if outcome != 'accepted': result['reason'] = 'controlled acceptance fixture: '+outcome
                self.answer(200, {'ok': True, 'result': result})
        self.server = ThreadingHTTPServer(('127.0.0.1', self.port), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self

    def stop(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(2)
            self.server = None
            self.thread = None
