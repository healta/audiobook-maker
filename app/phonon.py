"""Phonon 31M (Gradium), the second voice model. It reads plain text and runs through Hugging Face Transformers and PyTorch,
on the GPU when one works. It needs a newer Transformers than Kokoro, so its books run in the image's second Python
(/opt/phonon, see phonon_engine.py); Kokoro and its libraries are not involved."""
import gc, importlib.util, json, logging, os, re, time
from .speech import MODELS, SR, Phonemizer

log = logging.getLogger("phonon")
DIR = os.path.join(MODELS, "phonon")
PYTHON = os.environ.get("PHONON_PYTHON", "/opt/phonon/bin/python")
ENGINE = os.environ.get("PHONON_ENGINE", "/opt/phonon/engine.py")
ENGLISH = ("en-us", "en-gb")


def problem():
    """None if Phonon can be used here, otherwise why not"""
    if not os.path.exists(os.path.join(DIR, "model.safetensors")) or not os.path.exists(PYTHON) or not os.path.exists(ENGINE): return "Phonon is not part of this image"
    return None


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


# ------------------------------------------------------------ numbers in words (Kokoro's pronunciation library does this for Kokoro; Phonon reads digits as they are)
ONES = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()
SCALES = [(10 ** 12, "trillion"), (10 ** 9, "billion"), (10 ** 6, "million"), (1000, "thousand")]


def words(n):
    if n < 20: return ONES[n]
    if n < 100: return TENS[n // 10] + ("-" + ONES[n % 10] if n % 10 else "")
    if n < 1000: return ONES[n // 100] + " hundred" + (" and " + words(n % 100) if n % 100 else "")
    for size, name in SCALES:
        if n >= size:
            rest = n % size
            return words(n // size) + " " + name + ("" if not rest else (" and " if rest < 100 else ", " if rest >= 1000 else " ") + words(rest))
    return str(n)


def year(n):
    """1815 -> eighteen fifteen, 1900 -> nineteen hundred, 2005 -> two thousand and five, 1805 -> eighteen oh five"""
    if 2000 <= n <= 2009: return words(n)
    hi, lo = divmod(n, 100)
    return words(hi) + (" hundred" if lo == 0 else " oh " + ONES[lo] if lo < 10 else " " + words(lo))


def ordinal(n):
    w = words(n); head, last = re.match(r"(.*?)([a-z]+)$", w).groups()
    special = {"one": "first", "two": "second", "three": "third", "five": "fifth", "eight": "eighth", "nine": "ninth", "twelve": "twelfth"}
    return head + (special.get(last) or (last[:-1] + "ieth" if last.endswith("y") else last + "th"))


def spell_numbers(t):
    def num(s): return int(s.replace(",", ""))
    t = re.sub(r"([£$])\s?(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d\d))?\b", lambda m: words(num(m.group(2))) + (" pound" if m.group(1) == "£" else " dollar") + ("" if num(m.group(2)) == 1 else "s")
               + (f" {words(int(m.group(3)))}" + ("" if m.group(1) == "£" else " cents") if m.group(3) and int(m.group(3)) else ""), t)
    t = re.sub(r"\b(\d+(?:\.\d+)?)\s?%", lambda m: m.group(1) + " percent", t)
    t = re.sub(r"\b(\d+)(?:st|nd|rd|th)\b", lambda m: ordinal(int(m.group(1))), t)
    t = re.sub(r"\b([01]?\d|2[0-3]):([0-5]\d)\b", lambda m: words(int(m.group(1))) + (" o'clock" if m.group(2) == "00" else " oh " + ONES[int(m.group(2))] if m.group(2)[0] == "0" else " " + words(int(m.group(2)))), t)
    t = re.sub(r"\b(\d+)\.(\d+)\b", lambda m: words(int(m.group(1))) + " point " + " ".join(ONES[int(d)] for d in m.group(2)), t)
    t = re.sub(r"\b\d{1,3}(?:,\d{3})+\b", lambda m: words(num(m.group(0))), t)
    t = re.sub(r"\b\d+\b", lambda m: year(int(m.group(0))) if len(m.group(0)) == 4 and 1100 <= int(m.group(0)) <= 2099 and m.group(0)[0] != "0" else words(int(m.group(0))) if len(m.group(0)) <= 15 else " ".join(ONES[int(d)] for d in m.group(0)), t)
    return t


class Text:
    """what Phonon is given for a piece of the book: the cleaned text, with the user's respellings, old elisions spelled out and
    numbers in words (the phoneme spellings in lexicon.yaml are Kokoro's and are left out)"""

    def __init__(self, user_lexicon=None):
        self.respell = {}
        for w, p in (user_lexicon or {}).items():
            w, p = str(w).strip(), str(p).strip()
            if w and p and not (p.startswith("/") and p.endswith("/")): self.respell[w] = p
        self.re = re.compile(r"(?<!\w)(" + "|".join(sorted(map(re.escape, self.respell), key=len, reverse=True)) + r")(?=('s)?(?!\w))") if self.respell else None

    def __call__(self, t):
        if self.re: t = self.re.sub(lambda m: self.respell[m.group(1)], t)
        for a, b in Phonemizer.ELIDE: t = a.sub(b, t)
        return re.sub(r"\s+", " ", spell_numbers(t)).strip()


def load_engine():
    spec = importlib.util.spec_from_file_location("phonon_engine", ENGINE); mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    return mod


class Synth:
    """same use as speech.Synth: synth(text, voice) -> float32 audio at 24 kHz. Runs in Phonon's own Python."""

    def __init__(self, device="auto", models=MODELS):
        why = problem()
        if why: raise RuntimeError(why)
        import torch
        from .speech import pick_device
        self.torch = torch
        self.device, self.where = pick_device(device)
        if self.device == "cpu": torch.set_num_threads(max(1, int(os.environ.get("CPU_THREADS") or os.cpu_count() or 1)))
        t0 = time.time()
        self.engine = load_engine().Engine(DIR, self.device)
        self.names = {}
        for name, v in voices().items():
            self.engine.add_voice(name, os.path.join(DIR, "voices", f"{v['voice_id']}.safetensors")); self.names[name.lower()] = name
        log.info("Phonon ready on %s in %.1f s", self.where, time.time() - t0)

    def __call__(self, text, voice, speed=1.0): return self.many([text], voice, speed)[0]

    def many(self, texts, voice, speed=1.0):
        """several pieces in one batch (much faster on a GPU than one by one). speed is a Kokoro setting and is not used here"""
        try: return self.engine.many(texts, self.names.get(voice.lower(), voice))
        except self.torch.cuda.OutOfMemoryError: pass
        # only out here, after the error (which holds on to the failed attempt's tensors) is gone, can that memory be released;
        # otherwise the smaller retry runs out of memory too
        gc.collect(); self.torch.cuda.empty_cache()
        raise MemoryError("the GPU ran out of memory")
