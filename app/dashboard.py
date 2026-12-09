"""A small web page: what is being narrated, what is waiting, what is finished, and buttons for the voice model and the voice
that read the next book, with a one-minute sample of every voice. Standard library only."""
import json, logging, os, re, socketserver, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
from . import __version__, phonon, samples, settings

log = logging.getLogger("dashboard")
HERE = os.path.dirname(os.path.abspath(__file__))
SHOW = 300                                  # finished books listed (newest first)
seen = {}                                   # report.txt -> (modified, what it says)


def load(path):
    try:
        with open(path, encoding="utf-8") as f: d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError): return {}


def folders(path):
    try:
        with os.scandir(path) as it: return [e.path for e in it if e.is_dir() and not e.name.startswith((".", "_"))]
    except OSError: return []


def short(model): return settings.MODELS.get(model or "kokoro", settings.MODELS["kokoro"])[0]


def job(folder):
    """the book being narrated"""
    st, s = load(os.path.join(folder, "job.json")), load(os.path.join(folder, "status.json"))
    left = s.get("eta_seconds")
    if left is not None:
        try: left = max(0, left - (time.time() - os.path.getmtime(os.path.join(folder, "status.json"))))
        except OSError: pass
    return dict(id=os.path.basename(folder), title=st.get("title") or st.get("file") or os.path.basename(folder), author=st.get("author", ""), voice=st.get("voice", ""), model=short(st.get("model")),
                step=str(s.get("step", "starting")).split(" (")[0], percent=s.get("percent", 0), done=s.get("done", 0), total=s.get("total", 0), left=left,
                speed=s.get("speed"), device=str(s.get("device") or "").split(":")[0].split(" ")[0])


def report(folder):
    """title, author, model, length and voice, as written in a finished book's report.txt"""
    p = os.path.join(folder, "report.txt")
    try: m = os.stat(p).st_mtime_ns
    except OSError: return {}
    if p in seen and seen[p][0] == m: return seen[p][1]
    out = {}
    try:
        with open(p, encoding="utf-8", errors="replace") as f: lines = [f.readline(500).strip() for _ in range(12)]
        out["title"] = lines[0]
        for x in lines[1:]:
            if x.startswith("by ") and "author" not in out: out["author"] = x[3:].split(", translated by ")[0]
            elif r := re.match(r"Length\s+([\d:]+)", x): out["length"] = r.group(1)
            elif r := re.match(r"Voice\s+(\S+)", x): out["voice"] = r.group(1)
            elif r := re.match(r"Model\s+(\w+)", x): out["model"] = r.group(1)
            elif x.startswith("Made with") and "model" not in out: out["model"] = "Kokoro" if "Kokoro" in x else ""      # reports from before 1.2
    except OSError: return {}
    seen[p] = (m, out)
    return out


def finished():
    out = []
    for d in folders(settings.OUTPUT):
        try:
            with os.scandir(d) as it: when = max((e.stat().st_mtime for e in it if e.name.lower().endswith(".m4b") and not e.name.startswith(".")), default=None)
        except OSError: continue
        if when is not None: out.append((when, d))
    out.sort(reverse=True)
    return len(out), [dict(title=os.path.basename(d), author="", length="", voice="", model="", when=when) | report(d) for when, d in out[:SHOW]]


def failed():
    out = []
    for d in folders(os.path.join(settings.OUTPUT, "_failed")):
        try:
            with open(os.path.join(d, "why.txt"), encoding="utf-8", errors="replace") as f: why = f.readline(500).strip()
            out.append(dict(name=os.path.basename(d), why=why, when=os.path.getmtime(os.path.join(d, "why.txt"))))
        except OSError: continue
    return sorted(out, key=lambda x: -x["when"])[:SHOW]


def voices(model):
    """every voice of a model, with gender and accent, and whether its sample is recorded yet"""
    out = []
    if model == "phonon":
        for name, v in phonon.voices().items():
            out.append(dict(name=name, label=name, gender=v.get("gender") or "", accent="British" if v.get("locale") == "en-gb" else "American"))
    else:
        for name in settings.available_voices("kokoro"):
            if settings.KOKORO_VOICE.fullmatch(name):        # af_bella: American female "Bella"; the row's label says the rest
                out.append(dict(name=name, label=name.split("_", 1)[1].capitalize(), gender="female" if name[1] == "f" else "male", accent="British" if name[0] == "b" else "American"))
    for v in out: v["sample"] = os.path.exists(samples.path(model, v["name"]))
    return sorted(out, key=lambda v: (v["gender"] != "female", v["accent"] != "American", v["name"].lower()))


def models():
    trouble, choice = phonon.problem(), settings.get_choice()
    return [dict(id=k, name=n, short=s, problem=trouble if k == "phonon" else None, voice=choice["voice"][k], voices=voices(k) if not (k == "phonon" and trouble) else [])
            for k, (s, n) in settings.MODELS.items()]


def state(candidates, current):
    now = current()
    waiting = []
    for d in folders(settings.PROGRESS):
        if d == now or not os.path.exists(os.path.join(d, "job.json")) or not os.path.isdir(os.path.join(d, "source")): continue
        st, s = load(os.path.join(d, "job.json")), load(os.path.join(d, "status.json"))
        waiting.append(dict(id=os.path.basename(d), kind="job", name=st.get("title") or st.get("file") or os.path.basename(d), size=None, resumes=True, paused=os.path.exists(os.path.join(d, "paused")),
                            percent=s.get("percent"), model=short(st.get("model")), voice=st.get("voice") or st.get("chosen_voice") or ""))
    for _, p, sig in candidates():
        name = os.path.relpath(p, settings.INPUT).replace(os.sep, "/"); base = os.path.basename(p); m = settings.model_for(base); t = settings.tags(base)
        voice = t["voice"] if t.get("voice") and t.get("voice_model") == m else settings.voice_for(base, m) or ""
        waiting.append(dict(id=name, kind="file", name=name, size=sig[0], resumes=False, paused=False, model=short(m), voice=voice))
    waiting.sort(key=lambda q: q["paused"])                  # paused books wait at the end until they are resumed
    n, done = finished()
    return dict(version=__version__, time=time.time(), model=settings.get_model(), models=models(),
                current=job(now) if now and os.path.isdir(now) else None, queue=waiting, done=done, done_total=n, failed=failed())


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"

    def server_bind(self):                  # the standard one looks up the host's name, which can hang without a DNS server
        socketserver.TCPServer.server_bind(self); self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, request, address): pass


ACTIONS = {"job": ("pause", "resume", "cancel"), "file": ("cancel-file",)}


def handler(get_state, act=None):
    with open(os.path.join(HERE, "dashboard.html"), "rb") as f: page = f.read()
    lock, cache = threading.Lock(), [0.0, b""]

    def status():
        with lock:                          # however many pages are open, the folders are looked at no more than every two seconds
            if time.monotonic() - cache[0] > 2 or not cache[1]: cache[1] = json.dumps(get_state()).encode(); cache[0] = time.monotonic()
            return cache[1]

    class Handler(BaseHTTPRequestHandler):
        timeout, server_version, sys_version = 15, "audiobook-maker", ""

        def do_GET(self):
            path = self.path.split("?")[0]
            try:
                if path == "/": self.answer(200, "text/html; charset=utf-8", page)
                elif path == "/status.json": self.answer(200, "application/json", status())
                elif m := re.fullmatch(r"/samples/(\w+)/([\w-]+)\.mp3", path):
                    model, voice = m.groups()
                    f = samples.path(model, voice) if model in settings.MODELS and voice in settings.available_voices(model) else None
                    if f and os.path.exists(f):
                        with open(f, "rb") as fh: self.answer(200, "audio/mpeg", fh.read(), cache="max-age=3600")
                    else: self.answer(404, "text/plain", b"no such sample yet")
                else: self.answer(404, "text/plain", b"not found")
            except (BrokenPipeError, ConnectionError, TimeoutError): pass
            except Exception:
                log.exception("the dashboard could not answer"); self.answer(500, "text/plain", b"error, see the log")

        do_HEAD = do_GET

        def do_POST(self):
            """the model and voice buttons. Only this page may use them: browsers send another site's request with its own Origin,
            and a JSON body cannot be sent across sites without a preflight, which this server never answers"""
            try:
                path = self.path.split("?")[0]
                if path not in ("/choice", "/action"): return self.answer(404, "text/plain", b"not found")
                if self.headers.get("Content-Type", "").split(";")[0].strip().lower() != "application/json": return self.answer(415, "text/plain", b"send JSON")
                origin = self.headers.get("Origin")
                if origin and urlsplit(origin).netloc != self.headers.get("Host"): return self.answer(403, "text/plain", b"not from this page")
                n = int(self.headers.get("Content-Length") or 0)
                if not 0 < n <= 200: return self.answer(400, "text/plain", b"bad request")
                try: body = json.loads(self.rfile.read(n)); m, v = body.get("model"), body.get("voice")
                except (ValueError, AttributeError): return self.answer(400, "text/plain", b"bad request")
                if path == "/action":                   # pause / resume / cancel: the worker carries it out within a second or two
                    a, target = body.get("action"), body.get("id")
                    if act is None or a not in ACTIONS["job"] + ACTIONS["file"] or not isinstance(target, str) or not 0 < len(target) <= 300: return self.answer(400, "text/plain", b"bad request")
                    act(a, target); log.info("dashboard: %s %s", a, target)
                    with lock: cache[0] = 0.0
                    return self.answer(202, "application/json", b'{"ok": true}')
                if m is not None and m not in settings.MODELS: return self.answer(400, "text/plain", b"no such model")
                if m == "phonon" and (trouble := phonon.problem()): return self.answer(409, "text/plain", trouble.encode())
                try: c = settings.set_choice(model=m, voice=None if v is None else str(v))
                except ValueError as e: return self.answer(400, "text/plain", str(e).encode())
                log.info("dashboard: the next book is read by %s, voice %s", settings.MODELS[c["model"]][1], c["voice"][c["model"]])
                with lock: cache[0] = 0.0
                self.answer(200, "application/json", json.dumps(c).encode())
            except (BrokenPipeError, ConnectionError, TimeoutError): pass
            except Exception:
                log.exception("the dashboard could not change the model"); self.answer(500, "text/plain", b"error, see the log")

        def answer(self, code, kind, body, cache="no-store"):
            self.send_response(code)
            for k, v in (("Content-Type", kind), ("Content-Length", str(len(body))), ("Cache-Control", cache), ("X-Content-Type-Options", "nosniff"),
                         ("Content-Security-Policy", "default-src 'none'; connect-src 'self'; media-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; frame-ancestors 'self'; base-uri 'none'")): self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD": self.wfile.write(body)

        def log_message(self, *a): pass

    return Handler


def start(candidates, current, port=None, act=None):
    """runs beside the watcher; a problem here never stops the narration"""
    try:
        if port is None:
            port = int(os.environ.get("DASHBOARD_PORT") or 8080)
            if port == 0: return None
        s = Server(("", port), handler(lambda: state(candidates, current), act))
    except (OSError, ValueError, OverflowError) as e:
        log.error("the dashboard could not start: %s", e); return None
    threading.Thread(target=s.serve_forever, name="dashboard", daemon=True).start()
    return s
