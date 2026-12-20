"""Run independently with python3 -B. All fixtures, links and targets are temporary."""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
_sandbox = tempfile.TemporaryDirectory(prefix='shotatlas-storage-test-')
BASE = Path(_sandbox.name).resolve()
with patch.dict(os.environ, SHOTATLAS_DATA=str(BASE / 'bootstrap')):
    import storage_manager as manager
    import storage as db
    import studio
    import model_lifecycle as models

if (manager._NATIVE or db.DATA != BASE / 'bootstrap' or studio.DATA != db.DATA
        or BASE.is_relative_to(ROOT)):
    raise RuntimeError('Run in an isolated process using temporary SHOTATLAS_DATA only')

DAY = 86400


def tearDownModule():
    _sandbox.cleanup()


class StorageManagerTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(dir=BASE)))
        data = self.home/'data'
        if not data.is_relative_to(BASE) or data.resolve() != data:
            self.fail('Unexpected sandbox path')
        home = data/'studio'
        self.enterContext(patch.multiple(
            db, DATA=data, DB=data/'library.sqlite3', MEDIA=data/'media', BACK=data/'backups',
            OUT=data/'exports', REF=data/'references'))
        self.enterContext(patch.multiple(
            studio, DATA=data, HOME=home, STORE=home/'projects', SOUNDS=home/'sounds',
            CACHE=home/'cache', EXPORT=db.OUT/'Studio', JOBS={}, PLANS={}, PROXY_LEASES={}))
        self.enterContext(patch.multiple(
            manager, RULES=home/'storage-policy.json', HISTORY=home/'storage-last.json',
            _VISITS={}, _TICKETS={}, _disk=(0,{}), _WAKE=threading.Event()))
        self.assertIs(manager.studio, studio)
        self.assertIs(manager.db, db)
        self.assertFalse(manager._NATIVE)
        db.init()
        studio.setup()
        self.cache = studio.CACHE

    def old(self, path, value, age=10*DAY):
        born=time.time()-age
        path.write_bytes(value)
        os.utime(path, (born,born))
        return path

    def render(self, age=10*DAY, suffix='.mp4'):
        path=self.old(self.cache/(db.uid()+suffix), b'test preview', age)
        with patch.object(manager.time,'time',return_value=path.stat().st_mtime):
            manager.register(path)
        return path

    def proxy(self, name, age=10*DAY, marked=True):
        src=self.home/(name+'.mov')
        src.write_bytes(('original '+name).encode())
        sha=hashlib.sha256(src.read_bytes()).hexdigest()
        db.put("insert into originals(sha,status) values(?,'clean')",(sha,))
        db.put("insert into locations values(?,?,?)",(str(src),sha,db.ident(src)))
        marker=b'ShotAtlas Studio 1080p proxy v1 '+sha.encode() if marked else b'unknown'
        movie=self.old(self.cache/(sha+'-1080.mp4'),b'\0\0\0\x20ftypisom'+marker,age)
        return movie,src,sha

    def settings(self, **kwargs):
        values = dict(manager.DEFAULT, **kwargs)
        return manager.handle(dict(action='settings',policy=values))['policy']

    def review(self):
        return manager.handle(dict(action='inspect', refresh=True))['cache']

    def clean(self, ticket):
        return manager.handle(dict(action='clean',kind='cache',ticket=ticket,confirm=True))

    def test_policy_limits_and_persistence(self):
        self.assertEqual(manager.policy(),manager.DEFAULT)
        for enabled,days,limit in [(True,1,1),(False,365,512)]:
            expected=dict(enabled=enabled,days=days,limitGB=limit)
            self.assertEqual(self.settings(**expected),expected)
            self.assertEqual(json.loads(manager.RULES.read_text()),expected)
            self.assertEqual(manager.policy(),expected)
        for bad in [dict(enabled=1),dict(days=True),dict(days=0),dict(days=366),
                    dict(limitGB=0),dict(limitGB=513),dict(limitGB=1.5),
                    dict(days="7"),dict(unexpected=True)]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.settings(**bad)
        self.assertEqual(manager.policy(),expected)

    def test_project_recovery_timelines_and_shared_preview(self):
        current,_,a=self.proxy('saved')
        recovery,_,b=self.proxy('recovery')
        nested,_,c=self.proxy('nested')
        doc,previous,seq=studio.fresh(),studio.fresh(),studio.fresh()
        for source,sha in ((doc,a),(previous,b),(seq,c)):
            source['clips']=[dict(id=db.uid(),kind='video',sha=sha)]
        doc['sequences']=[seq]
        file=studio.project_file(doc['id'])
        studio.atomic(file,doc)
        studio.atomic(file.with_suffix('.previous'),previous)
        shared=self.render()
        studio.link_preview(seq,shared)
        unrelated=studio.fresh()
        unrelated['fps']=60
        studio.link_preview(unrelated,shared)
        links=list(self.cache.glob('*.manifest'))
        self.assertEqual(len(links),2)
        disposable=self.render()
        studio.link_preview(studio.fresh(),disposable)
        saved=[current,recovery,nested,shared,file,file.with_suffix('.previous'),*links]
        before={f:f.read_bytes() for f in saved}
        self.clean(self.review()['ticket'])
        self.assertEqual(before,{f:f.read_bytes() for f in saved})
        self.assertFalse(disposable.exists())
        self.assertFalse(disposable.with_name(disposable.name+'.receipt').exists())
        self.assertFalse((self.cache/(studio.preview_key(studio.fresh())+'.manifest')).exists())

    def test_recent_lease_missing_and_changed_sources(self):
        leased,_,sha=self.proxy('leased')
        studio.keep_proxy(sha)
        missing,src,_=self.proxy('offline')
        src.unlink()
        changed,src,_=self.proxy('changed')
        src.write_bytes(b'changed source')
        recent=self.render(age=45)
        touched=self.render()
        manager.visit(touched.name)
        active,_,sha=self.proxy('planned')
        plan=studio.fresh()
        plan['clips']=[dict(id=db.uid(),sha=sha)]
        studio.PLANS[db.uid()]=(time.time(),plan)
        eligible,source,_=self.proxy('eligible')
        initial=source.read_bytes()
        self.clean(self.review()['ticket'])
        self.assertFalse(eligible.exists())
        self.assertEqual(source.read_bytes(),initial)
        for path in (leased,missing,changed,recent,touched,active):
            self.assertTrue(path.exists(),path)

    def test_unknown_files_and_links(self):
        source=self.old(self.home/'original.mp4',b'raw')
        soft=self.cache/(db.uid()+'.mp4')
        soft.symlink_to(source)
        hard=self.render()
        os.link(hard,self.home/'second-link')
        unknown=self.old(self.cache/(db.uid()+'.mp4'),b'not issued by renderer')
        foreign,_,_=self.proxy('foreign',marked=False)
        changed=self.render()
        self.old(changed,b'different content')
        staging=self.cache/'.edit-proxy-staging'
        staging.mkdir()
        part=self.old(staging/'hardware.mp4',b'render in progress')
        safe=[source,soft,hard,unknown,foreign,changed,part]
        before={p:p.read_bytes() for p in safe}
        remove=self.render(suffix='.jpg')
        self.clean(self.review()['ticket'])
        self.assertFalse(remove.exists())
        self.assertTrue(soft.is_symlink())
        self.assertEqual(before,{p:p.read_bytes() for p in safe})

    def test_token_confirmation_expiry_and_replay(self):
        first=self.render()
        ticket=self.review()['ticket']
        with self.assertRaises(ValueError):
            manager.handle(dict(action='clean',ticket=ticket,kind='cache',confirm=1))
        self.assertTrue(first.exists())
        with self.assertRaises(ValueError):
            manager.cleanup('tests',ticket)
        ticket=self.review()['ticket']
        with patch.object(manager.time,'monotonic',return_value=time.monotonic()+181):
            with self.assertRaises(ValueError):
                self.clean(ticket)
        self.assertTrue(first.exists())
        ticket=self.review()['ticket']
        receipt=self.clean(ticket)
        self.assertFalse(first.exists())
        self.assertEqual(receipt['skipped'],0)
        self.assertEqual(receipt['kind'],'cache')
        self.assertEqual(json.loads(manager.HISTORY.read_text()),receipt)
        with self.assertRaises(ValueError):
            self.clean(ticket)

    def test_preserve_changed_manifest_and_foreign_receipt(self):
        old=self.old(self.cache/(db.uid()+'.mp4'),b'\0\0\0\x20ftypisomShotAtlas finished export')
        doc=studio.fresh()
        studio.link_preview(doc,old)
        manifest=self.cache/(studio.preview_key(doc)+'.manifest')
        self.old(old,b'\0\0\0\x20ftypisomShotAtlas finished export changed')
        proxy,_,_=self.proxy('stale-receipt')
        unrelated=self.old(proxy.with_name(proxy.name+'.receipt'),b'not a receipt')
        malformed=self.old(self.cache/('1'*64+'.manifest'), b'invalid metadata')
        preserve={p:p.read_bytes() for p in [old,manifest,unrelated,malformed]}
        self.clean(self.review()['ticket'])
        self.assertFalse(proxy.exists())
        self.assertEqual(preserve,{p:p.read_bytes() for p in preserve})

    def test_invalid_recovery_file_fails_closed(self):
        movie=self.render()
        old=self.old(studio.STORE/(db.uid()+'.previous'),b'bad json')
        self.assertIsNone(manager.automatic())
        with self.assertRaises(ValueError):
            self.review()
        self.assertEqual(old.read_bytes(),b'bad json')
        self.assertTrue(movie.exists())

    def test_changed_identity_or_reference_rejects_entire_batch(self):
        a=self.render()
        b=self.render()
        token=self.review()['ticket']
        self.old(a,b'unrelated content')
        with self.assertRaises(ValueError):
            self.clean(token)
        self.assertTrue(a.exists() and b.exists())
        token=self.review()['ticket']
        doc=studio.fresh()
        doc['clips']=[dict(preview='/studio/cache/'+b.name)]
        studio.atomic(studio.project_file(doc['id']),doc)
        with self.assertRaises(ValueError):
            self.clean(token)
        self.assertTrue(a.exists() and b.exists())

    def test_direct_unlink_rechecks_the_inode(self):
        original=self.render()
        info=manager._record(original,'frame')
        replacement=self.old(self.home/'replacement',b'unrelated')
        replacement.replace(original)
        self.assertFalse(manager._unlink(info))
        self.assertEqual(original.read_bytes(),b'unrelated')

    def test_automatic_expiration_disabled_and_visit(self):
        old=self.render(age=8*DAY)
        keep=self.render(age=6*DAY)
        recent=self.render(age=10*DAY)
        manager.visit(recent.name)
        self.settings(enabled=False,days=7)
        manager.automatic()
        self.assertTrue(old.exists())
        self.settings(enabled=True,days=7)
        self.assertEqual(manager.automatic()['kind'],'auto')
        self.assertFalse(old.exists())
        self.assertTrue(keep.exists() and recent.exists())
        self.assertIsNone(manager.automatic())

    def test_visits_across_regular_restart(self):
        recent=self.render(age=14*DAY)
        untouched=self.render(age=10*DAY)
        stamp=db.ident(recent)
        manager.visit(recent.name)
        manager.visit('../not-cache.mp4')
        manager.save_visits()
        manager._VISITS.clear()
        manager.restore_visits()
        self.assertNotIn('../not-cache.mp4',manager._VISITS)
        manager.automatic()
        self.assertFalse(untouched.exists())
        self.assertEqual(db.ident(recent),stamp)
        self.assertEqual(self.review()['count'],0)

    def test_legacy_command_disabled(self):
        import ops
        path=db.MEDIA/'example'
        path.mkdir(exist_ok=True)
        marker=path/'visual.json'
        marker.write_bytes(b'keep')
        with self.assertRaisesRegex(ValueError,'识别结果已受保护'):
            ops.dispatch('clearCache',{})
        self.assertEqual(marker.read_bytes(),b'keep')

    def test_capacity_oldest_first(self):
        old=self.render(age=3*DAY)
        newest=self.render(age=DAY)
        middle=self.render(age=2*DAY)
        self.settings(days=365,limitGB=1)
        # Three small files of equal allocated size in a simulated two-file budget.
        block=manager._allocated(old.stat())
        self.assertGreater(block,0)
        with patch.object(manager,'GB',2*block):
            manager.automatic()
        self.assertFalse(old.exists())
        self.assertTrue(middle.exists() and newest.exists())

    def test_busy_queue_or_model_blocks_eviction(self):
        movie=self.render()
        token=self.review()['ticket']
        for state in ('queued','running'):
            studio.JOBS['busy']=dict(status=state)
            with self.assertRaises(ValueError):
                self.clean(token)
            manager.automatic()
            self.assertTrue(movie.exists())
        studio.JOBS.clear()
        with models.activity(models.SEARCH):
            with self.assertRaises(ValueError):
                self.clean(token)
            self.assertIsNone(manager.automatic())
        db.put("insert into originals(sha,status) values('temp','processing')")
        with self.assertRaises(ValueError):
            self.clean(token)
        self.assertIsNone(manager.automatic())
        self.assertTrue(movie.exists())

    def test_concurrent_resource_lock(self):
        old=self.render()
        ticket=self.review()['ticket']
        for lock in [models.RESOURCE_LOCK,studio.MUTEX,db.LOCK]:
            acquired=threading.Event()
            finish=threading.Event()
            def run():
                with lock:
                    acquired.set()
                    finish.wait(3)
            worker=threading.Thread(target=run)
            worker.start()
            try:
                self.assertTrue(acquired.wait(1))
                with self.assertRaises(ValueError):
                    self.clean(ticket)
                self.assertIsNone(manager.automatic())
                self.assertTrue(old.exists())
            finally:
                finish.set()
                worker.join()

    def test_preserve_indexes_live_files_and_unrelated_data(self):
        safe,source,sha=self.proxy('protected')
        db.put('insert into projects values(?,?,?,?)',('p','test',json.dumps({'sha':sha}),db.now()))
        db.put('insert into edits(id,patch) values(?,?)',('e','{}'))
        db.put('insert into clips values(?,?,?)',('clip',sha,'{}'))
        index=db.local(sha)
        index.mkdir()
        originals=[source,safe]
        for path in [index/'proxy.mp4',index/'visual.json',index/'embedding.npy',
                     self.cache/(sha+'.m4a'),self.cache/(sha+'-wave.json'),
                     self.cache/(sha+'-transcribe-test.json'),studio.EXPORT/'movie.mp4',
                     studio.HOME/'voices'/'saved.wav',db.BACK/'snapshot.sqlite3',
                     db.DATA/'benchmark'/'v2'/'a'/'store'/'media'/sha/'proxy.mp4']:
            path.parent.mkdir(parents=True,exist_ok=True)
            originals.append(self.old(path,b'preserve'))
        tables=['locations','originals','projects','edits','clips']
        snapshot=lambda:({p:p.read_bytes() for p in originals},
                         [db.rows('select * from '+table) for table in tables])
        expected=snapshot()
        movie=self.render()
        inspected=manager.inspect(True)
        self.assertEqual(inspected['tests']['count'],0)
        self.assertIsNone(inspected['tests']['ticket'])
        self.clean(inspected['cache']['ticket'])
        self.assertFalse(movie.exists())
        manager.automatic()
        self.assertEqual(expected,snapshot())


if __name__=='__main__':
    unittest.main(verbosity=2)
