"""One-minute voice samples, all reading the same text, for the dashboard. The server records them itself while no book is
being read (config/samples/...), so they need no download and follow whatever voices the image has."""
import logging, os, subprocess, sys, time
import numpy as np
from . import phonon, settings

log = logging.getLogger("samples")
VERSION = 1                                 # raise when TEXT changes, so the samples are recorded again
TEXT = [  # Pride and Prejudice, chapter 1 (public domain): narration and dialogue, about a minute
    ("p", "It is a truth universally acknowledged, that a single man in possession of a good fortune, must be in want of a wife."),
    ("p", "However little known the feelings or views of such a man may be on his first entering a neighbourhood, this truth is so well fixed in the minds "
          "of the surrounding families, that he is considered as the rightful property of some one or other of their daughters."),
    ("p", "“My dear Mr. Bennet,” said his lady to him one day, “have you heard that Netherfield Park is let at last?”"),
    ("p", "Mr. Bennet replied that he had not."),
    ("p", "“But it is,” returned she; “for Mrs. Long has just been here, and she told me all about it.”"),
    ("p", "Mr. Bennet made no answer."),
    ("p", "“Do not you want to know who has taken it?” cried his wife impatiently."),
    ("p", "“You want to tell me, and I have no objection to hearing it.”"),
    ("p", "This was invitation enough."),
]


def path(model, voice): return os.path.join(settings.CONFIG, "samples", f"v{VERSION}", model, voice + ".mp3")


def missing(model): return [v for v in settings.available_voices(model) if not os.path.exists(path(model, v))]


def record(model, make_synth=None):
    """records every missing sample of one model (python -m app samples <model>); each file appears only when complete"""
    from .job import FFMPEG
    from .speech import SR, Phonemizer, Planner, Synth, load_vocab, trim
    todo = missing(model)
    if not todo: return 0
    synth = (make_synth or (phonon.Synth if model == "phonon" else Synth))(settings.load()["device"])
    planners = {}
    for n, voice in enumerate(todo, 1):
        t0 = time.time()
        key = "phonon" if model == "phonon" else ("british" if voice[0] == "b" else "american")
        if key not in planners: planners[key] = Planner(phonon.Text() if model == "phonon" else Phonemizer(key == "british", [t for _, t in TEXT], load_vocab()))
        chunks = planners[key].chunks(TEXT)
        waves = synth.many([c["ph"] for c in chunks], voice) if hasattr(synth, "many") else [synth(c["ph"], voice) for c in chunks]      # Phonon: one batch
        w = np.concatenate([np.concatenate([trim(x), np.zeros(int(c["pause"] * SR), np.float32)]) for c, x in zip(chunks, waves)])
        out = path(model, voice); os.makedirs(os.path.dirname(out), exist_ok=True); tmp = out[:-4] + ".tmp.mp3"
        subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-f", "f32le", "-ar", str(SR), "-ac", "1", "-i", "-", "-af", "loudnorm=I=-18:TP=-2:LRA=11", "-ar", str(SR), "-b:a", "64k", tmp],
                       input=np.clip(w, -1, 1).astype(np.float32).tobytes(), check=True)
        os.replace(tmp, out)
        print(f"sample {n}/{len(todo)}: {settings.MODELS[model][0]} {voice}, {len(w) / SR:.0f} s in {time.time() - t0:.0f} s", flush=True)
    return 0


class Recorder:
    """runs 'python -m app samples <model>' beside the watcher while it has nothing to do; a book always comes first"""

    def __init__(self, python_for): self.proc, self.model, self.python_for, self.failures = None, None, python_for, {}

    def idle(self):
        if self.proc is not None:
            if self.proc.poll() is None: return
            if self.proc.returncode: self.failures[self.model] = self.failures.get(self.model, 0) + 1; log.warning("recording %s samples failed (see config/samples/log.txt)", self.model)
            self.proc = None
        for m in settings.MODELS:
            if self.failures.get(m, 0) >= 2 or (m == "phonon" and phonon.problem()) or not missing(m): continue
            os.makedirs(os.path.join(settings.CONFIG, "samples"), exist_ok=True)
            with open(os.path.join(settings.CONFIG, "samples", "log.txt"), "a", encoding="utf-8") as lg:
                self.proc = subprocess.Popen([self.python_for(m), "-u", "-m", "app", "samples", m], stdout=lg, stderr=subprocess.STDOUT, cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            self.model = m; log.info("recording %d %s voice samples while there is nothing to read", len(missing(m)), settings.MODELS[m][0]); return

    def busy(self):
        """a book is waiting: stop recording at once (what is finished is kept)"""
        if self.proc is None: return
        if self.proc.poll() is None:
            self.proc.terminate()
            try: self.proc.wait(20)
            except subprocess.TimeoutExpired: self.proc.kill(); self.proc.wait()
        self.proc = None

    stop = busy
