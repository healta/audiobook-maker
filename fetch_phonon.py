"""Build step: download Phonon 31M, its audio decoder and its English voices from fixed revisions, check every file, and point
Phonon's processor at the local decoder (it names a Hugging Face repository). phonon_engine.py --check then loads it all offline.

usage: fetch_phonon.py <target dir> <phonon.files>
Each line of phonon.files: <lfs|git>:<hash> <repo>@<revision>/<path> <file name under target>
  lfs: the SHA-256 of the file; git: the SHA-1 git gives the file (both as Hugging Face lists them).
"""
import hashlib, json, os, sys, time, urllib.request


def digest(kind, data):
    return hashlib.sha256(data).hexdigest() if kind == "lfs" else hashlib.sha1(b"blob %d\x00" % len(data) + data).hexdigest()


target, files = sys.argv[1], sys.argv[2]
want = [line.split() for line in open(files, encoding="ascii") if line.strip() and not line.startswith("#")]
assert len(want) > 10, "phonon.files is too short"
for kind_hash, source, name in want:
    kind, expected = kind_hash.split(":")
    repo, rest = source.split("@", 1); rev, path = rest.split("/", 1)
    url = f"https://huggingface.co/{repo}/resolve/{rev}/{path}"
    dest = os.path.join(target, name); os.makedirs(os.path.dirname(dest), exist_ok=True)
    if os.path.exists(dest) and name != "processor_config.json":          # already here (a local re-run)
        with open(dest, "rb") as f:
            if digest(kind, f.read()) == expected: continue
    for attempt in range(1, 6):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "audiobook-maker-build"}), timeout=60) as r: data = r.read()
            break
        except OSError as e:
            if attempt == 5: raise
            print(f"{name}: {e}; trying again", flush=True); time.sleep(5 * attempt)
    got = digest(kind, data)
    if got != expected: sys.exit(f"{name}: checksum is {got}, expected {expected}")
    with open(dest, "wb") as f: f.write(data)
    print("ok", name, flush=True)

# the processor names its audio decoder by repository ("gradium/phonon-mimi"); use the copy downloaded above instead
p = os.path.join(target, "processor_config.json")
with open(p, encoding="utf-8") as f: cfg = json.load(f)
cfg["audio_tokenizer"]["audio_tokenizer_name_or_path"] = os.path.abspath(os.path.join(target, "mimi"))
with open(p, "w", encoding="utf-8") as f: json.dump(cfg, f, indent=2)
print("processor_config.json now uses", cfg["audio_tokenizer"]["audio_tokenizer_name_or_path"], flush=True)
