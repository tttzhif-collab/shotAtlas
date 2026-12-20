"""Offline rough-cut tests. No media, models or production catalogue required."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
work = TemporaryDirectory(prefix="atlas-rough-language-")
with patch.dict(os.environ, SHOTATLAS_DATA=work.name):
    import studio_smart as s
    import studio


class RoughBilingual(unittest.TestCase):
    def setUp(self):
        self.path = Path(work.name) / "speech.wav"
        self.path.touch()
        s._whisper.cache_clear()
        self.addCleanup(s._whisper.cache_clear)
        duration = patch.object(s, "_duration", return_value=7.)
        duration.start()
        self.addCleanup(duration.stop)
        model = patch.object(s.engine, "transcribe", return_value=[
            dict(start=.2, end=3.5, text="Peel off the film. 然后取框！"),
            dict(start=4., end=6.2, text="Visual: keep this sentence."),
        ])
        self.model = model.start()
        self.addCleanup(model.stop)

    def test_language_cache(self):
        s._prepare(dict(path=self.path), [])
        for language in ("auto", "zh", "mixed", "en", "mixed"):
            s._prepare(dict(path=self.path, language=language), [])
        self.assertEqual(self.model.call_args_list, [
            call(self.path.resolve(), language=key) for key in ("auto", "zh", "mixed", "en")])
        with self.assertRaises(ValueError):
            s._prepare(dict(path=self.path, language="translate"), [])

    def test_rough_preserves_original_and_gaps(self):
        with patch.object(studio, "Gate") as gate, patch.object(s, "_options", return_value=[]):
            gate.return_value.index.products = []
            result = s.rough(dict(path=self.path, language="mixed", offset=1.), {})
        rows = result["rows"]
        texts = ["Peel off the film.", "然后取框！", "Visual: keep this sentence."]
        self.assertEqual([r["text"] for r in rows], texts)
        self.assertEqual([r["line"] for r in result["gaps"]], texts)
        self.assertEqual([r["intent"]["action"] for r in rows[:2]], ["揭膜", "取框"])
        self.assertEqual([r["measured"] for r in rows], [False, False, True])
        self.assertTrue(all(r["reviewNeeded"] for r in rows))
        self.assertEqual(rows[0]["start"], 1.2)
        self.assertAlmostEqual(rows[0]["start"] + rows[0]["duration"], rows[1]["start"], places=5)
        self.assertAlmostEqual(rows[1]["start"] + rows[1]["duration"], 4.5, places=5)
        self.assertEqual((rows[2]["start"], rows[2]["duration"]), (5., 2.2))
        self.assertEqual(result["duration"], 8.)

    def test_interpolated_script(self):
        rows, _ = s._prepare(dict(path=self.path, language="mixed",
                                  script="Peel off the film. 然后取框！ Keep this sentence."), [])
        self.assertEqual([x["timing"] for x in rows], ["interpolated"]*3)
        self.assertEqual(rows[0]["start"], .2)
        self.assertAlmostEqual(rows[1]["start"] + rows[1]["duration"], 3.5, places=5)
        self.assertGreater(rows[2]["start"], 4.)

    def test_english_template_and_script(self):
        rows, _ = s._prepare(dict(script="0.33 mm glass. Dr. Lee agrees! Peel the film.然后取框。"
                                  "\nB-roll: remove the alignment frame", template="产品测评型"), [])
        self.assertEqual([r["text"] for r in rows],
                         ["0.33 mm glass.", "Dr. Lee agrees!", "Peel the film.", "然后取框。"])
        self.assertEqual(rows[2]["query"], "Peel the film.")
        self.assertEqual(rows[3]["query"], "remove the alignment frame")
        self.model.assert_not_called()

    def test_srt_is_authoritative(self):
        rows, _ = s._prepare(dict(path=self.path, language="mixed",
                                  srt="1\n00:00:01,001 --> 00:00:02,035\n取框。\nRemove it. Done."), [])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["text"], "取框。\nRemove it. Done.")
        self.assertEqual((rows[0]["start"], rows[0]["duration"]), (1.001, 1.034))
        self.model.assert_not_called()

    def test_retrieval_aliases(self):
        for phrase, action in [
            ("Remove the alignment frame", "取框"), ("Fit the tray", "套框"),
            ("Pull the tab", "抽拉"), ("Peel off the protective layer.", "揭膜"),
            ("Install the screen protector.", "贴膜"), ("Push out the air bubbles.", "排气"),
            ("Water drop test", "滴液"), ("Drop test", "跌落"), ("Scratch test", "刮擦"),
            ("Open the kickstand.", "支架展开"), ("Fold the stand", "支架合拢"),
            ("Don't remove the frame, peel the film!", "揭膜"),
        ]:
            with self.subTest(phrase=phrase):
                self.assertEqual(s.director._event(s.director._positive(s._query(phrase))), action)
        for phrase, term in [
            ("这款screen protector真薄", "钢化膜"), ("Lens Protector", "镜头膜"),
            ("kickstand case", "支架壳"), ("anti‑glare film", "防反光"),
            ("outdoor close-up", "特写"), ("fingerprints", "防指纹"),
        ]:
            self.assertIn(term, s._query(phrase))
        self.assertNotIn("钢化膜", s._query("Tempered glass lens protector"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
