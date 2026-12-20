"""Single-flight voice synthesis in the local ShotAtlas editor.

No server is spawned, no credential is persisted. Remote/sidecar requests must
first be inspected by the UI, then explicitly approved once, with the same
parameters. A caller can only refer to a registered sound by SHA-based asset ID.
"""
import hashlib
import http.client
import ipaddress
import json
import math
from pathlib import Path
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import wave

import studio
import engine

_SAY = '/usr/bin/say'
_DEST = {'eleven': 'api.elevenlabs.io', 'mini': 'api.minimax.cn',
         'mini-intl': 'api.minimax.io', 'vs': '127.0.0.1:3900'}
_TITLES = {'mac': '个人试听-Mac', 'vs': 'VoiceStudio', 'hosted':'VoiceStudio-云端', 'eleven': 'ElevenLabs',
           'mini': 'MiniMax', 'mini-intl': 'MiniMax'}
_PITCH = {'auto': 1, 'happy': 1.06, 'sad': .93, 'angry': 1.025, 'surprised': 1.10, 'calm': .975}
_ID = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,255}')
_BUSY = threading.Lock()
_PENDING = {}
_INDEX_LOCK = threading.Lock()
_MAX_JOB_SECONDS = 600


def _domain(url):
    """Accept an ASCII TLS origin, with no paths, ports or credentials."""
    m=re.fullmatch(r'https://([a-z0-9.-]{3,253})/?',url.strip().lower())
    if not m:
        raise ValueError('请填写 https:// 开头的独立公网域名，不含端口、路径或参数')
    host=m[1]
    labels=host.split('.')
    if (len(labels)<2 or not re.fullmatch(r'[a-z]{2,63}',labels[-1]) or
            labels[-1] in {'localhost','local','internal','arpa','home','test','invalid','example','lan'} or
            not all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?',x) for x in labels)):
        raise ValueError('请使用完整的公网域名')
    return host


def _public_endpoint(host):
    # Validate all answers before connecting to one numeric IP. Never resolve
    # the name again in the connect step. TLS, SNI and Host use the domain.
    try:
        addresses=socket.getaddrinfo(host+'.',443,type=socket.SOCK_STREAM)
    except OSError:
        raise ValueError('无法解析 VoiceStudio 云端地址') from None
    for family,_,_,_,addr in addresses:
        ip=ipaddress.ip_address(addr[0])
        if (family not in (socket.AF_INET,socket.AF_INET6) or not ip.is_global or
                ip.is_multicast or ip.is_loopback or ip.is_link_local or ip.is_reserved or
                (ip.version==6 and (ip.ipv4_mapped or ip.sixtofour or ip.teredo or
                 ip in ipaddress.ip_network('64:ff9b::/96')))):
            raise ValueError('VoiceStudio 云端需解析到公网 IP，不允许局域网或回环地址')
    if not addresses:
        raise ValueError('未找到可用公网 IP')
    return addresses[0]


class _Hosted:
    def __init__(self,host,key):
        self.host=host
        self.addr=_public_endpoint(host)
        self.key=key

    def connect(self,context):
        family,kind,proto,_,addr=self.addr
        conn=http.client.HTTPSConnection(self.host,443,timeout=12,context=context)
        sock=socket.socket(family,kind,proto)
        try:
            sock.settimeout(12)
            sock.connect(addr)
            conn.sock=context.wrap_socket(sock,server_hostname=self.host)
        finally:
            sock.close()
        return conn


def _voices():
    result = subprocess.run([_SAY, '-v', '?'], timeout=10, capture_output=True)
    voices = []
    for line in result.stdout.decode(errors='replace').splitlines():
        m = re.fullmatch(r'(.+?)\s+([a-z]{2,3}_[A-Za-z]{2,})\s+#.*', line)
        if m:
            name, locale = m.groups()
            voices.append(dict(id=name, name=name+' · '+locale.replace('_', '-'), locale=locale))
    return sorted(voices, key=lambda v:(v['id'] not in ('Tingting', 'Samantha'),
                                         not v['locale'].startswith(('zh_', 'en_')), v['id']))


def _registry(asset, verify=False):
    if not isinstance(asset, str) or not re.fullmatch(r'audio-[a-f0-9]{64}', asset):
        raise ValueError('请先在音频面板导入一条授权录音')
    doc = studio.SOUNDS/(asset[6:]+'.json')
    try:
        if not doc.is_file() or doc.is_symlink():
            raise OSError
        r = studio.read(doc)
        p = Path(r['path'])
        if (r['id'] != asset or r['sha'] != asset[6:] or not p.is_file() or p.is_symlink()
                or p.suffix.lower() not in engine.AUDIO or p.resolve() != p or
                p.is_relative_to(studio.DATA) or studio.ident(p) != r['stamp'] or
                (verify and studio.sha256(p) != r['sha'])):
            raise OSError
        return dict(id=asset, name=p.name, duration=studio.num(r['duration'], .01, 21600),
                    preview='/studio/cache/'+asset[6:]+'.m4a', path=p, stamp=r['stamp'])
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        raise ValueError('录音失联、已变化或来源不适合克隆，请重新导入原始录音') from None


def _list():
    items = []
    for doc in sorted(studio.SOUNDS.glob('*.json'), key=lambda f:f.name):
        try:
            rec = _registry('audio-'+doc.stem)
        except ValueError:
            continue
        if rec['duration'] >= 3:
            items.append({k:rec[k] for k in ('id','name','duration','preview')})
    saved=studio.HOME/'voice-host.json'
    url=''
    if saved.is_file() and not saved.is_symlink():
        try:
            url='https://'+_domain(studio.read(saved)['domain'])
        except (ValueError,KeyError,AttributeError,TypeError,OSError):
            pass
    return dict(voices=_voices(), sounds=items, domain=url)


def _num(v, low, high, prompt):
    if type(v) not in (int, float) or not math.isfinite(v) or not low <= v <= high:
        raise ValueError(prompt)
    return v


def _draft(d):
    provider, mode = d.get('provider'), d.get('mode')
    if provider not in _TITLES or mode not in ('tts', 'clone', 'voices'):
        raise ValueError('请选择配音服务和操作')
    if provider == 'mac' and mode != 'tts':
        raise ValueError('系统语音只支持配音试听')
    dest = _DEST.get(provider, '')
    if provider=='hosted':
        dest=_domain(d.get('domain',''))
    job = dict(provider=provider, mode=mode, destination=dest)
    if mode == 'clone':
        if d.get('rights') is not True:
            raise ValueError('仅可使用自己的声音或获得明确授权的声音')
        name = d.get('name', '').strip()
        if not re.fullmatch(r'[\w \-]{1,64}',name):
            raise ValueError('音色名请使用 1 至 64 个汉字、字母、数字、空格或短横线')
        if provider.startswith('mini') and not re.fullmatch(r'[A-Za-z][\w-]{6,62}[A-Za-z0-9]',name,re.ASCII):
            raise ValueError('MiniMax ID 需为 8 至 64 位英文、数字、短横线或下划线，以字母开头并以字母或数字结尾')
        src = _registry(d.get('asset'))
        start = _num(d.get('start'), 0, src['duration'], '起点超出录音范围')
        least = 10 if provider.startswith('mini') else 3
        length = _num(d.get('length'), least, 120, f'本次录音请选择 {least} 至 120 秒')
        if start+length > src['duration']+.001:
            raise ValueError('采样结束时间超过音频长度')
        job.update(asset=src['id'], name=name, source=src['name'], start=start, length=length)
    if mode == 'tts':
        rows = d.get('lines')
        if not isinstance(rows,list) or not 1 <= len(rows) <= 10:
            raise ValueError('请提供 1 至 10 段配音')
        local = {v['id'] for v in _voices()} if provider == 'mac' else set()
        lines = []
        for row in rows:
            text = row.get('text','').strip()
            if not (0 < len(text) <= 1200 and all(c in '\t\r\n' or c.isprintable() for c in text)):
                raise ValueError('每段需填写 1 至 1200 字可读的配音稿')
            if provider == 'mac' and ('[[' in text or ']]' in text):
                raise ValueError('系统语音不接收双层方括号指令，请移除后再试')
            voice = row.get('voice','').strip()
            if (voice not in local if provider == 'mac' else not _ID.fullmatch(voice)):
                raise ValueError('请逐段选择音色或填写有效音色 ID')
            emotion = row.get('emotion','auto')
            if emotion not in _PITCH:
                raise ValueError('未知情绪标签')
            speed = _num(row.get('speed',1), .7, 1.2, '语速需在 0.7 至 1.2 倍之间')
            lines.append(dict(text=text, voice=voice, speed=speed, emotion=emotion))
        if sum(len(r['text']) for r in lines)>3000:
            raise ValueError('一次合成上限 3000 字，请拆分稿件')
        job.update(lines=lines)
    return job


def _digest(job):
    return hashlib.sha256(json.dumps(job, sort_keys=True).encode()).digest()


def _review(job):
    if job['provider']=='mac':
        raise ValueError('系统语音无需网络授权')
    # Keep only a digest of the exact operation while the user reviews it.
    with _INDEX_LOCK:
        now = time.monotonic()
        for k in list(_PENDING):
            if _PENDING[k][0] < now or len(_PENDING)>=30:
                _PENDING.pop(k)
        ticket = secrets.token_hex(24)
        _PENDING[ticket]=(now+180,_digest(job))
    return dict(ticket=ticket, review=job)


def _authorize(d,job):
    with _INDEX_LOCK:
        expires, digest = _PENDING.pop(d.get('ticket',''), (0,b''))
    if (d.get('authorizeOnce') is not True or expires < time.monotonic() or
            not secrets.compare_digest(_digest(job),digest)):
        raise ValueError('本次授权已过期或参数有变化，请重新核对')
    if job['provider']=='vs':
        # Never forward a cloud key to a loopback process.
        return ''
    key=d.get('key','').strip()
    if not re.fullmatch(r'[\x21-\x7e]{12,2048}',key):
        raise ValueError('请提供本次请求所需的 API 密钥')
    if any(key in row['text'] for row in job.get('lines',[])):
        raise ValueError('请从配音稿中移除密钥')
    if job['provider']=='hosted':
        if key.startswith(('sk-', 'sk_', 'eyJ')):
            raise ValueError('请使用自托管服务的独立令牌，禁止使用第三方云平台密钥')
        auth=_Hosted(job['destination'],key)
        # Refuse to send even a credential if the public proxy accepts
        # unauthenticated voice requests (including a misconfigured loopback proxy).
        _send('hosted',auth,'/v2/voices?page_size=1',probe=True)
        return auth
    return key


def _multipart(field, value, audio):
    boundary = 'shotatlas'+secrets.token_hex(24)
    f = 'file' if field=='purpose' else 'files'
    head = (f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"\r\n\r\n'
            f'{value}\r\n--{boundary}\r\nContent-Disposition: form-data; name="{f}"; '
            'filename="sample.wav"\r\nContent-Type: audio/wav\r\n\r\n')
    return head.encode()+audio+f'\r\n--{boundary}--\r\n'.encode(), 'multipart/form-data; boundary='+boundary


def _send(provider, key, path, obj=None, *, audio=False, probe=False):
    # No configurable URLs, HTTP proxy, redirects, retries or upstream error text.
    method = 'GET' if obj is None else 'POST'
    headers = {}
    body = None
    if isinstance(obj,tuple):
        body,headers['Content-Type']=obj
    elif obj is not None:
        body=json.dumps(obj,ensure_ascii=False).encode()
        headers['Content-Type']='application/json'
    if provider in ('vs','hosted'):
        path='/elevenlabs'+path
    conn=None
    try:
        if provider=='vs':
            conn=http.client.HTTPConnection('127.0.0.1',3900,timeout=3)
        if provider=='eleven':
            headers['xi-api-key']=key
        elif provider=='hosted' and not probe:
            headers['Authorization']='Bearer '+key.key
        elif provider.startswith('mini'):
            headers['Authorization']='Bearer '+key
        if provider!='vs':
            context=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.load_default_certs()
            conn=(key.connect(context) if provider=='hosted' else
                  http.client.HTTPSConnection(_DEST[provider],443,timeout=18,context=context))
        if provider!='hosted':
            conn.connect()
        conn.sock.settimeout(180 if provider in ('vs','hosted') else 90)
        conn.request(method,path,body=body,headers=headers)
        with conn.getresponse() as res:
            if probe:
                if res.status not in (401,403):
                    raise ValueError('云端鉴权检查未通过。请确保未授权访问返回 401 或 403，未发送令牌和素材')
                return
            if not 200 <= res.status < 300:
                tip={401:'请检查服务密钥',403:'当前账户缺少权限',429:'服务繁忙或额度不足',
                     404:'请核对音色 ID 和服务版本',409:'请检查模型是否已安装'}.get(res.status,'请检查参数和模型状态')
                raise ValueError(f'{_TITLES[provider]} 返回 HTTP {res.status}，{tip}')
            limit=32*1024**2 if audio or path.endswith('/t2a_v2') else 4*1024**2
            if res.length is not None and res.length > limit:
                raise ValueError('服务响应超出长度上限')
            raw=res.read(limit+1)
            if not raw or len(raw)>limit:
                raise ValueError('服务响应为空或过大')
    except (OSError,http.client.HTTPException):
        if provider=='vs':
            raise ValueError('未能连接本机 VoiceStudio，请确认它已在 3900 端口运行并已装好语音模型') from None
        raise ValueError('云端连接中断，请先核对服务端用量再决定是否重试') from None
    finally:
        if conn is not None:
            conn.close()
    if audio:
        return raw
    try:
        response=json.loads(raw)
    except (ValueError,RecursionError):
        raise ValueError('语音服务响应格式异常') from None
    if not isinstance(response,dict):
        raise ValueError('语音服务响应格式异常')
    if provider.startswith('mini'):
        code=response.get('base_resp',{}).get('status_code')
        if code != 0:
            display=str(code) if type(code) is int else '未知'
            raise ValueError('MiniMax 请求失败，错误码 '+display+'。请检查服务地区、参数和账户权限')
    return response


def _remote_voices(provider,key):
    if provider.startswith('mini'):
        doc=_send(provider,key,'/v1/get_voice',dict(voice_type='all'))
        rows=[v for k in ('voice_cloning','voice_generation','system_voice') for v in (doc.get(k) or [])]
    else:
        doc=_send(provider,key,'/v2/voices?page_size=100')
        rows=doc.get('voices',[])
    voices=[]
    for v in rows:
        voice=v.get('voice_id','')
        if _ID.fullmatch(voice):
            label=str(v.get('voice_name') or v.get('name') or voice)[:90]
            voices.append(dict(id=voice,name=label))
    return dict(voices=voices, more=bool(doc.get('has_more')))


def _clone(provider,key,job,work):
    src=_registry(job['asset'],verify=True)
    sample=work/'sample.wav'
    engine._run([engine.FFMPEG,'-nostdin',*engine._GUARD,'-i',str(src['path']),
                 '-ss',str(job['start']),'-t',str(job['length']),'-map','0:a:0',
                 '-vn','-map_metadata','-1','-ac','1','-ar','24000','-c:a','pcm_s16le',str(sample)],80)
    if studio.ident(src['path'])!=src['stamp']:
        raise ValueError('音频已变化，请重新登记')
    with wave.open(str(sample),'rb') as f:
        if abs(f.getnframes()/f.getframerate()-job['length'])>.03:
            raise ValueError('可用音频长度不足，请缩短选区')
    if provider.startswith('mini'):
        upload=_send(provider,key,'/v1/files/upload',_multipart('purpose','voice_clone',sample.read_bytes()))
        ident=upload['file']['file_id']
        if type(ident) is not int or ident<=0:
            raise ValueError('MiniMax 没有返回有效文件编号')
        _send(provider,key,'/v1/voice_clone',dict(file_id=ident,voice_id=job['name']))
        return dict(voice=job['name'],verification=False)
    out=_send(provider,key,'/v1/voices/add',_multipart('name',job['name'],sample.read_bytes()))
    if not _ID.fullmatch(out.get('voice_id','')):
        raise ValueError('服务未返回有效音色 ID，请在服务端核实后再试')
    return dict(voice=out['voice_id'],verification=bool(out.get('requires_verification')))


def _tts(provider,key,row,out):
    speed,emotion,voice,text=row['speed'],row['emotion'],row['voice'],row['text']
    if provider=='mac':
        result=subprocess.run([_SAY,'-v',voice,'-r',str(round(175*speed)),'-o',str(out)],
                              input=text.encode(),capture_output=True,timeout=90)
        if result.returncode or not out.is_file() or out.stat().st_size<128:
            raise ValueError('系统语音生成失败，请换一个已安装的音色')
    elif provider.startswith('mini'):
        setting=dict(voice_id=voice,speed=speed,vol=1,pitch=0)
        if emotion!='auto':
            setting['emotion']=emotion
        reply=_send(provider,key,'/v1/t2a_v2',dict(model='speech-2.8-hd',text=text,stream=False,
                    voice_setting=setting,output_format='hex',audio_setting=dict(sample_rate=32000,
                    bitrate=128000,format='mp3',channel=1)))
        try:
            out.write_bytes(bytes.fromhex(reply['data']['audio']))
        except (ValueError,KeyError,TypeError):
            raise ValueError('MiniMax 没有返回完整的语音') from None
    else:
        if provider=='eleven' and emotion!='auto':
            text='['+emotion+'] '+text
        body=dict(text=text,voice_settings=dict(speed=speed))
        if provider=='eleven':
            body['model_id']='eleven_v3'
        out.write_bytes(_send(provider,key,'/v1/text-to-speech/'+voice+'?output_format=mp3_44100_128',
                              body,audio=True))


def _compose(provider,key,job,work,home):
    target=work/'完整配音.wav'
    start=time.monotonic()
    timings=[]
    with wave.open(str(target),'wb') as wav:
        wav.setparams((1,2,48000,0,'NONE','not compressed'))
        for i,row in enumerate(job['lines']):
            if time.monotonic()-start>_MAX_JOB_SECONDS:
                raise ValueError('任务运行时间过长，请拆分后重试')
            part=work/(str(i)+('.aiff' if provider=='mac' else '.mp3'))
            _tts(provider,key,row,part)
            # VoiceStudio's compatibility API has speed but no emotion setting.
            # Pitch profiles approximate the requested mood for local engines.
            pitch=_PITCH[row['emotion']] if provider in ('mac','vs','hosted') else 1
            af='aresample=48000'
            if pitch!=1:
                af+=f',asetrate={round(48000*pitch)},aresample=48000,atempo={1/pitch:.6f}'
            raw=work/(str(i)+'.pcm')
            engine._run([engine.FFMPEG,'-nostdin',*engine._GUARD,'-threads','2',
                         '-f','aiff' if provider=='mac' else 'mp3','-i',str(part),
                         '-map','0:a:0','-vn','-map_metadata','-1','-af',af,'-ac','1','-ar','48000',
                         '-fs','60000000','-f','s16le',str(raw)],100)
            size=raw.stat().st_size
            if not 960<=size<60000000:
                raise ValueError('语音过短或过长，请检查内容后再生成')
            if i:
                wav.writeframesraw(bytes(2*5760))
            timings.append(dict(start=wav.getnframes()/48000,duration=size/96000))
            with raw.open('rb') as f:
                while block:=f.read(192000):
                    wav.writeframesraw(block)
            if wav.getnframes()>48000*900:
                raise ValueError('单次配音超过 15 分钟，请分段制作')
    final=home/(_TITLES[provider]+'-'+studio.uid()[:12]+'.wav')
    with target.open('rb') as src, final.open('xb') as output:
        shutil.copyfileobj(src,output)
    try:
        sound=studio.sound(str(final))
    except Exception:
        final.unlink(missing_ok=True)
        raise
    if sound['path']!=str(final):
        final.unlink(missing_ok=True)
    return dict(sound=sound, timings=timings)


def call(action,payload):
    """Called by studio.handle only for authenticated local-window requests."""
    studio.setup()
    action=action.removeprefix('studio.').removeprefix('voice.')
    if action=='list':
        return _list()
    if action not in ('review','run'):
        raise ValueError('配音操作无效')
    if not _BUSY.acquire(False):
        raise ValueError('已有配音任务正在处理，请等它完成后再试')
    try:
        job=_draft(payload)
        provider=job['provider']
        if action=='review':
            return _review(job)
        key='' if provider=='mac' else _authorize(payload,job)
        if job['mode']=='voices':
            result=_remote_voices(provider,key)
            if provider=='hosted':
                studio.atomic(studio.HOME/'voice-host.json',{'domain':'https://'+job['destination']})
            return result
        home=studio.HOME/'voices'
        if home.is_symlink() or not home.resolve().is_relative_to(studio.DATA):
            raise ValueError('配音目录异常')
        home.mkdir(mode=0o700,exist_ok=True)
        if shutil.disk_usage(home).free<500*1024**2:
            raise ValueError('本机空间不足 500 MB，请先清理空间')
        with tempfile.TemporaryDirectory(dir=home) as tmp:
            if job['mode']=='clone':
                return _clone(provider,key,job,Path(tmp))
            return _compose(provider,key,job,Path(tmp),home)
    except ValueError:
        raise
    except Exception:
        raise ValueError('配音未完成，请检查输入、音色和服务状态。已提交的云端请求可能计费') from None
    finally:
        _BUSY.release()

