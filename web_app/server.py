"""Local HTTP and WebSocket server for the bidirectional interpreter."""

import argparse
import asyncio
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import sys
import threading
from urllib.parse import quote, urlsplit
import webbrowser

import websockets
from web_app.live_translate import ENDPOINT

ROOT = Path(__file__).resolve().parents[1]
WEB = Path(__file__).with_name('web')
REMOTE_CONNECT = websockets.connect


def save(path,value):
    temporary=path.with_suffix('.part')
    temporary.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8')
    temporary.replace(path)

def safe_error(error,key):
    text=str(error)
    if key:
        text=text.replace(key,'[redacted]').replace(quote(key,safe=''),'[redacted]')
    text=re.sub(r'([?&]key=)[^\s"\'&]+',r'\1[redacted]',text)
    return (type(error).__name__+': '+text)[:500]

class Page(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def do_GET(self):
        path=urlsplit(self.path).path
        if path=='/config.json':
            body=json.dumps({'websocket_url':self.server.websocket_url,'model':self.server.runtime.model,
                'key_available':bool(self.server.runtime.api_key)},ensure_ascii=False).encode()
            mime='application/json'
        else:
            files={'/audio-worklet.js':('audio-worklet.js','text/javascript')}
            if path not in files:self.send_error(404);return
            name,mime=files[path];body=(WEB/name).read_bytes()
        self.send_response(200);self.send_header('Content-Type',mime+'; charset=utf-8')
        self.send_header('Content-Length',str(len(body)));self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff');self.end_headers();self.wfile.write(body)


async def run(args, session, page_class):
    http=ThreadingHTTPServer(('127.0.0.1',args.port),page_class);http.runtime=args
    port=http.server_port;origins=[f'http://127.0.0.1:{port}',f'http://localhost:{port}']
    try:
        async with websockets.serve(partial(session,args=args),'127.0.0.1',0,origins=origins,max_size=128*1024,compression=None) as ws:
            http.websocket_url=f'ws://127.0.0.1:{ws.sockets[0].getsockname()[1]}'
            threading.Thread(target=http.serve_forever,daemon=True).start()
            url=f'http://127.0.0.1:{port}/';print('Open:',url,flush=True)
            print(f'Model: {args.model}. Translate drafts first, Flash revises later.', flush=True)
            if not args.no_browser:webbrowser.open(url)
            try:await asyncio.Future()
            finally:http.shutdown()
    finally:http.server_close()


def main(session, page_class, *, model):
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    parser = argparse.ArgumentParser(description='실시간 한국어–러시아어 양방향 자막 통역')
    parser.add_argument('--port', type=int, default=0)
    parser.add_argument('--no-browser', action='store_true')
    parser.add_argument('--model', choices=[model], default=model)
    parser.add_argument('--max-minutes', type=float, default=30)
    parser.add_argument('--output-dir', type=Path, default=ROOT/'browser_sessions_bidirectional')
    parser.add_argument('--check-only', action='store_true')
    args = parser.parse_args()
    if not 0 <= args.port <= 65535 or not 0 < args.max_minutes <= 120:
        parser.error('Invalid port or input duration limit')
    args.api_key = os.environ.get('GEMINI_API_KEY') or os.environ.get('GOOGLE_API_KEY') or ''
    for name in ('index.html', 'app.js', 'style.css', 'captions.css', 'audio-worklet.js'):
        if not (WEB/name).is_file():
            raise SystemExit('Missing browser asset: ' + name)
    if args.check_only:
        print('Ready: bidirectional browser UI and runtime dependencies.')
        return
    try:
        asyncio.run(run(args, session, page_class))
    except KeyboardInterrupt:
        print('\nStopped.', flush=True)
