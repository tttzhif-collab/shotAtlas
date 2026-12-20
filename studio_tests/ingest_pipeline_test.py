"""Use a fresh temporary data store, no connection to the installed service."""
import json,os,sys,tempfile,time,threading,unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
tmp=tempfile.TemporaryDirectory(prefix='atlas-pipeline-check-')
base=Path(tmp.name).resolve()
os.environ['SHOTATLAS_DATA']=str(base/'data')
import storage as db,ops,ingest_pipeline as pipe,ingest_preview as cards,studio,studio_folder
assert db.DATA==base/'data'
def tearDownModule():tmp.cleanup()

class Import(unittest.TestCase):
    def setUp(self):
        db.init()
        studio.setup()
        with db.db() as c:
            for table in ['originals','prefs','tasks','locations','failures','renders','clips','edits']:
                c.execute('delete from '+table)
        cards._covers.clear()
        cards._requests.clear()
        cards._first=''
        cards.playback(False)
        self.prep=self.enterContext(patch('engine.proxy',side_effect=lambda p,out,**kw:out.write_bytes(b'proxy')))
        self.admit='clean'
        self.inspect=self.enterContext(patch('engine.analyze',side_effect=self.inspect_mock))
        self.enterContext(patch('identity_v2.inspect',return_value={'status':'unknown'}))
        self.enterContext(patch('action_worker.run',side_effect=self.deep))
        self.verified={}
    def deep(self,s):
        pipe._atomic(db.local(s)/'visual.json',{'chunks':[{'events':[]}]})
    def inspect_mock(self,p,d,fast=False,**kw):
        self.assertFalse(fast)
        fn='f000000002.jpg'
        (d/fn).write_bytes(b'example')
        return dict(status=self.admit,reason='待检测',duration=3.0,width=1920,height=1080,fps=30,
                    hasAudio=False,kind='video',codec='h264',frames=[{'file':fn}])
    def raw(self):
        p=base/(db.uid()+'.mp4')
        p.write_bytes(db.uid().encode())
        return str(p)
    def ready(self):
        f=self.raw()
        db.queue([f])
        job=pipe._claim(self.verified)
        self.assertTrue(pipe._prepare(job,self.verified))
        self.assertEqual(job['path'],f)
        return job
    def test_priority_before_first_hash(self):
        a,b=self.raw(),self.raw()
        db.queue([a,b])
        with self.assertRaises(ValueError):cards.prioritize(self.raw())
        cards.prioritize(b)
        job=pipe._claim(self.verified)
        self.assertEqual(db.good(job['sha']),b)
        self.assertEqual(db.one('select path from tasks')['path'],a)
        with patch.object(db,'sha256',side_effect=AssertionError('rehash')):
            pipe._prepare(job,self.verified)
        self.assertFalse(self.verified)
    def test_modes(self):
        self.assertEqual(cards.mode(),'smart')
        for name in ('speed','smart','precise'):
            cards.configure(name)
            self.assertEqual(cards.mode(),name)
            with patch('os.getloadavg',return_value=(1,1,1)):
                row=self.ready()
                self.assertEqual(row['mode'],name)
            self.assertEqual(self.prep.call_args.kwargs['hardware'],name=='speed')
            self.assertEqual(self.inspect.call_args.kwargs['defer_voice'],name=='speed')
            self.assertEqual(self.inspect.call_args.kwargs['adaptive'],name!='precise')
        with patch('os.getloadavg',return_value=(200,1,1)):
            self.assertFalse(pipe.hardware_allowed('smart'))
        with self.assertRaises(ValueError):cards.configure('bypass')
    def test_resume_after_review_and_action(self):
        row=self.ready()
        self.assertFalse(ops.active())
        db.init()
        restored=pipe._claim({})
        self.assertTrue(pipe._prepare(restored,{}))
        self.assertEqual(restored['stage'],'review')
        self.assertEqual(self.inspect.call_count,1)
        self.deep(restored['sha'])
        restored['deep']={'chunks':[{}]}
        pipe._checkpoint(restored,'actions')
        db.init()
        again=pipe._claim({})
        pipe._prepare(again,{})
        self.assertEqual(again['stage'],'actions')
        with patch('action_worker.run',side_effect=AssertionError('redundant inference')),patch('ops.publish',return_value=2):
            pipe._finish(again)
        self.assertEqual(self.prep.call_count,1)
        self.assertFalse((db.local(row['sha'])/'ingest-stage.json').exists())
    def test_changed_evidence_invalidates_receipt(self):
        row=self.ready()
        (db.local(row['sha'])/'f000000002.jpg').write_bytes(b'changed')
        db.init()
        again=pipe._claim({})
        pipe._prepare(again,{})
        self.assertEqual(self.inspect.call_count,2)
    def test_replaced_source_rejected_before_publish(self):
        row=self.ready()
        Path(row['path']).write_bytes(b'changed')
        with patch('ops.publish',side_effect=AssertionError('bypass')),self.assertRaises(ValueError):
            pipe._finish(row)
        self.assertFalse(ops.active())
    def test_quarantine_and_reanalysis(self):
        self.admit='subtitle'
        row=self.ready()
        with patch('action_worker.run',side_effect=AssertionError('excluded')),patch('ops.publish',return_value=0) as publish:
            pipe._finish(row)
        self.assertFalse(publish.call_args.args[2])
        self.assertEqual(publish.call_args.args[1]['status'],'subtitle')
        db.put("update originals set status='pending',priority=9")
        cards.configure('speed')
        self.assertEqual(pipe._claim({})['mode'],'precise')
    def test_changed_to_render_in_flight(self):
        row=self.ready()
        db.put('insert into renders values(?)',(row['sha'],))
        with self.assertRaises(ValueError),patch('ops.publish',side_effect=AssertionError('bypass')):
            pipe._finish(row)
    def test_pending_visible_not_usable(self):
        f=self.raw()
        pid=studio.store(studio.fresh(),True)['id']
        entries=[{'path':f,'root':str(base),'kind':'视频','stamp':db.ident(f)}]
        studio_folder._save(pid,dict(entries=entries,roots=[str(base)]))
        db.queue([f])
        mock=dict(kind='video',duration=60,width=2160,height=3840,codec='hevc',fps=60,index=0)
        with patch('engine.probe',return_value=mock),patch('engine._convert',return_value=[]),patch('engine._run',return_value=b'\xff\xd8thumb'):
            cards.scan(f)
        row=studio_folder.listing(pid)['items'][0]
        self.assertTrue(row['waiting'])
        self.assertEqual(row['id'],'')
        self.assertEqual(row['status'],'pending')
        self.assertEqual(row['duration'],60)
        self.assertEqual(row['thumb'],ops.assets()['items'][0]['thumb'])
        self.assertFalse(ops.active())
        key=Path(row['thumb']).stem
        self.assertIsNotNone(cards.cover(key))
        Path(f).write_bytes(b'changed')
        self.assertIsNone(cards.cover(key))
    def test_heartbeat(self):
        cards.playback(True)
        self.assertTrue(cards.playing())
        self.assertTrue(pipe.action_worker._playing())
        self.assertFalse(pipe.hardware_allowed('smart'))
        cards.playback(False)
        self.assertFalse(cards.playing())
        self.assertFalse(pipe.action_worker._playing())
        with self.assertRaises(ValueError):cards.playback('false')
    def test_swap_after_review_or_restart(self):
        row=self.ready()
        proxy=db.local(row['sha'])/'proxy.mp4'
        proxy.write_bytes(b'wrong but same duration')
        with self.assertRaises(ValueError),patch('ops.publish',side_effect=AssertionError('bypass')):
            pipe._finish(row)
        db.init()
        retry=pipe._claim({})
        pipe._prepare(retry,{})
        self.assertEqual(self.prep.call_count,2)
        self.assertEqual(proxy.read_bytes(),b'proxy')

    def test_precise_request_resumes_in_speed_mode(self):
        cards.configure('speed')
        f=self.raw()
        sha=db.ingest(f)
        db.put("update originals set priority=7 where sha=?",(sha,))
        row=pipe._claim({})
        self.assertEqual(row['mode'],'precise')
        pipe._prepare(row,{})
        db.init()
        resumed=pipe._claim({})
        pipe._prepare(resumed,{})
        self.assertEqual(resumed['stage'],'review')
        self.assertEqual(resumed['mode'],'precise')
        self.assertEqual(self.inspect.call_count,1)
        self.assertFalse(self.inspect.call_args.kwargs['defer_voice'])

    def test_pause_returns_prepared_rows(self):
        import queue
        row=self.ready()
        q=queue.Queue()
        q.put(row)
        slots=threading.BoundedSemaphore(1)
        slots.acquire()
        db.pref('paused',1)
        with patch.object(db,'STOP',threading.Event()):
            thread=threading.Thread(target=pipe._consumer,args=(q,slots),daemon=True)
            thread.start()
            try:
                self.assertTrue(slots.acquire(timeout=2))
                self.assertFalse(db.one("select 1 from originals where status='processing'"))
                self.assertEqual(db.one('select status from originals')['status'],'pending')
            finally:db.STOP.set();thread.join(2)
        db.pref('paused',0)
        restored=pipe._claim({})
        pipe._prepare(restored,{})
        self.assertEqual(restored['stage'],'review')

    def test_failed_vector_cannot_block_other_clips(self):
        db.pref('vectors',1)
        db.put('create table if not exists ingest_vectors(sha text primary key)')
        paths=[db.uid()*2,db.uid()*2]
        for p in paths:db.put('insert into ingest_vectors values(?)',(p,))
        def build(rows,extra):
            if rows[0]['sha']==paths[0]:raise OSError('bad thumb')
        with patch('ops.active',side_effect=lambda scope:[dict(sha=next(iter(scope)))]),patch('picture_index.build_pictures',side_effect=build),patch('vectors.encode') as encode,patch('vectors.caption',return_value='example'),self.assertLogs(level='ERROR'):
            pipe._vectors()
            self.assertEqual(encode.call_count,1)
        self.assertEqual(db.rows('select * from ingest_vectors'),[{'sha':paths[0]}])
        db.put('delete from ingest_vectors')

    def test_busy_host_limits_overlapping_jobs(self):
        f1,f2=self.raw(),self.raw()
        db.queue([f1,f2])
        began=threading.Event()
        leave=threading.Event()
        def active(s):
            began.set()
            leave.wait(4)
            self.deep(s)
        def applied(s,*a,**kw):
            db.put("update originals set status='clean' where sha=?",(s,))
            return 0
        with patch.object(db,'STOP',threading.Event()),patch('ops.publish',side_effect=applied),patch('action_worker.run',side_effect=active),patch.object(cards,'under_load',return_value=True):
            t=threading.Thread(target=pipe.run,daemon=True)
            t.start()
            try:
                self.assertTrue(began.wait(3))
                time.sleep(.32)
                self.assertEqual(db.one('select count(*) n from tasks')['n'],1)
                self.assertEqual(self.inspect.call_count,1)
                leave.set()
                until=time.time()+5
                while time.time()<until and db.one("select count(*) n from originals where status='clean'")['n']!=2:time.sleep(.03)
                self.assertEqual(self.inspect.call_count,2)
            finally:
                leave.set()
                db.STOP.set()
                t.join(3)
                time.sleep(1)

    def test_z_pipeline_overlap(self):
        files=[self.raw() for _ in range(4)]
        db.queue(files)
        progress=threading.Event()
        finished=[]
        active=set()
        def publish(s,*args,**kwargs):
            self.assertIn(s,active)
            db.put("update originals set status='clean' where sha=?",(s,))
            finished.append(s)
            return 0
        def inspect(*a,**kw):
            if active:progress.set()
            return self.inspect_mock(*a,**kw)
        def model(s):
            active.add(s)
            if len(active)==1:progress.wait(3)
            self.deep(s)
        self.inspect.side_effect=inspect
        with patch('ops.publish',side_effect=publish),patch('action_worker.run',side_effect=model),patch.object(cards,'under_load',return_value=False):
            t=threading.Thread(target=pipe.run,daemon=True)
            t.start()
            try:
                end=time.time()+8
                while len(finished)<4 and time.time()<end:time.sleep(.05)
                self.assertTrue(progress.is_set())
                self.assertEqual(len(set(finished)),4)
                self.assertEqual(db.one('select count(*) n from tasks')['n'],0)
                self.assertFalse(db.one("select 1 from originals where status!='clean'"))
            finally:db.STOP.set();t.join(3);time.sleep(.8)

if __name__=='__main__':unittest.main(verbosity=2)
