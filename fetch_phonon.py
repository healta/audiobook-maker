"""Build step: download Phonon 31M and its English voices from fixed revisions, check every file, and load them once.

usage: fetch_phonon.py <target dir> <phonon.files>
Each line of phonon.files: <lfs|git>:<hash> <repo>@<revision>/<path> <file name under target>
  lfs: the SHA-256 of the file; git: the SHA-1 git gives the file (both as Hugging Face lists them).
"""
import hashlib, json, os, sys, time, urllib.request

target, files = sys.argv[1], sys.argv[2]
want = [line.split() for line in open(files, encoding="ascii") if line.strip() and not line.startswith("#")]
assert len(want) > 10, "phonon.files is too short"
for kind_hash, source, name in want:
    kind, expected = kind_hash.split(":")
    repo, rest = source.split("@", 1); rev, path = rest.split("/", 1)
    url = f"https://huggingface.co/{repo}/resolve/{rev}/{path}"
    dest = os.path.join(target, name); os.makedirs(os.path.dirname(dest), exist_ok=True)
    for attempt in range(1, 6):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "audiobook-maker-build"}), timeout=60) as r: data = r.read()
            break
        except OSError as e:
            if attempt == 5: raise
            print(f"{name}: {e}; trying again", flush=True); time.sleep(5 * attempt)
    got = hashlib.sha256(data).hexdigest() if kind == "lfs" else hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
    if got != expected: sys.exit(f"{name}: checksum is {got}, expected {expected}")
    with open(dest, "wb") as f: f.write(data)
    print("ok", name, flush=True)

# load the model and every English voice once, the way the service does (app/phonon.py), so a file that cannot be used stops the build
import ptts
tts = ptts.TTS(target, device="cpu", lang="en")
names = []
with open(os.path.join(target, "voices.jsonl"), encoding="utf-8") as f:
    for v in map(json.loads, filter(str.strip, f)):
        p = os.path.join(target, "voices", f"{v['voice_id']}.safetensors")
        if v.get("locale") in ("en-us", "en-gb") and os.path.exists(p): tts.add_voice(v["name"], p); names.append(v["name"])
assert len(names) >= 20, f"only {len(names)} English voices"
audio = tts.synth("Ready.", voice=names[0])
assert tts.sample_rate == 24000 and len(audio) > 2400, (tts.sample_rate, len(audio))
print(f"Phonon loads, with {len(names)} English voices", flush=True)
