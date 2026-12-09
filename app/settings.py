"""Folders and settings. The config file is created with comments on first start; anything left out falls back to the defaults."""
import json, logging, os, re, yaml

log = logging.getLogger("settings")
DATA = os.environ.get("DATA_DIR", "/data")
INPUT = os.environ.get("INPUT_DIR") or os.path.join(DATA, "input")
OUTPUT = os.environ.get("OUTPUT_DIR") or os.path.join(DATA, "output")
PROGRESS = os.environ.get("PROGRESS_DIR") or os.path.join(DATA, "in-progress")
CONFIG = os.environ.get("CONFIG_DIR") or os.path.join(DATA, "config")

# the voice models: id -> (short name used in file names, full name)
MODELS = {"kokoro": ("Kokoro", "Kokoro 82M"), "phonon": ("Phonon", "Phonon 31M")}

DEFAULTS = dict(
    voices=dict(male=["am_michael", "am_puck", "bm_fable"], female=["af_heart", "af_kore", "af_bella"]),
    phonon_voices=dict(male=["Hugh", "Spencer", "Preston"], female=["Everly", "Bryony", "Hadley"]),
    speed=1.0, device="auto", lookup_author=True, slavic_names="auto",
    intro="{title}. By {author}.", intro_translator="Translated by {translator}.", outro="The end.",
    bitrate="64k", loudness=-20, scan_every=15, settle_seconds=20, keep_original=True, max_attempts=3)
LISTS = ("voices", "phonon_voices")

TEMPLATE = """\
# Settings for the audiobook maker. Changes apply to the next book (no restart needed).
# Which voice model reads the next book is chosen on the dashboard.

# One voice from the matching list is picked at random for each book.
# If the author is unknown, or a book has both male and female authors, all voices take part.
voices:               # Kokoro
  male: [am_michael, am_puck, bm_fable]
  female: [af_heart, af_kore, af_bella]
phonon_voices:        # Phonon ('python -m app voices' lists all of them)
  male: [Hugh, Spencer, Preston]
  female: [Everly, Bryony, Hadley]

speed: 1.0            # Kokoro only: 0.8 slower ... 1.2 faster
device: auto          # auto = GPU if it works, otherwise CPU. Or force: cuda / cpu
lookup_author: true   # ask Wikidata whether the author is male or female (sends only the author's name)
slavic_names: auto    # Kokoro only: Russian-style reading of names; auto switches it on when a book has many

intro: "{title}. By {author}."
intro_translator: "Translated by {translator}."   # added only when the book names a translator
outro: "The end."     # "" for none

bitrate: 64k          # AAC, mono
loudness: -20         # LUFS
scan_every: 15        # seconds between looks at the input folder
settle_seconds: 20    # a file must stay unchanged this long before it is picked up
keep_original: true   # put the original book next to the finished audiobook
"""
AUTHORS_TEMPLATE = """\
# Your own say on authors, if the lookup gets one wrong or does not know. Example:
# George Sand: female
"""
LEXICON_TEMPLATE = """\
# Your own pronunciations. Either respell the word (used by both voice models)...
# Siobhan: Shivawn
# ...or give Kokoro phonemes between slashes (Kokoro only):
# Cthulhu: /kəθˈulu/
"""


def ensure():
    for d in (INPUT, OUTPUT, PROGRESS, CONFIG): os.makedirs(d, exist_ok=True)
    for name, text in (("config.yaml", TEMPLATE), ("authors.yaml", AUTHORS_TEMPLATE), ("lexicon.yaml", LEXICON_TEMPLATE)):
        p = os.path.join(CONFIG, name)
        if not os.path.exists(p):
            with open(p, "w", encoding="utf-8") as f: f.write(text)


def read_yaml(name):
    p = os.path.join(CONFIG, name)
    try:
        with open(p, encoding="utf-8-sig") as f: d = yaml.safe_load(f)
        if d is None: return {}
        if isinstance(d, dict): return d
        log.error("%s must be a list of 'name: value' lines; ignoring it", name)
    except FileNotFoundError: pass
    except (yaml.YAMLError, OSError, UnicodeDecodeError) as e: log.error("%s could not be read, ignoring it: %s", name, str(e).replace("\n", " "))
    return {}


def available_voices(model="kokoro"):
    if model == "phonon":
        from .phonon import voices
        return sorted(voices())
    from .speech import MODELS as DIR
    try: return sorted(f[:-3] for f in os.listdir(os.path.join(DIR, "voices")) if f.endswith(".pt"))
    except OSError: return []


# ------------------------------------------------------------ the dashboard's choice: which model reads the next book, and with which voice
def get_choice():
    """{"model": ..., "voice": {model: a voice name or "auto"}}; each model keeps its own voice. "auto" = by the author's gender"""
    try:
        with open(os.path.join(CONFIG, "choice.json"), encoding="utf-8") as f: d = json.load(f)
        if not isinstance(d, dict): d = {}
    except (OSError, ValueError): d = {}
    if "model" not in d:                    # 1.2.0 kept only the model, in model.txt
        try:
            with open(os.path.join(CONFIG, "model.txt"), encoding="utf-8") as f: d["model"] = f.read().strip().lower()
        except OSError: pass
    v = d.get("voice") if isinstance(d.get("voice"), dict) else {}
    return dict(model=d.get("model") if d.get("model") in MODELS else "kokoro", voice={m: str(v.get(m) or "auto") for m in MODELS})


def get_model(): return get_choice()["model"]


def chosen_voice(model):
    """the voice picked on the dashboard for this model, or None for "by the author's gender" (also when that voice is gone)"""
    v = get_choice()["voice"][model]
    have = {x.lower(): x for x in available_voices(model)}
    return have.get(v.lower()) if v != "auto" else None


def set_choice(model=None, voice=None):
    """model: switch to it; voice: for the (new) current model, a voice name or "auto". Raises ValueError for unknown ones."""
    c = get_choice()
    if model is not None:
        if model not in MODELS: raise ValueError(f"no such model: {model}")
        c["model"] = model
    if voice is not None:
        if voice != "auto":
            have = {x.lower(): x for x in available_voices(c["model"])}
            if voice.lower() not in have: raise ValueError(f"{MODELS[c['model']][0]} has no voice {voice}")
            voice = have[voice.lower()]
        c["voice"][c["model"]] = voice
    p = os.path.join(CONFIG, "choice.json"); os.makedirs(CONFIG, exist_ok=True)
    with open(p + ".tmp", "w", encoding="utf-8") as f: json.dump(c, f, indent=1)
    os.replace(p + ".tmp", p)
    return c


def set_model(m): set_choice(model=m)


def voice_for(name, model):
    """the voice a file will get from the dashboard: None when its name names a voice or a gender, or the dashboard says "auto" """
    t = tags(name)
    return None if t.get("voice") or t.get("gender") else chosen_voice(model)


BRACKET = re.compile(r"\[\s*([^\[\]]{1,40}?)\s*\]")
KOKORO_VOICE = re.compile(r"[ab][fm]_[a-z]+")


def tags(name):
    """what a file name asks for, e.g. 'Emma [female].epub', 'Emma [bm_fable].epub', 'Emma [phonon] [Hugh].epub'.
    -> {"model", "gender", "voice"}, each only if given; brackets that mean nothing else (such as [1815]) are left alone"""
    out, phonon = {}, None
    for m in BRACKET.finditer(name):
        t = m.group(1).strip(); low = t.lower()
        if low in MODELS: out["model"] = low
        elif low in ("male", "female"): out["gender"] = low
        elif KOKORO_VOICE.fullmatch(low): out["voice"], out["voice_model"] = low, "kokoro"
        else:
            if phonon is None: phonon = {v.lower(): v for v in available_voices("phonon")}
            if low in phonon: out["voice"], out["voice_model"] = phonon[low], "phonon"
    return out


def strip_tags(name):
    """the file name without the brackets that tags() understood"""
    known = tags(name)
    def drop(m):
        low = m.group(1).strip().lower()
        return "" if low in MODELS or low in ("male", "female") or KOKORO_VOICE.fullmatch(low) or low == str(known.get("voice", "")).lower() else m.group(0)
    return re.sub(r"\s+", " ", BRACKET.sub(drop, name)).strip()


def model_for(name):
    """the model that will read this file: named in the file name, implied by a voice named there, or the dashboard's choice"""
    t = tags(name)
    return t.get("model") or t.get("voice_model") or get_model()


_seen = [None, None]


def load():
    """settings, re-read when the file changes (so a mistake in it is reported once, not every few seconds)"""
    p = os.path.join(CONFIG, "config.yaml")
    try: s = os.stat(p); sig = (p, s.st_mtime_ns, s.st_size, os.environ.get("DEVICE"))
    except OSError: sig = (p, 0, 0, os.environ.get("DEVICE"))
    if _seen[0] != sig: _seen[:] = [sig, _load()]
    return {**_seen[1], **{k: {g: list(v) for g, v in _seen[1][k].items()} for k in LISTS}}


def _load():
    user = read_yaml("config.yaml"); c = {**DEFAULTS}
    for k, v in user.items():
        if k not in DEFAULTS: log.warning("config.yaml: unknown setting '%s' ignored", k); continue
        if v is None: continue
        if k in LISTS:
            if isinstance(v, dict): c[k] = {g: [str(x) for x in (v.get(g) or [])] if isinstance(v.get(g) or [], list) else [str(v[g])] for g in ("male", "female")}
            continue
        want = type(DEFAULTS[k])
        try: c[k] = v if k == "slavic_names" or isinstance(v, want) else float(v) if want is float else int(v) if want is int else str(v) if want is str else v
        except (TypeError, ValueError): log.error("config.yaml: '%s: %s' is not valid, using %s", k, v, DEFAULTS[k])
    if os.environ.get("DEVICE"): c["device"] = os.environ["DEVICE"]
    c["speed"] = min(2.0, max(0.5, float(c["speed"])))
    for k, model in (("voices", "kokoro"), ("phonon_voices", "phonon")):
        have = {v.lower(): v for v in available_voices(model)}
        for g in ("male", "female"):
            bad = [v for v in c[k][g] if have and v.lower() not in have]
            if bad: log.error("config.yaml: no such %s voice: %s (see 'python -m app voices')", MODELS[model][0], ", ".join(bad))
            c[k][g] = [have.get(v.lower(), v) for v in c[k][g] if v not in bad]
        if not c[k]["male"] and not c[k]["female"]: c[k] = {g: list(v) for g, v in DEFAULTS[k].items()}
    return c
