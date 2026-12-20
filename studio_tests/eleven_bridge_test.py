"""Use a throwaway test keychain entry and reject any real network request."""
from pathlib import Path
import sys,os,subprocess,threading,tempfile,json,uuid
from unittest.mock import patch
root=Path(__file__).resolve().parents[1]
os.chdir(root)
sys.path.insert(0,str(root))
with tempfile.TemporaryDirectory(prefix="shotatlas-key-bridge-") as d:
    tmp=Path(d).resolve()
    os.environ['SHOTATLAS_DATA']=str(tmp/'db')
    import server,studio,studio_voice as voice
    assert server.DATA==studio.DATA==tmp/'db'
    server.init()
    studio.setup()
    exe=tmp/'BridgeTest'
    subprocess.run(['/usr/bin/swiftc','-swift-version','5','-D','SHOTATLAS_KEYCHAIN_TEST','-parse-as-library',
                    '-module-cache-path',str(tmp/'modules'),'ElevenKeychain.swift','ElevenBridge.swift',
                    'studio_tests/ElevenBridgeTest.swift','-o',str(exe)],check=True)
    expected=uuid.uuid4().hex
    def mock_provider(provider,key,path):
        assert provider=='eleven' and key==expected and path=='/v2/voices?page_size=100'
        return {'voices':[{'voice_id':'local_mock','name':'模拟验证'}]}
    with server.ThreadingHTTPServer(('127.0.0.1',0),server.Handler) as srv, \
            patch.object(voice,'_send',side_effect=mock_provider) as send, \
            patch.object(voice.http.client,'HTTPSConnection',side_effect=AssertionError("offline")):
        server.PORT=srv.server_port
        server.BASE=f'http://127.0.0.1:{server.PORT}'
        thread=threading.Thread(target=srv.serve_forever,daemon=True)
        thread.start()
        try:
            draft={'provider':'eleven','mode':'voices'}
            checked=voice.call('review',draft)
            payload=dict(job=dict(draft,authorizeOnce=True,ticket=checked['ticket']),value=expected,token=server.SECRET,port=server.PORT)
            result=subprocess.run([exe],input=json.dumps(payload).encode(),capture_output=True,timeout=70)
            assert expected.encode() not in result.stderr+result.stdout
            print(result.stdout.decode()[:220])
            if result.returncode:
                print(result.stderr.decode(errors='replace')[:260])
                raise SystemExit(1)
            assert send.call_count==1
            for path in server.DATA.rglob('*'):
                if path.is_file():assert expected.encode() not in path.read_bytes()
            print('PASS no credential saved in application files')
        finally:
            srv.shutdown()
            thread.join()
