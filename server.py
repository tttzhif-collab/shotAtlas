"""ShotAtlas loopback service. Cookie and custom header guard requests from unrelated browser origins."""
from ops import *
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from urllib.parse import urlsplit,unquote,parse_qs
import secrets,mimetypes,fcntl
SECRET=secrets.token_hex(32)
BASE='';PORT=0
SESSION=DATA/'session.json'
def jpeg(sha,sec):
    src=good(sha);meta=engine.probe(src)
    if not math.isfinite(sec) or not 0<=sec<=meta['duration']+.1:raise ValueError('时间点越界')
    opt=[] if meta['kind']=='image' else ['-ss',str(max(0,min(sec,meta['duration']-.06))),'-noautorotate','-display_rotation','0']
    cmd=[engine.FFMPEG,'-nostdin',*engine._GUARD,'-threads','3',*opt,'-i',src,'-an','-vf',','.join(engine._convert(meta,max(meta['width'],meta['height']))),'-frames:v','1','-q:v','2','-c:v','mjpeg','-f','image2pipe','-']
    result=engine._run(cmd,55)
    if not result:raise ValueError('原帧提取失败')
    return result
class Handler(BaseHTTPRequestHandler):
    server_version='ShotAtlas'
    def log_message(self,*a):pass
    def headers_common(self):
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('Cache-Control','no-store')
        self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; style-src 'self' 'unsafe-inline'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
    def reply(self,data,status=200,typ='application/json; charset=utf-8'):
        if not isinstance(data,bytes):data=dump(data).encode()
        self.send_response(status);self.headers_common()
        self.send_header('Content-Type',typ);self.send_header('Content-Length',str(len(data)));self.end_headers()
        if self.command!='HEAD':self.wfile.write(data)
    def file(self,path):
        if not path.is_file() or path.is_symlink():return self.reply({'error':'文件不可用'},404)
        size=path.stat().st_size;start=0;end=size-1
        rng=self.headers.get('Range','')
        if rng:
            m=re.fullmatch(r'bytes=(\d*)-(\d*)',rng)
            if not m or not any(m.groups()):return self.reply({},416)
            start=int(m[1]) if m[1] else max(0,size-int(m[2]))
            end=min(end,int(m[2])) if m[1] and m[2] else end
            if end<start:return self.reply({},416)
        self.send_response(206 if rng else 200)
        self.headers_common()
        self.send_header('Accept-Ranges','bytes')
        if rng:self.send_header('Content-Range',f'bytes {start}-{end}/{size}')
        self.send_header('Content-Length',str(end-start+1));self.send_header('Content-Type',mimetypes.guess_type(str(path))[0] or 'application/octet-stream')
        self.end_headers()
        if self.command=='HEAD':return
        with path.open('rb') as inp:
            inp.seek(start)
            while start<=end:
                chunk=inp.read(min(256*1024,end-start+1))
                if not chunk:break
                self.wfile.write(chunk);start+=len(chunk)
    def allowed(self):
        return self.headers.get('Host')==f'127.0.0.1:{PORT}' and self.headers.get('Origin',BASE)==BASE
    def authenticated(self):
        cookie=self.headers.get('Cookie','')
        return any(secrets.compare_digest(part.strip().encode(),('atlas'+str(PORT)+'='+SECRET).encode()) for part in cookie.split(';')) or secrets.compare_digest(self.headers.get('Authorization','').encode(),('Bearer '+SECRET).encode())
    def handle_route(self):
        url=urlsplit(self.path);path=unquote(url.path)
        if not self.allowed():return self.reply({'error':'请求来源无效'},403)
        if self.command!='POST':
            if path=='/health':return self.reply({'ok':True})
            if secrets.compare_digest(path.encode(),('/open/'+SECRET).encode()):
                self.send_response(303);self.headers_common();self.send_header('Set-Cookie',f'atlas{PORT}={SECRET}; Path=/; HttpOnly; SameSite=Strict')
                self.send_header('Location','/');self.send_header('Content-Length','0');self.end_headers();return
        if not self.authenticated():return self.reply({'error':'会话已过期，请重新打开 shotAtlas'},403)
        if self.command=='POST':
            if self.headers.get('X-ShotAtlas')!='1' or self.headers.get_content_type()!='application/json' or not path.startswith('/api/'):return self.reply({'error':'请求无效'},403)
            n=int(self.headers.get('Content-Length',0))
            if n>28*1024*1024 or n<=0:return self.reply({'error':'请求过大或为空'},413)
            obj=json.loads(self.rfile.read(n))
            if not isinstance(obj,dict):raise ValueError('请求应为一个对象')
            if path=='/api/ingest':
                if self.headers.get('Authorization') or self.headers.get('Origin')!=BASE:
                    return self.reply({'error':'请在本机窗口管理导入任务'},403)
                import ingest_preview
                action=obj.get('action')
                if action=='configure':return self.reply(ingest_preview.configure(obj.get('mode')))
                if action=='playback':return self.reply(ingest_preview.playback(obj.get('playing')))
                if action=='prioritize':return self.reply(ingest_preview.prioritize(obj.get('path')))
                raise ValueError('不支持的队列操作')
            if path=='/api/storage':
                if self.headers.get('Authorization') or self.headers.get('Origin')!=BASE:
                    return self.reply({'error':'请从 shotAtlas 本机窗口管理储存'},403)
                import storage_manager
                return self.reply(storage_manager.handle(obj))
            if path=='/api/studio':
                import studio
                return self.reply(studio.handle(obj,browser=not self.headers.get('Authorization') and self.headers.get('Origin')==BASE))
            return self.reply(dispatch(path[5:],obj))
        pcm=re.fullmatch(r'/studio/pcm/([a-f0-9]{64})/([0-9]{1,5})[.]pcm',path)
        if pcm:
            import studio_pcm
            return self.reply(studio_pcm.read(pcm[1],int(pcm[2])),200,'application/octet-stream')
        incoming=re.fullmatch('/incoming/([a-f0-9]{32})[.]jpg',path)
        if incoming:
            import ingest_preview
            image=ingest_preview.cover(incoming[1])
            return self.reply(image,200,'image/jpeg') if image else self.reply({},404)
        if path.startswith('/studio/cache/'):
            import studio
            return self.file(studio.media_file(path[14:]))
        if path in ('/','/storage_panel.js','/storage_panel.css','/models_panel.js','/models_panel.css','/app.js','/ui.css','/fresh.css','/theme.js','/studio.js','/studio.css','/studio_timeline.js','/studio_timeline.css','/studio_player.js','/studio_audio.js','/studio_live.js','/voice_panel.js','/voice_panel.css','/studio_looks.css','/studio_looks.js','/studio_tools.js','/studio_tools.css'):return self.file(ROOT/'web'/(path[1:] or 'index.html'))
        if path in ('/favicon.ico','/shotAtlas-Icon-Orange.png'):return self.file(ROOT/'web'/'shotAtlas-Icon-Orange.png')
        if path=='/shotAtlas-Logo-Orange.png':return self.file(ROOT/'web'/'shotAtlas-Logo-Orange.png')
        m=re.fullmatch('/media/([a-f0-9]{64})/([a-zA-Z0-9_.-]+[.]jpg|proxy[.]mp4)',path)
        if m:
            s,name=m.groups()
            if not one('select 1 from originals where sha=?',(s,)):return self.reply({},404)
            return self.file(local(s)/name)
        if re.fullmatch('/references/[a-f0-9]{32}[.]jpg',path):return self.file(REF/Path(path).name)
        if re.fullmatch('/frame/[a-f0-9]{64}',path):
            return self.reply(jpeg(path[7:],float(parse_qs(url.query).get('t',[0])[0])),200,'image/jpeg')
        return self.reply({},404)
    def do_GET(self):
        try:self.handle_route()
        except (BrokenPipeError,ConnectionResetError):pass
        except Exception as e:
            if not isinstance(e,(ValueError,KeyError)):logging.exception('处理失败')
            with contextlib.suppress(BrokenPipeError,ConnectionResetError):self.reply({'error':str(e)[:550]},400)
    do_HEAD=do_GET
    do_POST=do_GET

def run():
    global PORT,BASE
    os.umask(0o077);DATA.mkdir(exist_ok=True,parents=True)
    file=(DATA/'instance.lock').open('a')
    try:fcntl.flock(file,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError:return
    logging.basicConfig(filename=DATA/'server.log',level=logging.INFO,format='%(asctime)s %(message)s')
    init()
    pref('deep',0)
    http=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    http.timeout=.5
    PORT=http.server_address[1];BASE=f'http://127.0.0.1:{PORT}'
    def shutdown(*_):
        import ops
        STOP.set()
        import action_worker
        action_worker.stop()
        if ops.CURRENT is not None:
            with contextlib.suppress(OSError):ops.CURRENT.terminate()
    signal.signal(signal.SIGTERM,shutdown);signal.signal(signal.SIGINT,shutdown)
    tmp=DATA/'session.tmp'
    tmp.write_text(dump(dict(pid=os.getpid(),port=PORT,token=SECRET)));tmp.chmod(0o600);tmp.replace(SESSION)
    if '--read-only-queue' not in sys.argv:
        threading.Thread(target=task_loop,daemon=True,name='index').start()
        import storage_manager
        storage_manager.restore_visits()
        storage_manager.schedule()
        threading.Thread(target=storage_manager.background,daemon=True,name='preview-eviction').start()
    try:
        while not STOP.is_set():http.handle_request()
    finally:
        http.server_close()
        if '--read-only-queue' not in sys.argv:storage_manager.save_visits()
        with contextlib.suppress(FileNotFoundError):SESSION.unlink()
if __name__=='__main__':run()
