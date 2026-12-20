"""Isolated ShotAtlas Studio service tests. Run via runtime/py/bin/python3 -B studio_tests/project_test.py.

No live service connections. Read-only snapshot and temporary media copies only.
The test never calls storage.init(), starts an indexer or writes the source files.
"""
from __future__ import annotations

import contextlib
import copy
import csv
import importlib.util
import io
import json
import logging
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class ProjectTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        global studio, server
        cls.temp = tempfile.TemporaryDirectory(prefix="studio-project-tests-")
        cls.addClassCleanup(cls.temp.cleanup)
        scratch = Path(cls.temp.name).resolve()
        cls.scratch = scratch
        os.environ["SHOTATLAS_DATA"] = str(scratch)
        live = ROOT / "data/library.sqlite3"
        with contextlib.closing(sqlite3.connect(live.as_uri()+"?mode=ro", uri=True)) as src:
            with contextlib.closing(sqlite3.connect(scratch/"library.sqlite3")) as dest:
                src.backup(dest)
        import studio
        import server
        if studio.DB != scratch/"library.sqlite3" or server.DATA != scratch:
            raise RuntimeError("测试需要独立临时索引，请单独运行")
        studio.setup()
        studio.pref("vectors", "0")
        data = studio.read(ROOT/"deliveries/example.json")
        rows = [r for r in data["clips"] if r["track"] == "v1"][:2]
        for item in rows:
            s = item["sha"]
            base = ROOT/"data/media"/s
            shutil.copytree(base, studio.local(s))
        gate = studio.Gate()
        cls.a, cls.b = [c["asset"] for c in rows]
        cls.originals = [(gate.source(c["asset"], True)["path"], c["sha"]) for c in rows]
        cls.music = studio.handle(dict(op="sound", path=str(ROOT/"deliveries/Pulse.wav")))
        cls.saved = [(row["id"],row["patch"]) for row in studio.rows("select id,patch from edits order by id")]
        cls.saved_projects = studio.rows("select * from projects order by id")
        cls.saved_clips = studio.one("select count(*) n from clips")
        cls.http = server.Handler
        server.PORT = 49237
        server.BASE = f"http://127.0.0.1:{server.PORT}"

    @classmethod
    def tearDownClass(cls):
        for path, digest in cls.originals:
            if studio.sha256(path) != digest:
                raise AssertionError("原片指纹变化")
        if [(r["id"],r["patch"]) for r in studio.rows("select id,patch from edits order by id")] != cls.saved:
            raise AssertionError("标注有变化")
        if studio.rows("select * from projects order by id") != cls.saved_projects:
            raise AssertionError("原有镜库项目有变化")
        if studio.one("select count(*) n from clips") != cls.saved_clips:
            raise AssertionError("原有索引区间数量变化")
        if studio.one("pragma integrity_check") != {"integrity_check":"ok"}:
            raise AssertionError("SQLite 完整性异常")

    def call(self, op, browser=False, **kw):
        # Simulate the JSON API boundary. Do not share mutable objects with PLANS.
        return json.loads(studio.dump(studio.handle(copy.deepcopy(dict(op=op, **kw)), browser=browser)))

    def project(self):
        g = studio.Gate()
        p = self.call("create", name="回归测试 / = 试片")
        p["clips"] = [g.clip(self.a, "v1", 0., .2, .7),
                      g.clip(self.b, "v1", .5, 4., 4.5),
                      g.clip(self.music["id"], "bgm", 0., 0., 1.),
                      studio.label_clip("=审核, 中文\nBefore & After", .1, .7)]
        p["clips"][0]["keys"] = [dict(t=0,scale=1),dict(t=.5,scale=1.065)]
        p["clips"][1]["props"]["transition"] = "fade"
        p["markers"] = [dict(time=.5,label="剪点")]
        return self.call("save", browser=True, project=p)

    def wait(self, job, status="done"):
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            obj = self.call("job", **job)
            if obj["status"] in ("failed","cancelled","done"):
                self.assertEqual(obj["status"],status,obj.get("message"))
                return obj
            time.sleep(.03)
        self.fail("任务超时")

    def test_playback_leases(self):
        sha = studio.Gate().source(self.a)["sha"]
        video = studio.CACHE / (sha+"-1080.mp4")
        video.write_bytes(b"\0\0\0\x20ftypisomShotAtlas Studio 1080p proxy v1 "+sha.encode())
        os.utime(video,(1,1))
        try:
            with self.assertRaises(ValueError):
                self.call("playbackSources", assets=[self.a])
            urls = self.call("playbackSources", browser=True, assets=[self.a, "not-known"])["sources"]
            self.assertEqual(list(urls), [self.a])
            self.assertTrue(urls[self.a]["preview"].endswith(video.name))
            studio.tidy_cache()
            self.assertTrue(video.is_file())
            studio.PROXY_LEASES[sha] = 0
            studio.tidy_cache()
            self.assertFalse(video.is_file())
        finally:
            video.unlink(missing_ok=True)

    def test_language_isolation(self):
        from unittest.mock import patch
        with patch.object(studio.engine,"transcribe",return_value=[]) as asr:
            for lang in ["zh","en","mixed","auto","zh"]:
                data = self.call("transcribe",asset=self.music["id"],language=lang)
                self.assertEqual(data["language"],lang)
            self.assertEqual([c.kwargs["language"] for c in asr.call_args_list], ["zh","en","mixed","auto"])
            with self.assertRaises(ValueError):
                self.call("transcribe",asset=self.music["id"],language="../zh")
            for lang in ["zh","en","mixed","auto"]:
                (studio.CACHE/(self.music["sha"]+"-transcribe-v2-"+lang+".json")).unlink(missing_ok=True)

    def test_no_automatic_assist(self):
        from unittest.mock import patch
        with patch('studio_optional.interpret',return_value='开头保留') as request:
            with self.assertRaises(ValueError):
                self.call('assist',authorizeOnce=True)
            with self.assertRaises(ValueError):
                self.call('assist',browser=True)
            request.assert_not_called()
            self.assertEqual(self.call('assist',browser=True,authorizeOnce=True)['suggestion'],'开头保留')
            self.assertEqual(request.call_count,1)

    def test_preview_roundtrip(self):
        p=studio.read(ROOT/'deliveries/example.json')
        p['clips'][0]['props']['scale']=1.0
        js=json.loads(json.dumps(p),parse_float=lambda n:int(float(n)) if float(n).is_integer() else float(n))
        self.assertEqual(studio.preview_key(js),studio.preview_key(p))
        js['clips'][0]['props']['scale']=1.1
        self.assertNotEqual(studio.preview_key(js),studio.preview_key(p))

    def test_project_save_copy_conflict_recovery(self):
        p = self.project()
        doc = self.call("open",id=p["id"])
        self.assertFalse(doc.pop("offline"))
        for c in doc["clips"]:
            if c["kind"] == "audio" and c.get("info") is None:
                c.pop("info",None)
        self.assertEqual(p,doc)
        self.assertIn(p["id"],[q["id"] for q in self.call("list")["projects"]])
        for op in ("save","copy","restore"):
            with self.assertRaises(ValueError):
                self.call(op,project=p)
        other = self.call("copy",browser=True,project=p)
        self.assertNotEqual(p["id"],other["id"])
        other["name"] = "修订版"
        newer = self.call("save", browser=True, project=other)
        with self.assertRaises(ValueError):
            self.call("save", browser=True, project=other)
        restored = self.call("restore", browser=True, id=newer["id"])
        self.assertNotEqual(restored["name"],newer["name"])
        self.assertEqual(restored["rev"],newer["rev"]+1)
        studio.project_file(restored["id"]).write_text("{",encoding="utf-8")
        recovered = self.call("open", id=restored["id"])
        self.assertTrue(recovered["recovered"])
        self.assertEqual(recovered["name"],newer["name"])
        self.assertNotIn("recovered",self.call("save",browser=True,project=recovered))
        self.assertEqual(p,self.call("state",id=p["id"]))
        seq = copy.deepcopy(p)
        seq.update(sequenceId="second",sequenceName="备选剪法")
        p.update(sequenceId="main",sequences=[seq])
        saved = self.call("save",browser=True,project=p)
        reopened = self.call("open",id=saved["id"])
        self.assertEqual(reopened["sequences"][0]["clips"],seq["clips"])
        saved["sequences"].append(seq)
        with self.assertRaises(ValueError):
            self.call("save",browser=True,project=saved)

    def test_agent_transactions(self):
        p = self.project()
        pid = p["id"]
        c, d = p["clips"][:2]
        cmd = [dict(op="key",id=c["id"],key=dict(t=.2,x=.1)),
               dict(op="set",id=d["id"],props=dict(contrast=1.2)),
               dict(op="replace",id=d["id"],asset=self.a),
               dict(op="subtitle",text="结尾",start=.85,duration=.15)]
        plan = self.call("plan",id=pid,commands=cmd)
        self.assertEqual(p,self.call("state",id=pid))
        changed = self.call("confirm",token=plan["token"])
        self.assertEqual(changed["rev"],p["rev"]+1)
        self.assertEqual(changed["clips"][1]["asset"],self.a)
        self.assertEqual(changed["clips"][1]["props"]["transition"],"fade")
        self.assertEqual(changed["clips"][1]["duration"],.5)
        with self.assertRaises(ValueError):
            self.call("confirm",token=plan["token"])
        with self.assertRaises(ValueError):
            self.call("undo",id=pid,rev=p["rev"])
        undone = self.call("undo",id=pid,rev=changed["rev"])
        self.assertEqual(undone["clips"],p["clips"])
        stale = self.call("plan",id=pid,commands=cmd)
        undone["clips"][0]["locked"] = True
        saved = self.call("save",browser=True,project=undone)
        with self.assertRaises(ValueError):
            self.call("confirm",token=stale["token"])
        with self.assertRaises(ValueError):
            self.call("plan",id=pid,commands=[dict(op="delete",id=c["id"])])
        with self.assertRaises(ValueError):
            self.call("plan",id=pid,commands=[dict(op="move",id=d["id"],start=.05)])
        self.assertEqual(saved,self.call("state",id=pid))
        stale = self.call("plan",id=pid,commands=[dict(op="key",id=d["id"],key=dict(t=.1,x=.2))])
        # Change eligibility while a previously validated export is queued.
        # Agent confirmation and background rendering both recheck the source.
        before = set(studio.EXPORT.iterdir())
        try:
            with self.assertLogs(level=logging.ERROR):
                with studio.RESOURCE_LOCK:
                    task = self.call("export",id=pid,confirm=True,params={"height":720})
                    studio.put("update originals set status='uncertain' where sha=?",(d["sha"],))
                self.wait(task,"failed")
            with self.assertRaises(ValueError):
                self.call("confirm",token=stale["token"])
            self.assertEqual(set(studio.EXPORT.iterdir()),before)
            self.assertEqual(saved,self.call("state",id=pid))
        finally:
            studio.put("update originals set status='clean' where sha=?",(d["sha"],))

    def test_admission_and_fingerprints(self):
        p = self.project()
        g = studio.Gate()
        c = p["clips"][0]
        sha = c["sha"]
        actual = g.source(self.a, True)
        self.assertEqual(actual["path"],c["path"])
        found = self.call("search",params=dict(q="",limit=30,action=actual["info"]["action"]))
        self.assertIn(self.a, [x["id"] for x in found["clips"]])
        x = self.call("resolve",items=[dict(id=self.b),dict(id=self.a)])["clips"]
        self.assertEqual([z["asset"] for z in x],[self.b,self.a])
        self.assertEqual(x[0]["in"],x[0]["info"]["start"])
        self.assertEqual(x[1]["out"],x[1]["info"]["end"])
        bad = copy.deepcopy(p)
        bad["clips"][0].update(path="/does/not/exist",proxyPath="/missing",preview="/outside")
        resolved = g.validate(bad,True,True)["clips"][0]
        self.assertEqual(resolved["path"],actual["path"])
        self.assertEqual(resolved["proxyPath"],str(studio.local(sha)/"proxy.mp4"))
        for k, value in (("sha","0"*64),("out",99999),("in",-1)):
            bad = copy.deepcopy(p)
            bad["clips"][0][k] = value
            with self.assertRaises(ValueError):
                g.validate(bad, True)
        row = studio.one("select status,review,meta from originals where sha=?",(sha,))
        try:
            for status in ("finished","subtitle","pending","uncertain","failed","processing"):
                with self.subTest(status=status):
                    studio.put("update originals set status=? where sha=?",(status,sha))
                    with self.assertRaises(ValueError):
                        self.call("resolve",items=[dict(id=self.a)])
                    with self.assertRaises(ValueError):
                        self.call("export",id=p["id"],params={"format":"json"})
                    self.assertIn(c["id"],self.call("open",id=p["id"])["offline"])
            metadata = dict(json.loads(row["meta"]),subtitleTrack=True)
            studio.put("update originals set status='clean',meta=? where sha=?",(studio.dump(metadata),sha))
            with self.assertRaises(ValueError):
                studio.Gate().source(self.a,True)
        finally:
            studio.put("update originals set status=?,review=?,meta=? where sha=?",
                       (row["status"],row["review"],row["meta"],sha))
        studio.put("insert into renders values(?)",(sha,))
        try:
            with self.assertRaises(ValueError):
                studio.Gate().source(self.a,True)
        finally:
            studio.put("delete from renders where sha=?",(sha,))

    def test_missing_and_content_change(self):
        p = self.project()
        c = p["clips"][0]
        s = c["sha"]
        # Change only the isolated locations table. The original is never touched.
        locations = studio.rows("select * from locations where sha=?",(s,))
        studio.put("delete from locations where sha=?",(s,))
        try:
            with self.assertRaises(ValueError):
                self.call("resolve",items=[dict(id=self.a)])
            self.assertIn(c["id"],self.call("open",id=p["id"])["offline"])
            self.assertEqual(self.call("playbackSources",browser=True,assets=[self.a])["sources"], {})
            wrong = self.scratch/"unrelated.mp4"
            wrong.write_bytes(b"not the registered source")
            studio.put("insert into locations values(?,?,?)",(str(wrong),s,studio.ident(wrong)))
            with self.assertRaises(ValueError):
                self.call("check", id=p["id"])
            for fmt in ("csv","otio","json","srt"):
                with self.subTest(format=fmt), self.assertRaises(ValueError):
                    self.call("export", id=p["id"],params=dict(format=fmt))
        finally:
            studio.put("delete from locations where sha=?",(s,))
            for loc in locations:
                studio.put("insert into locations values(?,?,?)",(loc["path"],s,loc["stamp"]))

    def test_excluded_interval(self):
        g = studio.Gate()
        s = g.source(self.b)["sha"]
        key = studio.uid()
        ids = [f"{s}-0-3000",f"{s}-8000-9000"]
        studio.put("insert into edits values(?,?,?,?,?,0)",
                   (key,studio.now(),"隔离测试",studio.dump(ids),studio.dump(dict(exclude=True))))
        try:
            gate = studio.Gate()
            info = gate.source(self.b,True)
            self.assertEqual((info["minIn"],info["maxOut"]),(3.,8.))
            self.assertEqual(gate.clip(self.b,a=3.,b=8.)["duration"],5.)
            for a,b in [(2.,5.),(4.,9.)]:
                with self.assertRaises(ValueError):
                    gate.clip(self.b,a=a,b=b)
            studio.put("update edits set targets=? where id=?",(studio.dump([self.b]),key))
            with self.assertRaises(ValueError):
                studio.Gate().source(self.b)
        finally:
            studio.put("delete from edits where id=?",(key,))


    def test_preflight_and_frame_edges(self):
        p = self.project()
        self.assertFalse(self.call("check",id=p["id"])["issues"])
        for a,b,word in ((.5,.45,"重叠"),(.5,.55,"空缺"),(.517,.516,"重叠"),(.516,.517,"空缺")):
            with self.subTest(a=a,b=b):
                q=copy.deepcopy(p)
                q["clips"][0].update(duration=a,out=.2+a)
                q["clips"][1]["start"] = b
                problems = self.call("check",browser=True,project=q)["issues"]
                self.assertTrue(any(word in x for x in problems),problems)
        ref = p["clips"][0]
        p["clips"].append(dict(ref,id=studio.uid(),track="voice",kind="audio",start=.15,syncTo=ref["id"]))
        self.assertTrue(any("相差" in x for x in self.call("check",browser=True,project=p)["issues"]))
        p["clips"].pop()
        p["clips"][0]["reviewNeeded"] = True
        self.assertTrue(any("人工" in x for x in self.call("check",browser=True,project=p)["issues"]))

    def test_exchange(self):
        p = self.project()
        paths = {}
        for filetype in ("json","csv","srt","otio"):
            path = Path(self.call("export",id=p["id"],params=dict(format=filetype))["path"])
            self.assertEqual(path.parent,studio.EXPORT)
            self.assertGreater(path.stat().st_size,30)
            paths[filetype] = path
        self.assertEqual(studio.read(paths["json"])["clips"],p["clips"])
        with paths["csv"].open("r",encoding="utf-8-sig",newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows),4)
        self.assertTrue(next(r for r in rows if r["kind"]=="text")["text"].startswith("'="))
        srt = paths["srt"].read_text()
        self.assertIn("00:00:00,100 --> 00:00:00,800",srt)
        self.assertIn("Before & After",srt)
        parsed = self.call("srt",srt=srt)["rows"]
        self.assertAlmostEqual(parsed[0]["start"],.1)
        self.assertAlmostEqual(parsed[0]["duration"],.7)
        timeline = studio.read(paths["otio"])
        self.assertEqual(timeline["OTIO_SCHEMA"],"Timeline.1")
        self.assertEqual(timeline["tracks"]["OTIO_SCHEMA"],"Stack.1")
        tracks = timeline["tracks"]["children"]
        self.assertEqual(len(tracks),len(p["tracks"]))
        self.assertEqual([r["kind"] for r in tracks],["Video"]*4+["Audio"]*3)
        main = tracks[0]["children"]
        self.assertEqual(len(main),2)
        for entry,src in zip(main,p["clips"][:2]):
            self.assertTrue(entry["OTIO_SCHEMA"].startswith("Clip."))
            ref = entry["media_reference"]
            self.assertEqual(ref["target_url"],Path(src["path"]).as_uri())
            self.assertEqual(entry["source_range"]["start_time"]["value"],src["in"]*p["fps"])
            self.assertEqual(entry["source_range"]["duration"]["value"],15)
            self.assertEqual(entry["metadata"]["ShotAtlas"]["props"],src["props"])
        self.assertEqual(tracks[3]["children"][0]["OTIO_SCHEMA"],"Gap.1")
        self.assertEqual(tracks[3]["children"][0]["source_range"]["duration"]["value"],3)
        if importlib.util.find_spec("opentimelineio") is not None:
            import opentimelineio as otio
            movie = otio.adapters.read_from_file(str(paths["otio"]))
            self.assertEqual(len(movie.tracks),len(tracks))
            self.assertAlmostEqual(movie.duration().to_seconds(),1.)
            print("OTIO reader",otio.__version__)
        else:
            print("OTIO structure only. No importable OpenTimelineIO in the local interpreter.")

    def test_jobs_and_usage(self):
        p = self.project()
        def usage():
            return studio.one("select count(*) as n from usage where project=?",(p["id"],))["n"]
        opts = dict(height=720,fps=30,bitrate=6)
        self.assertTrue(self.call("export",id=p["id"])["needsConfirmation"])
        for op,params in [("frame",dict(opts,time=.25)),("preview",dict(opts,proxy=True))]:
            j = self.wait(self.call(op,id=p["id"],params=params))
            self.assertEqual(j["progress"],1)
            path = Path(j["path"])
            self.assertEqual(path.parent,studio.CACHE)
            self.assertEqual(path,studio.media_file(path.name))
            self.assertGreater(path.stat().st_size,1000)
            self.assertEqual(j["result"]["height"],1280)
            if op=="preview":
                self.assertEqual(j["result"]["frames"],30)
                self.assertTrue(j["result"]["audio"])
            else:
                self.assertEqual(j["result"]["frame"],7)
        self.assertEqual(usage(),0)
        with self.assertLogs(level=logging.ERROR):
            with studio.RESOURCE_LOCK:
                queued = self.call("preview",id=p["id"],params=opts)
                self.call("cancel",**queued)
            self.wait(queued,"cancelled")
        bad = copy.deepcopy(p)
        bad["clips"][1]["start"] = .3
        with self.assertLogs(level=logging.ERROR):
            job = self.call("export",browser=True,project=bad,confirm=True,params=opts)
            self.assertIn("重叠",self.wait(job,"failed")["message"])
        self.assertEqual(usage(),0)
        done = self.wait(self.call("export",id=p["id"],confirm=True,params=opts))
        self.assertEqual(done["result"]["frames"],30)
        self.assertLessEqual(done["result"]["trackDrift"],1/30)
        self.assertEqual(Path(done["path"]).parent,studio.EXPORT)
        self.assertEqual(usage(),2)
        self.assertTrue(studio.one("select sha from renders where sha=?",(studio.sha256(done["path"]),)))

    def test_http_session_and_origin(self):
        # Feed raw HTTP messages to this process's request handler in memory.
        # The service, its session file and its network port are never touched.
        class Transport:
            def __init__(self,req):
                self.input=io.BytesIO(req)
                self.output=io.BytesIO()
            def makefile(self,*a,**kw):
                return self.input
            def sendall(self,data):
                self.output.write(data)
        def post(body,extra):
            blob=studio.dump(body).encode()
            head={"Host":f"127.0.0.1:{server.PORT}","Content-Type":"application/json",
                  "Content-Length":len(blob),"X-ShotAtlas":"1",**extra}
            header="POST /api/studio HTTP/1.0\r\n"+"".join(f"{k}: {v}\r\n" for k,v in head.items())+"\r\n"
            socket=Transport(header.encode()+blob)
            self.http(socket,("127.0.0.1",0),object())
            data=socket.output.getvalue()
            code=int(data.split(b" ",2)[1])
            return code,json.loads(data.split(b"\r\n\r\n",1)[1])
        agent={"Authorization":"Bearer "+server.SECRET}
        browser={"Cookie":f"atlas{server.PORT}={server.SECRET}","Origin":server.BASE}
        for head in [{},{"Authorization":"Bearer incorrect"},dict(agent,Origin="https://invalid.invalid"),
                     dict(agent,Host="wrong.invalid"),dict(agent,**{"X-ShotAtlas":""}),
                     dict(browser,**{"Content-Type":"text/plain"})]:
            self.assertEqual(post({"op":"list"},head)[0],403)
        status,p=post({"op":"create","name":"仅在临时目录"},agent)
        self.assertEqual(status,200)
        self.assertEqual(post(dict(op="state",id=p["id"]),browser)[0],200)
        req=dict(op="save",project=p)
        self.assertEqual(post(req,agent)[0],400)
        self.assertEqual(post(req,browser)[0],200)


if __name__=="__main__":
    unittest.main(verbosity=2)

