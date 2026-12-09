"""Phonon 31M (Gradium), the second voice model. It reads plain text (it says numbers and abbreviations itself) and runs on
the processor through Gradium's ptts runtime, which needs AVX2, FMA and F16C. Kokoro and its libraries are not involved."""
import json, logging, os, re, time
import numpy as np
from .speech import MODELS, SR, Phonemizer

log = logging.getLogger("phonon")
DIR = os.path.join(MODELS, "phonon")
ENGLISH = ("en-us", "en-gb")


def cpu_problem(cpuinfo="/proc/cpuinfo"):
    """None if this processor can run the ptts runtime, otherwise why not (checked before loading it: a missing
    instruction would kill the process instead of raising an error)"""
    try:
        with open(cpuinfo, encoding="utf-8", errors="replace") as f: flags = next((l.split(":", 1)[1].split() for l in f if l.startswith("flags")), None)
    except OSError: return None                 # not Linux: let the runtime decide
    if flags is None: return None
    missing = [x.upper() for x in ("avx2", "fma", "f16c") if x not in flags]
    return f"the server's processor lacks {', '.join(missing)}, which Phonon needs" if missing else None


def problem():
    """None if Phonon can be used here, otherwise why not"""
    if not os.path.exists(os.path.join(DIR, "model.safetensors")): return "Phonon is not part of this image"
    return cpu_problem()


def voices():
    """the English voices in the image: name -> what the voice catalogue says about it (gender, locale, age, description)"""
    out = {}
    try:
        with open(os.path.join(DIR, "voices.jsonl"), encoding="utf-8") as f:
            for line in f:
                if not line.strip(): continue
                v = json.loads(line)
                if v.get("locale") in ENGLISH and os.path.exists(os.path.join(DIR, "voices", f"{v.get('voice_id')}.safetensors")): out[v["name"]] = v
    except (OSError, ValueError, KeyError): pass
    return out


class Text:
    """what Phonon is given for a piece of the book: the cleaned text, with the user's respellings and old elisions spelled out
    (the phoneme spellings in lexicon.yaml are Kokoro's and are left out)"""

    def __init__(self, user_lexicon=None):
        self.respell = {}
        for w, p in (user_lexicon or {}).items():
            w, p = str(w).strip(), str(p).strip()
            if w and p and not (p.startswith("/") and p.endswith("/")): self.respell[w] = p
        self.re = re.compile(r"(?<!\w)(" + "|".join(sorted(map(re.escape, self.respell), key=len, reverse=True)) + r")(?=('s)?(?!\w))") if self.respell else None

    def __call__(self, t):
        if self.re: t = self.re.sub(lambda m: self.respell[m.group(1)], t)
        for a, b in Phonemizer.ELIDE: t = a.sub(b, t)
        return re.sub(r"\s+", " ", t).strip()


class Synth:
    """same use as speech.Synth: synth(text, voice) -> float32 audio at 24 kHz"""

    def __init__(self, device="auto", models=MODELS):
        why = problem()
        if why: raise RuntimeError(why)
        import ptts
        threads = int(os.environ.get("CPU_THREADS") or 0) or min(4, os.cpu_count() or 1)     # Gradium: a few threads beat one per core
        ptts.set_num_threads(threads)
        t0 = time.time()
        self.tts = ptts.TTS(DIR, device="cpu", lang="en")
        if self.tts.sample_rate != SR: raise RuntimeError(f"Phonon speaks at {self.tts.sample_rate} Hz, expected {SR}")
        self.names = {}
        for name, v in voices().items():
            self.tts.add_voice(name, os.path.join(DIR, "voices", f"{v['voice_id']}.safetensors")); self.names[name.lower()] = name
        self.device, self.where = "cpu", f"CPU ({threads} threads)"
        log.info("Phonon ready on %s in %.1f s", self.where, time.time() - t0)

    def __call__(self, text, voice, speed=1.0):
        """speed is a Kokoro setting and is not used here"""
        return np.asarray(self.tts.synth(text, voice=self.names.get(voice.lower(), voice)), dtype=np.float32).reshape(-1)
