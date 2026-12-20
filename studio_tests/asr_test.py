"""No model inference, GPU, network, catalogue or user media."""
import io
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engine
import studio_asr
import numpy as np


def fake(transcriptions):
    w = MagicMock()
    w.whisper_full_default_params.side_effect = lambda _: SimpleNamespace()
    w.whisper_context_default_params.side_effect = SimpleNamespace
    state = {'attempts':[]}
    def run(ctx,params,samples,count):
        state['rows'] = transcriptions[len(state['attempts'])]
        state['attempts'].append((params.language,params.translate,params.vad,count))
        return 0
    w.whisper_full.side_effect = run
    w.whisper_token_eot.return_value = 50_000
    w.whisper_full_n_segments.side_effect = lambda ctx: len(state['rows'])
    w.whisper_full_get_segment_text.side_effect = lambda ctx,i: state['rows'][i][2]
    w.whisper_full_get_segment_t0.side_effect = lambda ctx,i: state['rows'][i][0]
    w.whisper_full_get_segment_t1.side_effect = lambda ctx,i: state['rows'][i][1]
    w.whisper_full_n_tokens.return_value = 2
    w.whisper_full_get_token_id.side_effect = lambda ctx,i,j: 50100 if j==1 else 212
    w.whisper_full_get_token_p.side_effect = lambda ctx,i,j: state['rows'][i][3] if j==0 else 1.
    return w, state


class LocalASR(unittest.TestCase):
    def audio(self,w,language=None,samples=80000):
        proc=MagicMock()
        proc.__enter__.return_value=proc
        proc.stdout=io.BytesIO(bytes([85,3])*samples)
        proc.wait.return_value=0
        with patch.dict(sys.modules,{'_pywhispercpp':w}), patch.object(engine,'_run',return_value=b'0'), \
                patch.object(engine.subprocess,'Popen',return_value=proc):
            return engine.transcribe(__file__) if language is None else engine.transcribe(__file__,language)

    def test_compatible(self):
        for lang in [None,'auto','zh','en']:
            w,s=fake([[(5,130,' 请检查  AR film  '.encode(),.7),(131,160,b'[MUSIC]',.95)]])
            self.assertEqual(self.audio(w,lang),[dict(start=.05,end=1.3,text='请检查 AR film')])
            self.assertEqual(s['attempts'],[(lang or 'auto',False,True,80000)])
            w.whisper_vad_init_from_file_with_params.assert_not_called()
            w.whisper_free.assert_called_once()

    def test_mixed(self):
        w,s=fake([[(0,140,'这是 AR film',.78)],[(0,140,'this is a film',.8)],
                  [(5,205,'史林',.13)],[(5,205,b'Peel it off.',.9)]])
        with patch.object(studio_asr,'windows',return_value=[(4800,27200),(48800,80000)]):
            rows=self.audio(w,'mixed')
        self.assertEqual(rows,[dict(start=.3,end=1.7,text='这是 AR film'),
                               dict(start=3.10,end=5.,text='Peel it off.')])
        self.assertEqual(s['attempts'],[(k,False,True,n) for n in (22400,31200) for k in ('zh','en')])
        w.whisper_free.assert_called_once()

    def test_invalid(self):
        for value in ('',None,True,1,{},'zh|en','translate','中文'):
            with self.assertRaises(ValueError):
                engine.transcribe('/nonexistent',language=value)
        with patch.object(engine,'_run',return_value=b''):
            self.assertEqual(engine.transcribe(__file__,'mixed'),[])

    def test_empty_and_noise(self):
        w,_=fake([[(0,20,'!!!',.7)],[]])
        self.assertEqual(self.audio(w,'mixed'),[])
        self.assertFalse(studio_asr.windows(np.zeros(16000,'f')))

    def test_reused_params(self):
        w,s=fake([[]]*5)
        params=SimpleNamespace(vad=True,translate=True,language='en')
        samples=np.full(20000,.1,'f')
        for language in ('mixed','zh','en','auto'):
            studio_asr.recognize(w,object(),params,samples,0.,language)
        self.assertEqual(s['attempts'],[(k,False,True,20000) for k in ('zh','en','zh','en','auto')])

    def test_pause_windows(self):
        x=np.zeros(16000*7,'f')
        x[16000:32000]=.3
        x[35200:48000]=.26
        x[56000:96000]=.2
        self.assertEqual(studio_asr.windows(x),[(13440,50560),(53440,98560)])

    def test_decode_error(self):
        w,_=fake([])
        w.whisper_full.side_effect=None
        w.whisper_full.return_value=1
        with self.assertRaises(RuntimeError):
            self.audio(w,'mixed')
        w.whisper_vad_init_from_file_with_params.assert_not_called()
        w.whisper_free.assert_called_once()

    def test_chunk_offset(self):
        w,_=fake([[(5,350,b'Press',.8)],[(5,100,b'Push',.4)]])
        p=SimpleNamespace(vad=True)
        with patch.object(studio_asr,'windows',return_value=[(24000,56000)]):
            result=studio_asr.recognize(w,object(),p,range(80000),180.,'mixed')
        self.assertEqual(result,[dict(start=181.55,end=183.5,text='Press')])


if __name__=='__main__':
    unittest.main(verbosity=2)
