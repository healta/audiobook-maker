"""The second voice model (Phonon), the dashboard's model and voice choice, and the voice samples, without either model installed."""
import http.client, json, logging, os, shutil, sys, tempfile, types, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np
from app import dashboard, phonon, samples, settings, worker
from app.job import Job
from app.speech import Planner

VOICES = [dict(name="Hugh", voice_id="YyKcxPG7iIgS3jsK", locale="en-gb", gender="male"), dict(name="Everly", voice_id="vjFyp2BcCyTlUmYb", locale="en-us", gender="female"),
          dict(name="Elodie-Rose", voice_id="y9bQqIDnyxwqK01t", locale="en-gb", gender="female"), dict(name="Augustin", voice_id="Tek4tJXiX6_yvXq7", locale="fr-fr", gender="male")]
KOKORO = ["af_heart", "am_michael", "bm_fable"]


def put(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb" if isinstance(data, bytes) else "w", encoding=None if isinstance(data, bytes) else "utf-8") as f: f.write(data if isinstance(data, (bytes, str)) else json.dumps(data))


def get(path):
    with open(path, encoding="utf-8") as f: return f.read()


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
        for n in ("model.safetensors", "python", "engine.py"): open(os.path.join(d, n), "wb").close()
        for name, value in (("DIR", d), ("PYTHON", os.path.join(d, "python")), ("ENGINE", os.path.join(d, "engine.py"))):
            p = mock.patch.object(phonon, name, value); p.start(); self.addCleanup(p.stop)
        real = settings.available_voices
        p = mock.patch.object(settings, "available_voices", lambda model="kokoro": list(KOKORO) if model == "kokoro" else real(model)); p.start(); self.addCleanup(p.stop)


class Choice(Base):
    def test_model_and_voice(self):
        self.assertEqual(settings.get_choice(), dict(model="kokoro", voice=dict(kokoro="auto", phonon="auto")))
        settings.set_choice(model="phonon", voice="hugh"); settings.set_choice(model="kokoro", voice="bm_fable")
        self.assertEqual(settings.get_choice(), dict(model="kokoro", voice=dict(kokoro="bm_fable", phonon="Hugh")))
        settings.set_choice(model="phonon"); self.assertEqual((settings.get_model(), settings.chosen_voice("phonon")), ("phonon", "Hugh"))   # each model keeps its voice
        for bad in (dict(model="other"), dict(voice="Nobody"), dict(voice="Augustin")):
            with self.assertRaises(ValueError): settings.set_choice(**bad)
        settings.set_choice(voice="auto"); self.assertIsNone(settings.chosen_voice("phonon"))

    def test_older_switch_file_is_read(self):
        with open(os.path.join(settings.CONFIG, "model.txt"), "w") as f: f.write("phonon\n")
        self.assertEqual(settings.get_model(), "phonon")
        with open(os.path.join(settings.CONFIG, "choice.json"), "w") as f: f.write("[")
        self.assertEqual(settings.get_model(), "phonon")

    def test_file_name_beats_buttons(self):
        settings.set_choice(model="phonon", voice="Hugh")
        self.assertEqual([settings.model_for(x) for x in ("Emma.epub", "Emma [kokoro].epub", "Emma [bm_fable].epub", "Emma [everly].epub")], ["phonon", "kokoro", "kokoro", "phonon"])
        self.assertEqual([settings.voice_for(x, "phonon") for x in ("Emma.epub", "Emma [female].epub", "Emma [Everly].epub")], ["Hugh", None, None])
        self.assertEqual(settings.strip_tags("Emma [hugh] [1815]"), "Emma [1815]")

    def test_english_phonon_voices_only(self):
        self.assertEqual(settings.available_voices("phonon"), ["Elodie-Rose", "Everly", "Hugh"])
        with open(os.path.join(settings.CONFIG, "config.yaml"), "w") as f: f.write("phonon_voices:\n  male: [hugh, Nobody]\n  female: Everly\n")
        self.assertEqual(settings.load()["phonon_voices"], dict(male=["Hugh"], female=["Everly"]))

    def test_phonon_needs_its_python(self):
        self.assertIsNone(phonon.problem())
        os.remove(phonon.PYTHON); self.assertIn("not part", phonon.problem())


class Text(Base):
    def test_numbers_in_words(self):
        for a, b in (("In 1815 he paid £5.50 for 3 hats.", "In eighteen fifteen he paid five pounds fifty for three hats."),
                     ("On the 21st, at 10:30, 1,250 men", "On the twenty-first, at ten thirty, one thousand two hundred and fifty men"),
                     ("$1 and 2.5% of 1900 and 2007 and 1066 and 4:05", "one dollar and two point five percent of nineteen hundred and two thousand and seven and one thousand and sixty-six and four oh five"),
                     ("the 100th day, 12th of May, room B12", "the one hundredth day, twelfth of May, room B12"), ("1805, 2024", "eighteen oh five, twenty twenty-four")):
            with self.subTest(a): self.assertEqual(phonon.spell_numbers(a), b)

    def test_text_for_phonon(self):
        t = phonon.Text({"Siobhan": "Shivawn", "Cthulhu": "/kəθˈulu/", "": "x"})
        self.assertEqual(t("Siobhan's  cat met Cthulhu o' the deep, 'twas 1815."), "Shivawn's cat met Cthulhu of the deep, twas eighteen fifteen.")
        chunks = Planner(t).chunks([("head", "Chapter One"), ("p", "It was a dark night. " * 30)])
        self.assertEqual(chunks[0]["ph"], "Chapter One."); self.assertTrue(all(len(c["ph"]) <= 400 for c in chunks)); self.assertIn("dark night", chunks[1]["ph"])

    def test_synth_drives_the_engine(self):
        calls = []
        class Engine:
            def __init__(self, d, device): calls.append(("Engine", d, device))
            def add_voice(self, name, path): calls.append(("add_voice", name, os.path.basename(path)))
            def many(self, texts, voice): calls.append(("say", texts, voice)); return [np.zeros(2400, np.float32) for _ in texts]
        torch = types.SimpleNamespace(cuda=types.SimpleNamespace(OutOfMemoryError=MemoryError), set_num_threads=lambda n: None)
        with mock.patch.object(phonon, "load_engine", return_value=types.SimpleNamespace(Engine=Engine)), mock.patch.dict(sys.modules, torch=torch), \
             mock.patch("app.speech.pick_device", return_value=("cpu", "CPU (test)")):
            s = phonon.Synth(); a = s("Hello there.", "hugh")
        self.assertEqual((a.dtype, a.shape, s.where), (np.float32, (2400,), "CPU (test)"))
        self.assertEqual(calls[0], ("Engine", phonon.DIR, "cpu")); self.assertIn(("add_voice", "Hugh", "YyKcxPG7iIgS3jsK.safetensors"), calls)
        self.assertNotIn("Augustin", str(calls)); self.assertEqual(calls[-1], ("say", ["Hello there."], "Hugh"))
        self.assertEqual(len(s.many(["One.", "Two.", "Three."], "Everly")), 3); self.assertEqual(calls[-1], ("say", ["One.", "Two.", "Three."], "Everly"))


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
        j = self.job("x.epub", model="phonon", chosen_voice="Elodie-Rose")
        self.assertEqual(j.pick_voice("Emma", "male", "phonon"), ("Elodie-Rose", "chosen on the dashboard"))

    def test_phonon_reads_in_batches(self):
        j = self.job("x.epub", model="phonon"); calls = []
        class Batched:
            where = "GPU (test)"
            def many(self, texts, voice, speed=1.0):
                calls.append(len(texts))
                if len(texts) > 4: raise MemoryError("the GPU ran out of memory")
                return [np.full(int(24000 * len(t) / 20), 0.1 * (i + 1), np.float32) for i, t in enumerate(texts)]
            def __call__(self, text, voice, speed=1.0): return self.many([text], voice)[0]
        plan = dict(title="x", voice="Hugh", speed=1.0, model="phonon", chapters=[dict(title="One", chunks=[dict(ph=f"Sentence number {i} is here.", pause=0.3, text="") for i in range(11)])])
        from app.job import Lazy
        with mock.patch.dict(os.environ, PHONON_BATCH="8"): j.narrate(plan, Lazy(lambda d: Batched(), "auto"))
        self.assertEqual(calls, [8, 4, 4, 3])                # 8 was too many for the "GPU", so 4 and 4, then the last 3
        self.assertEqual(len(os.listdir(os.path.join(j.dir, "chunks", "0000"))), 11)

    def test_claim_keeps_the_buttons_at_pickup(self):
        settings.set_choice(model="phonon", voice="Hugh")
        for n in ("a.txt", "b [kokoro].txt", "c [female].txt"):
            with open(os.path.join(settings.INPUT, n), "w") as f: f.write("x")
        got = {}
        for n in ("a.txt", "b [kokoro].txt", "c [female].txt"):
            st = json.loads(get(os.path.join(worker.claim(os.path.join(settings.INPUT, n)), "job.json"))); got[n] = (st["model"], st["chosen_voice"])
        self.assertEqual(got, {"a.txt": ("phonon", "Hugh"), "b [kokoro].txt": ("kokoro", None), "c [female].txt": ("phonon", None)})

    def test_phonon_books_run_in_phonons_python(self):
        a = self.job("a.txt", model="phonon").dir
        self.assertEqual(worker.python_for(a), phonon.PYTHON)
        put(os.path.join(a, "plan.json"), dict(model="kokoro")); self.assertEqual(worker.python_for(a), sys.executable)    # the plan has the last word
        os.remove(os.path.join(a, "plan.json")); os.remove(phonon.PYTHON); self.assertEqual(worker.python_for(a), sys.executable)

    def test_finished_names_carry_the_model(self):
        d = os.path.join(settings.PROGRESS, "x"); os.makedirs(os.path.join(d, "result"))
        open(os.path.join(d, "result", "Emma (Phonon).m4b"), "w").close()
        put(os.path.join(d, "plan.json"), dict(title="Emma", author="Jane Austen", cover="", model="phonon"))
        with mock.patch.dict(settings.DEFAULTS, keep_original=False): settings._seen[:] = [None, None]; worker.finish(d, dict(file="Emma.epub"))
        self.assertEqual(os.listdir(settings.OUTPUT), ["Jane Austen - Emma (Phonon)"])

    def test_report_names_the_model(self):
        j = self.job("x.epub"); os.makedirs(os.path.join(j.dir, "result")); out = os.path.join(j.dir, "result", "Emma (Phonon).m4b"); open(out, "wb").close()
        plan = dict(title="Emma", author="Jane Austen", translator="", model="phonon", model_note="", voice="Hugh", voice_reason="chosen on the dashboard", authors=[], kept_chars=9, source_chars=10,
                    shrunk=[], copyrighted=False, has_translator=False, skipped=[], notes_removed=0, unknown=None)
        j.report(plan, dict(pieces=1, redone=0, odd=[]), dict(duration=60.0, chapters=1, peak="-2.0", problems=[]), [(0, 100, "One")], out)
        text = get(os.path.join(j.dir, "result", "report.txt"))
        self.assertIn("Model      Phonon 31M\n", text); self.assertIn("not tracked: Phonon", text)
        self.assertEqual(dashboard.report(os.path.join(j.dir, "result"))["model"], "Phonon")


class Samples(Base):
    def test_recorded_only_when_idle(self):
        self.assertEqual(samples.missing("phonon"), ["Elodie-Rose", "Everly", "Hugh"])
        started = []
        class Proc:
            returncode = None
            def __init__(self, cmd, **k): started.append(cmd); self.done = False
            def poll(self): return 0 if self.done else None
            def terminate(self): self.done = True
            def wait(self, *a): return 0
        r = samples.Recorder(worker.python_for_model)
        with mock.patch("subprocess.Popen", Proc):
            r.idle(); self.assertEqual(started[-1][-3:], ["app", "samples", "kokoro"])
            r.idle(); self.assertEqual(len(started), 1)                      # still running: nothing new
            r.busy(); self.assertIsNone(r.proc)                              # a book arrived
            for v in KOKORO: put(samples.path("kokoro", v), "x")
            r.idle(); self.assertEqual(started[-1][0], phonon.PYTHON); self.assertEqual(started[-1][-1], "phonon")

    def test_samples_on_the_page(self):
        put(samples.path("phonon", "Hugh"), b"ID3 sample")
        m = {x["id"]: x for x in dashboard.models()}
        self.assertEqual([(v["name"], v["gender"], v["accent"], v["sample"]) for v in m["phonon"]["voices"]],
                         [("Everly", "female", "American", False), ("Elodie-Rose", "female", "British", False), ("Hugh", "male", "British", True)])
        self.assertEqual([v["name"] for v in m["kokoro"]["voices"]], ["af_heart", "am_michael", "bm_fable"])
        self.assertEqual([v["label"] for v in m["kokoro"]["voices"]], ["Heart", "Michael", "Fable"])


class Page(Base):
    def setUp(self):
        super().setUp()
        self.s = dashboard.start(worker.Watcher().candidates, lambda: None, port=0); self.addCleanup(self.s.server_close); self.addCleanup(self.s.shutdown)

    def call(self, method, path, body=None, kind="application/json", origin=None):
        c = http.client.HTTPConnection("127.0.0.1", self.s.server_address[1], timeout=5)
        h = {"Content-Type": kind, **({"Origin": origin} if origin else {})}
        c.request(method, path, body=None if body is None else body if isinstance(body, bytes) else json.dumps(body).encode(), headers=h); r = c.getresponse(); b = r.read(); c.close()
        return r.status, b

    def test_buttons_over_http(self):
        own = f"http://127.0.0.1:{self.s.server_address[1]}"
        self.assertEqual(self.call("POST", "/choice", dict(model="phonon", voice="hugh"), origin=own)[0], 200)
        self.assertEqual(settings.get_choice()["voice"]["phonon"], "Hugh")
        self.assertEqual(self.call("POST", "/choice", dict(model="kokoro"))[0], 200); self.assertEqual(settings.get_model(), "kokoro")
        self.assertEqual(self.call("POST", "/choice", dict(voice="Hugh"))[0], 400)                          # not a Kokoro voice
        self.assertEqual(self.call("POST", "/choice", dict(model="phonon"), origin="http://evil.example")[0], 403)
        self.assertEqual(self.call("POST", "/choice", dict(model="phonon"), kind="text/plain")[0], 415)
        self.assertEqual(self.call("POST", "/choice", b"{")[0], 400); self.assertEqual(self.call("POST", "/model", dict(model="phonon"))[0], 404)
        self.assertEqual(settings.get_model(), "kokoro")
        with mock.patch.object(phonon, "problem", return_value="not in this image"):
            self.assertEqual(self.call("POST", "/choice", dict(model="phonon")), (409, b"not in this image"))

    def test_actions_go_to_the_worker(self):
        got = []; s = dashboard.start(worker.Watcher().candidates, lambda: None, port=0, act=lambda a, t: got.append((a, t))); self.addCleanup(s.server_close); self.addCleanup(s.shutdown)
        def post(body):
            c = http.client.HTTPConnection("127.0.0.1", s.server_address[1], timeout=5); c.request("POST", "/action", body=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
            r = c.getresponse(); r.read(); c.close(); return r.status
        self.assertEqual([post(b) for b in (dict(action="pause", id="Emma"), dict(action="cancel-file", id="a/b.txt"), dict(action="delete", id="x"), dict(action="pause", id=""), dict(action="pause"))], [202, 202, 400, 400, 400])
        self.assertEqual(got, [("pause", "Emma"), ("cancel-file", "a/b.txt")])
        self.assertEqual(self.call("POST", "/action", dict(action="pause", id="Emma"))[0], 400)        # this page was started without a worker

    def test_sample_files(self):
        put(samples.path("phonon", "Hugh"), b"ID3 sample")
        self.assertEqual(self.call("GET", "/samples/phonon/Hugh.mp3"), (200, b"ID3 sample"))
        for p in ("/samples/phonon/Everly.mp3", "/samples/phonon/Nobody.mp3", "/samples/other/Hugh.mp3", "/samples/phonon/..%2f..%2fconfig.mp3", "/samples/phonon/Hugh.wav"):
            self.assertEqual(self.call("GET", p)[0], 404, p)

    def test_queue_shows_model_and_voice(self):
        settings.set_choice(model="phonon", voice="Hugh")
        for n in ("a.txt", "b [bm_fable].txt", "c [female].txt"):
            with open(os.path.join(settings.INPUT, n), "w") as f: f.write("x")
        d = os.path.join(settings.OUTPUT, "Old - Book"); os.makedirs(d); open(os.path.join(d, "Book.m4b"), "w").close()
        with open(os.path.join(d, "report.txt"), "w", encoding="utf-8") as f: f.write("Book\nby Old\n\nLength     1:00:00, 1 chapters, 9 MB\nVoice      am_puck (x)\nAuthor     Old\nMade with  audiobook-maker 1.1.1, Kokoro-82M, GPU\n")
        s = dashboard.state(worker.Watcher().candidates, lambda: None)
        self.assertEqual(sorted((q["name"], q["model"], q["voice"]) for q in s["queue"]), [("a.txt", "Phonon", "Hugh"), ("b [bm_fable].txt", "Kokoro", "bm_fable"), ("c [female].txt", "Phonon", "")])
        self.assertEqual((s["model"], s["done"][0]["model"]), ("phonon", "Kokoro"))


if __name__ == "__main__": unittest.main()
