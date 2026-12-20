"""Offline filter, motion, font and hold tests, using only local generated frames.
Run from ShotAtlas with runtime/py/bin/python3 -B studio_tests/looks_test.py.
"""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import studio_render as sr
from studio_render import cv, np

def js(source):
    code = """const l=require('./web/studio_looks.js'),tl=require('./web/studio_timeline.js')
const check=require('node:assert/strict')
""" + source
    return json.loads(subprocess.check_output(['node','-e',code],cwd=ROOT))

SAMPLE = """const row={kind:'video',track:'v1',id:'clip',start:0,duration:1,in:.25,out:1.25,
    props:{animation:'rise',entrySeconds:.35,...l.props('spring')},minIn:.25,maxOut:2,keys:[]}
const pose={...row.props,scale:1,rotation:0,x:0,y:0,opacity:1}
const project={width:1080,height:1920,tracks:[{id:'v1',kind:'video'}],fps:30,clips:[row]}
"""

class Looks(unittest.TestCase):
    def test_cubes(self):
        # Import a nonstandard range, reject missing values, invalid data and 1D input.
        data=js(r"""
const table='LUT_3D_SIZE 2\nDOMAIN_MIN 0 0 0\nDOMAIN_MAX 2 2 2\n'+
 '0 0 0\n1 0 0\n0 1 0\n1 1 0\n0 0 1\n1 0 1\n0 1 1\n1 1 1\n'
for(const invalid of [table.replace('SIZE 2','SIZE 66'),table.replace('1 0 0','1 Infinity 0'),
 table.slice(0,-6),table.replace('LUT_3D','LUT_1D'),table+'1 1 1',table.replace('2 2 2','0 1 1')]){
 check.throws(()=>l.cube(invalid,'bad.cube'))
}
check.throws(()=>l.cube(table,'bad.zip'))
console.log(JSON.stringify(l.cube(table,'test.cube')))
""")
        sample=np.array([[[35,78,231]]], np.uint8)
        self.assertTrue(np.max(abs(sr._adjust(sample,data)-sample/2)) <= 1)
        with self.assertRaises(ValueError):sr._adjust(sample,dict(data,lookSize=99))
        with self.assertRaises(ValueError):sr._adjust(sample,dict(data,lookRGB='!'*32))
        with self.assertRaises(ValueError):sr._adjust(sample,dict(data,lookMix=3))

    def test_native_reference_and_canvas(self):
        rows=js("""
const samples=Array.from({length:256},(_,i)=>[i,(i*37)%256,(i*17)%256,255]).flat()
const results=l.looks.map(([key])=>{
 const p=l.props(key), arr=new Uint8ClampedArray(samples)
 l.process(p,arr)
 return [p,Array.from(arr)]
})
console.log(JSON.stringify({samples,results}))
""")
        sample=np.array(rows['samples'],np.uint8).reshape(16,16,4)[:,:,:3][:,:,::-1].copy()
        results=set()
        for p,arr in rows['results']:
            reference=np.array(arr,np.uint8).reshape(16,16,4)[:,:,:3][:,:,::-1].copy()
            rendered=sr._adjust(sample,p)
            self.assertLessEqual(cv.absdiff(rendered,reference).max(),1,p['filter'])
            results.add(hashlib.sha256(rendered.tobytes()).digest())
            if p.get('lookRGB'):
                self.assertTrue(np.array_equal(sr._adjust(sample,dict(p,lookMix=0)),sample))
                expected=(sample.astype(float)+rendered)/2
                self.assertLessEqual(np.abs(sr._adjust(sample,dict(p,lookMix=.5))-expected).max(),1)
        self.assertEqual(len(results),13)

    def test_fonts(self):
        fonts=js("console.log(JSON.stringify(l.fonts.map(f=>f[0])))")
        styles=set()
        for name in fonts:
            c=dict(kind='text',text='TORRAS 透明支架 · 17 Pro',duration=2)
            frame=sr._caption(c,dict(font=name),0,(1080,1920),1080)
            self.assertGreater(cv.countNonZero(frame[...,3]),400)
            styles.add(hashlib.sha256(frame.tobytes()).digest())
        self.assertEqual(len(styles),len(fonts))

    def test_motions(self):
        rows=js("""console.log(JSON.stringify(l.motions.flatMap(([animation])=>[0,.08,.2,.4,.6].map(
 t=>[animation,t,l.motion({animation,x:0,y:0,entrySeconds:.4,opacity:.8,rotation:0,scale:.5},t)]))))""")
        bg=np.zeros((200,200,3),np.uint8)
        src=np.full((64,64,3),205,np.uint8)
        c=dict(duration=2,kind='video')
        for name,t,pose in rows:
            actual,expected=bg.copy(),bg.copy()
            sr._paint(actual,src,c,dict(animation=name,opacity=.8,scale=.5,entrySeconds=.4),t)
            sr._paint(expected,src,c,dict(pose,animation='none'),t)
            self.assertLessEqual(cv.absdiff(actual,expected).mean(),.01,(name,t))

    def test_hold_edges(self):
        out=js(SAMPLE+"""
const next={...row,id:'next',start:1,locked:true}
project.clips.push(next)
check.throws(()=>l.insertHold(project,row,.2,1,pose,tl))
check.equal(row.start,0)
next.locked=false
check.throws(()=>l.insertHold(project,row,1,1,pose,tl))
check.throws(()=>l.insertHold(project,row,0,0,pose,tl))
const c=l.insertHold(project,row,.2,.5,pose,tl)
check.equal(project.clips.length,4)
check.equal(c.start,.2)
check.equal(c.in,.45)
check.equal(c.props.animation,'none')
check.ok(c.props.muted&&c.props.freeze)
check.equal(project.clips.find(x=>x.id==='next').start,1.5)
check.equal(project.clips.find(x=>x.start===.7).in,.45)
console.log(JSON.stringify(c.props.opacity))
""")
        self.assertGreater(out,.8)
        self.assertLess(out,1)

    def test_hold_export(self):
        p=js(SAMPLE+"""l.insertHold(project,row,.5,.5,pose,tl)
console.log(JSON.stringify(project))""")
        with tempfile.TemporaryDirectory() as d:
            src=Path(d)/"grid.mp4"
            sr.engine._run([*sr.FF,'-f','lavfi','-i','testsrc2=s=144x256:rate=30:d=2',
                            '-c:v','libx264','-crf','12','-threads','2',str(src)],30)
            for c in p['clips']:c.update(path=str(src),hasAudio=False)
            opts=dict(height=144,bitrate=1)
            out=Path(d)/'export.mp4'
            self.assertEqual(sr.render(p,out,opts)['frames'],45)
            video=cv.VideoCapture(str(out))
            try:
                frames=[video.read()[1] for _ in range(45)]
                self.assertLess(cv.absdiff(frames[16],frames[28]).mean(),1)
                self.assertGreater(cv.absdiff(frames[16],frames[43]).mean(),2)
                for i in [0,5,15,28,32,44]:
                    target=Path(d)/f'{i}.png'
                    sr.frame(p,i/30,target,opts)
                    self.assertLess(cv.absdiff(frames[i],cv.imread(str(target))).mean(),9)
            finally:
                video.release()

if __name__=='__main__':
    unittest.main(verbosity=2)
