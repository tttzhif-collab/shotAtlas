"""Isolated, local-only integration checks. Original media is read only."""
from pathlib import Path
import os, tempfile, sys, shutil, sqlite3, unittest, json, contextlib, io, subprocess
from email.message import Message
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
tmp=tempfile.TemporaryDirectory(prefix='sa14-')
root=Path(tmp.name).resolve();db=root/'isolated'
os.environ['SHOTATLAS_DATA']=str(db)
db.mkdir()
with contextlib.closing(sqlite3.connect((ROOT/'data/library.sqlite3').as_uri()+'?mode=ro',uri=True)) as src,contextlib.closing(sqlite3.connect(db/'library.sqlite3')) as dest:src.backup(dest)
import studio, studio_tools, studio_mcp, studio_words as sw, studio_optional as opts, engine
assert studio.DATA==db
studio.setup()
studio.pref('vectors',0)
rows=[r for r in json.loads((ROOT/'deliveries/example.json').read_text())['clips'] if r['track']=='v1'][:2]
for r in rows:
    source=ROOT/'data/media'/r['sha']
    shutil.copytree(source,studio.local(r['sha']),dirs_exist_ok=True)
def call(op,**kw):return studio.handle(dict(op=op,**kw),True)

class Checks(unittest.TestCase):
    def test_lexicon(self):
        before=sw.version()
        a,b=sw.vocabulary()
        self.assertEqual(b('Taurus phone case iPhone17proMAX'),'TORRAS phone case iPhone 17 Pro Max')
        self.assertEqual(b('Taurus is a zodiac sign'),'Taurus is a zodiac sign')
        call('vocabulary',text='TORRAS = Toras\nOstand Q3 = O Stand Q Three',enabled=True)
        self.assertNotEqual(sw.version(),before)
        self.assertEqual(sw.vocabulary()[1]('开箱O Stand Q Three case'),'开箱Ostand Q3 case')
        self.assertEqual(sw.vocabulary()[1]('Toras99'),'Toras99')
        with self.assertRaises(ValueError):call('vocabulary',text='word = \n')
        call('vocabulary',text=sw.DEFAULT,enabled=True)

    def test_code_switch_protection(self):
        from studio_asr import _keeps_speech
        def row(t):return [dict(start=0,end=5.2,text=t)]
        before=row('這是圖拉斯無界熬剛化膜,是配二風17度O-Max。')
        after='这是图拉丝无界 AR, 钢化膜, 是配 iPhone 17 Pro Max。'
        self.assertTrue(_keeps_speech(before,row(after)))
        self.assertFalse(_keeps_speech(before,row(after.replace('17','16'))))
        self.assertFalse(_keeps_speech(before,row('支持 iPhone 17 Pro Max')))
        fix=sw.vocabulary()[1]
        self.assertIn('适配 iPhone 17 Pro Max',fix(after))
        self.assertEqual(fix('其实是配 iPhone 16 的'),'其实是配 iPhone 16 的')

    def test_proof(self):
        original=['这是图拉斯手机克','打开支架','Turn on the lust']
        got=call('proofread',lines=original,script='这是图拉斯手机壳。打开支架。Turn on the light.')
        self.assertEqual(got['rows'][0]['text'],'这是图拉斯手机壳。')
        self.assertEqual(got['rows'][2]['text'],'Turn on the light.')
        with self.assertRaises(ValueError):call('proofread',lines=original,script='A different video')

    def test_agent(self):
        with patch.object(studio_mcp.cli,'api',lambda m,d:studio.handle(d,False)):
            q=studio_mcp.execute(dict(name='find_shots',arguments=dict(query='手机')))
            self.assertTrue(q);self.assertNotIn('path',q[0])
            studio_mcp.execute(dict(name='suggest_edit',arguments=dict(prompt='前2秒保留')))
            self.assertIn('前2秒保留',call('agent.templates')['messages'])
        with self.assertRaises(ValueError):studio_mcp.execute(dict(name='confirm',arguments={}))
        for m in ['voice.list','voice.run','vocabulary','agent.templates','deliverFolder','breaths']:
            with self.assertRaises(ValueError):studio.handle(dict(op=m))

    def test_providers(self):
        for name,(host,path) in opts.ENDPOINTS.items():
            with patch.object(opts.http.client,'HTTPSConnection') as transport:
                response=transport.return_value.getresponse.return_value.__enter__.return_value
                response.status=200;response.headers=Message();response.headers['Content-Type']='application/json'
                raw=json.dumps(dict(choices=[dict(finish_reason='stop',message=dict(role='assistant',content='前2秒删除'))])).encode()
                response.length=len(raw);response.read1.side_effect=io.BytesIO(raw).read1
                key='sk-'+'z'*30
                self.assertEqual(call('assist',authorizeOnce=True,key=key,model='gpt-4.1-mini',provider=name,prompt='删除前两秒')['suggestion'],'前2秒删除')
                self.assertEqual(transport.call_args.args[0],host)
                req=transport.return_value.request.call_args
                self.assertEqual(req.args[1],path)
                self.assertNotIn(key.encode(),req.kwargs['body'])

    def test_folder(self):
        items=[dict(id=r['asset'],start=r['in'],end=min(r['in']+.5,r['out'])) for r in rows]
        for mode in ['ranges','originals']:
            args=dict(name='选片',items=items+[items[0]],destination=str(root),mode=mode)
            out=call('deliverFolder',**args)
            p=Path(out['path']);doc=json.loads((p/'选片.json').read_text())
            self.assertEqual(len(doc['items']),3)
            self.assertEqual(out['count'],2 if mode=='originals' else 3)
            for entry in doc['items']:
                f=p/entry['file']
                if mode=='originals':self.assertEqual(studio.sha256(f),entry['sha256'])
                else:self.assertLess(abs(engine.probe(str(f))['duration']-entry['end']+entry['start']),.1)
        self.assertTrue(Path(call('deliverFolder',items=items[:1],mode='ranges',destination=str(studio_tools.db.OUT),name='导出')['path']).is_dir())
        with self.assertRaises(ValueError):call('deliverFolder',items=items,destination=str(db))
        items[0]['id']='unverified'
        with self.assertRaises(ValueError):call('deliverFolder',items=items,destination=str(root))
        with self.assertRaises(ValueError):call('deliverFolder',items=items,destination=str(db))
    def test_sounds(self):
        self.assertEqual(len(call('soundbank')['items']),18)
        for x in call('soundbank')['items']:
            self.assertTrue(call('effect',sound=x['id'])['duration']>1/30)
    def test_breath(self):
        import numpy as np,wave
        f=root/'tone.wav'
        with wave.open(str(f),'wb') as w:
            w.setparams((1,2,16000,0,'NONE','NONE'))
            x=np.sin(np.arange(16000)*.03)*16000
            w.writeframes(np.array(np.r_[x,np.zeros(16000),x],'<i2').tobytes())
        result=call('breaths',asset=studio.sound(f)['id'])
        self.assertTrue(result['pauses'])
        a,b=result['pauses'][0]
        self.assertAlmostEqual(a,1,delta=.06);self.assertAlmostEqual(b,2,delta=.06)

if __name__=='__main__':unittest.main(verbosity=2)

