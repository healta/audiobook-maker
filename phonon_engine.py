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
        self.voices = {}

    def add_voice(self, name, path):
        self.voices[name] = load_file(path)["speaker_wavs"][0].T.float()          # (frames, 512), as the model card loads it

    def __call__(self, text, voice):
        """text -> float32 audio at 24 kHz. Long text is cut into the sentence groups the processor suggests and said in one batch."""
        parts = [p for p in (self.processor.split_text(text) or []) if p.strip()] or [text]
        conversations = [[{"role": "user", "content": [{"type": "audio"}, {"type": "text", "text": p}]}] for p in parts]
        inputs = self.processor.apply_chat_template(conversations, tokenize=True, return_dict=True, add_generation_prompt=True,
                                                    processor_kwargs={"audio_prompt_latents": [self.voices[voice]] * len(parts)}).to(self.device)
        torch.manual_seed(4242)                                                     # the same text gives the same audio
        with torch.inference_mode(): out = self.model.generate(**inputs)
        audio = self.processor.decode(out.audio_latents, out.audio_latents_mask)
        if isinstance(audio, torch.Tensor): audio = [audio]
        return torch.cat([a.detach().float().cpu().reshape(-1) for a in audio[:len(parts)]]).numpy()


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
        t = time.time(); n = sum(len(e(text, name)) for _ in range(3)); x = n / SR / (time.time() - t)
        print(f"Phonon runs on {torch.cuda.get_device_name(0) if device == 'cuda' else 'the CPU'}; speed {x:.1f}x real time (a 10-hour book takes about {10 / x:.1f} hours)")
    else: print(f"Phonon loads offline and speaks: {len(a) / SR:.1f} s of audio with the voice {name}")
