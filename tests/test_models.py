"""The second voice model (Phonon) and the choice between the two, without either model being installed."""
import json, logging, os, shutil, sys, tempfile, types, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np
from app import dashboard, phonon, settings, worker
from app.job import Job
from app.speech import Planner

VOICES = [dict(name="Hugh", voice_id="YyKcxPG7iIgS3jsK", locale="en-gb", gender="male"), dict(name="Everly", voice_id="vjFyp2BcCyTlUmYb", locale="en-us", gender="female"),
          dict(name="Elodie-Rose", voice_id="y9bQqIDnyxwqK01t", locale="en-gb", gender="female"), dict(name="Augustin", voice_id="Tek4tJXiX6_yvXq7", locale="fr-fr", gender="male")]


class Base(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.CRITICAL); self.addCleanup(logging.disable, logging.NOTSET)
        self.t = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.t, True)
        for k in ("INPUT", "OUTPUT", "PROGRESS", "CONFIG"):
            p = mock.patch.object(settings, k, os.path.join(self.t, k.lower())); p.start(); self.addCleanup(p.stop)
        settings.ensure(); settings._seen[:] = [None, None]; self.addCleanup(settings._seen.__setitem__, slice(None), [None, None])
        d = os.path.join(self.t, "phonon"); os.makedirs(os.path.join(d, "voices"))
        with open(os.path.join(d, "voices.jsonl"), "w", encoding="utf-8") as f: f.write("\n".join(json.dumps(v) for v in VOICES) + "\n")
        for v in VOICES: open(os.path.join(d, "voices", v["voice_id"] + ".safetensors"), "wb").close()
        open(os.path.join(d, "model.safetensors"), "wb").close()
        p = mock.patch.object(phonon, "DIR", d); p.start(); self.addCleanup(p.stop)


class Choice(Base):
    def test_switch(self):
        self.assertEqual(settings.get_model(), "kokoro")
        settings.set_model("phonon"); self.assertEqual(settings.get_model(), "phonon")
        with self.assertRaises(ValueError): settings.set_model("other")
        with open(os.path.join(settings.CONFIG, "model.txt"), "w") as f: f.write("nonsense")
        self.assertEqual(settings.get_model(), "kokoro")

    def test_file_name_beats_switch(self):
        settings.set_model("phonon")
        self.assertEqual([settings.model_for(x) for x in ("Emma.epub", "Emma [kokoro].epub", "Emma [bm_fable].epub", "Emma [hugh].epub", "Emma [Augustin].epub")],
                         ["phonon", "kokoro", "kokoro", "phonon", "phonon"])
        settings.set_model("kokoro"); self.assertEqual(settings.model_for("Emma [Elodie-Rose].txt"), "phonon")
        self.assertEqual(settings.strip_tags("Emma [hugh] [1815]"), "Emma [1815]")

    def test_english_voices_only(self):
        self.assertEqual(settings.available_voices("phonon"), ["Elodie-Rose", "Everly", "Hugh"])
        with open(os.path.join(settings.CONFIG, "config.yaml"), "w") as f: f.write("phonon_voices:\n  male: [hugh, Nobody]\n  female: Everly\n")
        self.assertEqual(settings.load()["phonon_voices"], dict(male=["Hugh"], female=["Everly"]))

    def test_cpu_check(self):
        def cpu(flags):
            p = os.path.join(self.t, "cpuinfo")
            with open(p, "w") as f: f.write(f"processor\t: 0\nflags\t\t: {flags}\n")
            return phonon.cpu_problem(p)
        self.assertIsNone(cpu("fpu sse4_2 avx avx2 fma f16c"))
        self.assertIn("AVX2, FMA", cpu("fpu sse4_2 avx f16c")); self.assertIsNone(phonon.cpu_problem(os.path.join(self.t, "none")))
        with mock.patch.object(phonon, "cpu_problem", return_value=None): self.assertIsNone(phonon.problem())
        os.remove(os.path.join(phonon.DIR, "model.safetensors")); self.assertIn("not part", phonon.problem())

    def test_text_for_phonon(self):
        t = phonon.Text({"Siobhan": "Shivawn", "Cthulhu": "/kəθˈulu/", "": "x"})
        self.assertEqual(t("Siobhan's  cat met Cthulhu o' the deep, 'twas 1815."), "Shivawn's cat met Cthulhu of the deep, twas 1815.")
        chunks = Planner(t).chunks([("head", "Chapter One"), ("p", "It was a dark night. " * 30)])
        self.assertEqual(chunks[0]["ph"], "Chapter One."); self.assertTrue(all(len(c["ph"]) <= 400 for c in chunks)); self.assertIn("dark night", chunks[1]["ph"])

    def test_synth_uses_the_runtime_as_documented(self):
        calls = []
        class TTS:
            sample_rate = 24000
            def __init__(self, *a, **k): calls.append(("TTS", a, k))
            def add_voice(self, name, path): calls.append(("add_voice", name, os.path.basename(path)))
            def synth(self, text, *, voice=None): calls.append(("synth", text, voice)); return [0.0] * 2400
        fake = types.SimpleNamespace(TTS=TTS, set_num_threads=lambda n: calls.append(("threads", n)))
        with mock.patch.dict(sys.modules, ptts=fake), mock.patch.object(phonon, "cpu_problem", return_value=None):
            s = phonon.Synth(); a = s("Hello there.", "hugh")
        self.assertEqual((a.dtype, a.shape, s.where.split(" ")[0]), (np.float32, (2400,), "CPU"))
        self.assertEqual(calls[1], ("TTS", (phonon.DIR,), dict(device="cpu", lang="en")))
        self.assertIn(("add_voice", "Hugh", "YyKcxPG7iIgS3jsK.safetensors"), calls); self.assertNotIn("Augustin", str(calls)); self.assertEqual(calls[-1], ("synth", "Hello there.", "Hugh"))


class Jobs(Base):
    def job(self, name, **st):
        d = os.path.join(settings.PROGRESS, "j"); os.makedirs(os.path.join(d, "source"), exist_ok=True)
        with open(os.path.join(d, "job.json"), "w") as f: json.dump(dict(file=name, **st), f)
        return Job(d)

    def test_voices_follow_the_model(self):
        j = self.job("x.epub", model="phonon")
        self.assertIn(j.pick_voice("Emma", "female", "phonon")[0], ["Everly", "Bryony", "Hadley"])
        self.assertEqual(j.pick_voice("Emma [Hugh]", "female", "phonon"), ("Hugh", "named in the file name"))
        self.assertIn(j.pick_voice("Emma [Hugh]", "female", "kokoro")[0], ["af_heart", "af_kore", "af_bella"])
        self.assertIn(j.pick_voice("Emma [male]", "female", "phonon")[0], ["Hugh", "Spencer", "Preston"])

    def test_claim_keeps_the_switch_at_pickup(self):
        settings.set_model("phonon")
        for n in ("a.txt", "b [kokoro].txt"):
            with open(os.path.join(settings.INPUT, n), "w") as f: f.write("x")
        got = {}
        for n in ("a.txt", "b [kokoro].txt"):
            d = worker.claim(os.path.join(settings.INPUT, n)); got[n] = json.load(open(os.path.join(d, "job.json")))["model"]
        self.assertEqual(got, {"a.txt": "phonon", "b [kokoro].txt": "kokoro"})

    def test_finished_names_carry_the_model(self):
        d = os.path.join(settings.PROGRESS, "x"); os.makedirs(os.path.join(d, "result"))
        open(os.path.join(d, "result", "Emma (Phonon).m4b"), "w").close()
        json.dump(dict(title="Emma", author="Jane Austen", cover="", model="phonon"), open(os.path.join(d, "plan.json"), "w"))
        with mock.patch.dict(settings.DEFAULTS, keep_original=False): settings._seen[:] = [None, None]; worker.finish(d, dict(file="Emma.epub"))
        self.assertEqual(os.listdir(settings.OUTPUT), ["Jane Austen - Emma (Phonon)"])

    def test_report_names_the_model(self):
        j = self.job("x.epub"); os.makedirs(os.path.join(j.dir, "result")); out = os.path.join(j.dir, "result", "Emma (Phonon).m4b"); open(out, "wb").close()
        plan = dict(title="Emma", author="Jane Austen", translator="", model="phonon", model_note="", voice="Hugh", voice_reason="named in the file name", authors=[], kept_chars=9, source_chars=10,
                    shrunk=[], copyrighted=False, has_translator=False, skipped=[], notes_removed=0, unknown=None)
        j.report(plan, dict(pieces=1, redone=0, odd=[]), dict(duration=60.0, chapters=1, peak="-2.0", problems=[]), [(0, 100, "One")], out)
        text = open(os.path.join(j.dir, "result", "report.txt"), encoding="utf-8").read()
        self.assertIn("Model      Phonon 31M\n", text); self.assertIn("not tracked: Phonon", text)
        self.assertEqual(dashboard.report(os.path.join(j.dir, "result"))["model"], "Phonon")


class Page(Base):
    def setUp(self):
        super().setUp()
        self.s = dashboard.start(worker.Watcher().candidates, lambda: None, port=0); self.addCleanup(self.s.server_close); self.addCleanup(self.s.shutdown)

    def post(self, body, kind="application/json", origin=None):
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", self.s.server_address[1], timeout=5)
        h = {"Content-Type": kind, **({"Origin": origin} if origin else {})}
        c.request("POST", "/model", body=body if isinstance(body, bytes) else json.dumps(body).encode(), headers=h); r = c.getresponse(); b = r.read(); c.close()
        return r.status, b

    def test_switch_over_http(self):
        with mock.patch.object(phonon, "cpu_problem", return_value=None):
            self.assertEqual(self.post(dict(model="phonon"), origin=f"http://127.0.0.1:{self.s.server_address[1]}")[0], 200)
            self.assertEqual(settings.get_model(), "phonon")
            self.assertEqual(self.post(dict(model="kokoro"))[0], 200); self.assertEqual(settings.get_model(), "kokoro")
            self.assertEqual(self.post(dict(model="phonon"), origin="http://evil.example")[0], 403)
            self.assertEqual(self.post(dict(model="phonon"), kind="text/plain")[0], 415)
            self.assertEqual(self.post(dict(model="other"))[0], 400); self.assertEqual(self.post(b"{")[0], 400)
        self.assertEqual(settings.get_model(), "kokoro")
        with mock.patch.object(phonon, "cpu_problem", return_value="no AVX2"):
            code, body = self.post(dict(model="phonon")); self.assertEqual((code, body), (409, b"no AVX2"))
            m = {x["id"]: x for x in dashboard.models()}; self.assertEqual((m["kokoro"]["problem"], m["phonon"]["problem"]), (None, "no AVX2"))

    def test_queue_and_done_show_the_model(self):
        settings.set_model("phonon")
        for n in ("a.txt", "b [bm_fable].txt"):
            with open(os.path.join(settings.INPUT, n), "w") as f: f.write("x")
        d = os.path.join(settings.OUTPUT, "Old - Book"); os.makedirs(d); open(os.path.join(d, "Book.m4b"), "w").close()
        with open(os.path.join(d, "report.txt"), "w", encoding="utf-8") as f: f.write("Book\nby Old\n\nLength     1:00:00, 1 chapters, 9 MB\nVoice      am_puck (x)\nAuthor     Old\nMade with  audiobook-maker 1.1.1, Kokoro-82M, GPU\n")
        s = dashboard.state(worker.Watcher().candidates, lambda: None)
        self.assertEqual(sorted((q["name"], q["model"]) for q in s["queue"]), [("a.txt", "Phonon"), ("b [bm_fable].txt", "Kokoro")])
        self.assertEqual((s["model"], s["done"][0]["model"]), ("phonon", "Kokoro"))


if __name__ == "__main__": unittest.main()
