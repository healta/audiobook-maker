"""Phonon 31M through Hugging Face Transformers and PyTorch, on the GPU when there is one.

It runs in the image's second Python, /opt/phonon, which has the newer Transformers Phonon needs (Kokoro keeps its own).
The app loads this file from there; the build runs it once to prove that everything loads offline and speaks.

usage: python engine.py --check <model dir>     load on the CPU and say a sentence (build step)
       python engine.py --speed <model dir>     how fast it is here (GPU if there is one)
"""
import os, sys, time
import numpy as np
import torch
from safetensors.torch import load_file
from transformers import AutoProcessor, GradiumPhononTTSForConditionalGeneration
from transformers.utils import logging as hf_logging

hf_logging.set_verbosity_error(); hf_logging.disable_progress_bar()          # no progress bars in the server's log

SR = 24000


class Engine:
    def __init__(self, model_dir, device="cpu"):
        self.device = device
        self.processor = AutoProcessor.from_pretrained(model_dir)
        # float32: the GTX 10 series has no bfloat16, the dtype the weights are stored in
        self.model = GradiumPhononTTSForConditionalGeneration.from_pretrained(model_dir, dtype=torch.float32).to(device).eval()
        # the processor loads the audio decoder on the CPU; decoding there took longer than generating on the GPU
        self.processor.audio_tokenizer.to(device=device, dtype=torch.float32).eval()
        self.voices = {}

    def add_voice(self, name, path):
        self.voices[name] = load_file(path)["speaker_wavs"][0].T.float()          # (frames, 512), as the model card loads it

    def __call__(self, text, voice): return self.many([text], voice)[0]

    def many(self, texts, voice):
        """several texts -> float32 audio at 24 kHz each, in ONE batch: on a GPU a batch costs little more than one sentence.
        Each text is cut into the sentence groups the processor suggests; the groups of one text are joined again."""
        parts, owner = [], []
        for i, text in enumerate(texts):
            for p in [p for p in (self.processor.split_text(text) or []) if p.strip()] or [text]: parts.append(p); owner.append(i)
        conversations = [[{"role": "user", "content": [{"type": "audio"}, {"type": "text", "text": p}]}] for p in parts]
        inputs = self.processor.apply_chat_template(conversations, tokenize=True, return_dict=True, add_generation_prompt=True,
                                                    processor_kwargs={"audio_prompt_latents": [self.voices[voice]] * len(parts)}).to(self.device)
        torch.manual_seed(4242)                                                     # the same text gives the same audio
        with torch.inference_mode(): out = self.model.generate(**inputs)
        latents, mask = out.audio_latents, out.audio_latents_mask
        del out, inputs
        joined = [[] for _ in texts]
        # decoded one part at a time, each at its own length: turning a whole batch into 24 kHz audio at once needs far
        # more memory than a 4 GB card has, and the decoder is quick anyway
        for row, i in enumerate(owner):
            n = int(mask[row].sum()) if mask is not None else latents.shape[1]
            a = self.processor.decode(latents[row, :n])
            joined[i].append((a[0] if isinstance(a, list) else a).detach().float().cpu().reshape(-1))
        return [torch.cat(x).numpy() if x else np.zeros(0, np.float32) for x in joined]


def _first_voice(model_dir):
    import json
    with open(os.path.join(model_dir, "voices.jsonl"), encoding="utf-8") as f:
        for v in map(json.loads, filter(str.strip, f)):
            p = os.path.join(model_dir, "voices", f"{v['voice_id']}.safetensors")
            if v.get("locale") in ("en-us", "en-gb") and os.path.exists(p): return v["name"], p
    raise SystemExit("no English voice found")


if __name__ == "__main__":
    mode, model_dir = sys.argv[1], sys.argv[2]
    device = "cuda" if mode == "--speed" and torch.cuda.is_available() else "cpu"
    e = Engine(model_dir, device); name, path = _first_voice(model_dir); e.add_voice(name, path)
    text = "It was the best of times, it was the worst of times. It was the age of wisdom, it was the age of foolishness."
    a = e(text, name)
    assert a.dtype == np.float32 and a.ndim == 1 and np.isfinite(a).all(), (a.dtype, a.shape)
    assert 3 * SR < len(a) < 30 * SR and np.abs(a).max() > 0.01, (len(a), float(np.abs(a).max()))
    if mode == "--speed":
        where = torch.cuda.get_device_name(0) if device == "cuda" else "the CPU"
        t = time.time(); n = sum(len(e(text, name)) for _ in range(3)); x = n / SR / (time.time() - t)
        print(f"Phonon runs on {where}; one piece at a time: {x:.1f}x real time")
        e.many([text] * 8, name); t = time.time(); n = sum(len(a) for a in e.many([text] * 8, name)); x = n / SR / (time.time() - t)
        print(f"Phonon, 8 pieces at a time (as books are read): {x:.1f}x real time (a 10-hour book takes about {10 / x:.1f} hours)")
    else: print(f"Phonon loads offline and speaks: {len(a) / SR:.1f} s of audio with the voice {name}")
