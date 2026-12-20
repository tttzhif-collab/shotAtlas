"""Run in its own process. Real macOS voices + ffmpeg. No live provider contact."""
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch,MagicMock
import wave

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
tmp=TemporaryDirectory(prefix='atlas-test-voice-')
base=Path(tmp.name).resolve()
with patch.dict(os.environ, SHOTATLAS_DATA=str(base/'db')):
    import studio
    import studio_voice as v

KEY='test_key_'+24*'x'
LINE=dict(text='测试一下手机支架。',voice='Tingting',emotion='calm',speed=1.1)
DRAFT=dict(provider='mac',mode='tts',lines=[LINE,dict(LINE,text='Hello, this is a test.',voice='Samantha',emotion='happy')])


class VoiceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if studio.HOME!=base/'db/studio':
            raise unittest.SkipTest('请在独立进程运行')
        studio.setup()
        cls.sample=base/'声音测试.wav'
        subprocess.run([v.engine.FFMPEG,'-v','error','-f','lavfi','-i','sine=f=450:d=12',str(cls.sample)],check=True)
        cls.asset=studio.sound(str(cls.sample))['id']
        cls.clone=dict(provider='eleven',mode='clone',rights=True,name='TestName09',asset=cls.asset,start=1,length=10)
        cls.tts=dict(provider='mini',mode='tts',lines=[dict(LINE,voice='male-qn-qingse')])

    @classmethod
    def tearDownClass(cls):
        tmp.cleanup()

    def setUp(self):
        for obj,name,dest in [(v.http.client,'HTTPSConnection','secure'),(v.http.client,'HTTPConnection','local'),
                              (v.socket,'getaddrinfo','resolve')]:
            mock=patch.object(obj,name)
            self.addCleanup(mock.stop)
            setattr(self,dest,mock.start())

    def prepare(self,job):
        review=v.call('voice.review',job)
        self.assertNotIn('key',review['review'])
        return dict(job,authorizeOnce=True,ticket=review['ticket'],key=KEY)

    def execute(self,job):
        return v.call('voice.run',self.prepare(job))

    def test_offline_dual(self):
        available=v.call('voice.list',{})
        self.assertTrue({'Samantha','Tingting'}<={x['id'] for x in available['voices']})
        r=v.call('voice.run',DRAFT)
        self.assertEqual(len(r['timings']),2)
        self.assertAlmostEqual(r['timings'][1]['start']-r['timings'][0]['duration'],.12,3)
        self.assertGreater(r['sound']['duration'],1)
        self.assertTrue(studio.media_file(Path(r['sound']['preview']).name).is_file())
        self.assertEqual(studio.sha256(r['sound']['path']),r['sound']['sha'])
        self.assertNotIn(r['sound']['id'],[x['id'] for x in v.call('list',{})['sounds']])
        print('voices',len(available['voices']),'output',r['sound']['duration'],'seconds')
        self.secure.assert_not_called()
        self.local.assert_not_called()

    def test_confirmation_gate(self):
        for value in [dict(self.clone,asset='/tmp/x'),dict(self.clone,rights=False),dict(self.clone,length=200),
                      dict(self.clone,provider='mini',length=5),dict(self.tts,provider='unknown'),
                      dict(self.tts,lines=[dict(LINE,speed=8)]),dict(self.tts,lines=[dict(LINE,voice='../file')])]:
            with self.assertRaises(ValueError):
                self.prepare(value)
        ok=self.prepare(self.clone)
        for value in [self.clone,dict(ok,name='test'),ok,dict(self.prepare(self.clone),authorizeOnce=False),
                      dict(self.prepare(self.clone),key='bad_key'+KEY+'\r\nX-Api-key: hello')]:
            with self.assertRaises(ValueError):
                v.call('run',value)
        with v._BUSY,self.assertRaises(ValueError):
            v.call('run',DRAFT)
        self.secure.assert_not_called()
        self.local.assert_not_called()

    def test_clone(self):
        with patch.object(v,'_send',return_value=dict(voice_id='sample_id')) as send:
            self.assertEqual(self.execute(self.clone)['voice'],'sample_id')
            provider,key,path,(raw,header)=send.call_args.args
            self.assertEqual(provider,'eleven')
            self.assertEqual(path,'/v1/voices/add')
            self.assertIn(b'name="files"; filename="sample.wav"',raw)
            self.assertNotIn(str(self.sample).encode(),raw)
            with wave.open(io.BytesIO(raw[raw.index(b'RIFF'):])) as f:
                self.assertEqual(f.getframerate(),24000)
                self.assertEqual(f.getnframes(),240000)
            self.execute(dict(self.clone,provider='vs'))
            self.assertEqual(send.call_args.args[1],'')
            send.side_effect=[dict(file=dict(file_id=57)),dict()]
            self.assertEqual(self.execute(dict(self.clone,provider='mini'))['voice'],self.clone['name'])
            self.assertIn(b'voice_clone',send.call_args_list[-2].args[3][0])
            self.assertEqual(send.call_args.args[2:],('/v1/voice_clone',dict(file_id=57,voice_id=self.clone['name'])))

    def test_voice_services(self):
        data=subprocess.check_output([v.engine.FFMPEG,'-v','error','-i',str(self.sample),'-t','1','-f','mp3','-'])
        opts=dict(speed=1.1,voice='test',emotion='sad',text='hello')
        with patch.object(v,'_send',return_value=data) as send:
            self.execute(dict(self.tts,provider='eleven',lines=[opts]))
            self.assertEqual(send.call_args.args[3]['text'],'[sad] hello')
            self.assertEqual(send.call_args.args[3]['voice_settings']['speed'],1.1)
            self.execute(dict(self.tts,provider='vs',lines=[opts]))
            self.assertEqual(send.call_args.args[3]['text'],'hello')
            send.return_value=dict(data=dict(audio=data.hex()))
            self.execute(self.tts)
            self.assertEqual(send.call_args.args[3]['voice_setting']['emotion'],'calm')
            send.return_value=dict(voice_cloning=[dict(voice_id='myvoice')],system_voice=[dict(voice_id='other')])
            self.assertEqual(len(self.execute(dict(provider='mini',mode='voices'))['voices']),2)

    def test_hosts_and_no_redirect(self):
        resp=self.secure.return_value.getresponse.return_value.__enter__.return_value
        resp.status=302
        with self.assertRaisesRegex(ValueError,'302'):
            self.execute(dict(provider='eleven',mode='voices'))
        self.assertEqual(self.secure.call_args.args,('api.elevenlabs.io',443))
        self.assertTrue(self.secure.call_args.kwargs['context'].check_hostname)
        self.assertEqual(self.secure.return_value.request.call_args.kwargs['headers']['xi-api-key'],KEY)
        for p,host in [('mini','api.minimax.cn'),('mini-intl','api.minimax.io')]:
            with self.assertRaisesRegex(ValueError,'302'):
                self.execute(dict(provider=p,mode='voices'))
            self.assertEqual(self.secure.call_args.args,(host,443))
        local=self.local.return_value
        r=local.getresponse.return_value.__enter__.return_value
        r.status=200
        r.length=2
        r.read.return_value=b'{}'
        self.execute(dict(provider='vs',mode='voices'))
        self.assertEqual(self.local.call_args.args,('127.0.0.1',3900))
        self.assertTrue(local.request.call_args.args[1].startswith('/elevenlabs/v2/voices'))
        self.assertNotIn(KEY,str(local.request.call_args))

    def test_hosted_auth(self):
        job=dict(provider='hosted',domain='https://voice.example.org',mode='voices')
        for domain in ['http://voice.example.org','https://evil.local','https://localhost','https://127.0.0.1',
                       'https://user@voice.example.org/','https://voice.example.org/path','https://voice.example.org:443/']:
            with self.assertRaises(ValueError):
                self.prepare(dict(job,domain=domain))
        for ip in ['127.0.0.1','10.0.0.1','169.254.169.254','::1','fe80::1','fc00::1','224.0.0.1']:
            self.resolve.return_value=[(socket.AF_INET,socket.SOCK_STREAM,6,'',(ip,443))]
            with self.assertRaises(ValueError):
                self.execute(job)
        self.secure.assert_not_called()
        self.resolve.return_value=[(socket.AF_INET,socket.SOCK_STREAM,6,'',('1.1.1.1',443))]
        conn=MagicMock()
        resp=conn.getresponse.return_value.__enter__.return_value
        resp.status=200
        with patch.object(v._Hosted,'connect',return_value=conn):
            with self.assertRaisesRegex(ValueError,'鉴权'):
                self.execute(job)
            self.assertEqual(conn.request.call_args.kwargs['headers'],{})
            conn.request.reset_mock()
            resp2=MagicMock(status=401)
            conn.getresponse.return_value.__enter__.side_effect=[resp2,resp]
            resp.length=2
            resp.read.return_value=b'{}'
            self.execute(job)
            self.assertEqual(conn.request.call_args.kwargs['headers']['Authorization'],'Bearer '+KEY)
            self.assertEqual(json.loads((studio.HOME/'voice-host.json').read_text()),dict(domain=job['domain']))
        with patch.object(v.socket,'socket') as sk:
            c=MagicMock()
            v._Hosted('voice.example.org',KEY).connect(c)
            sk.return_value.connect.assert_called_once_with(('1.1.1.1',443))
            self.assertEqual(c.wrap_socket.call_args.kwargs['server_hostname'],'voice.example.org')


if __name__=='__main__':
    unittest.main(verbosity=2)
