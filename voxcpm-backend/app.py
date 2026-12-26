"""VoxCPM2 backend owned by Moneyloveme.

Drop-in replacement for the public OpenBMB demo endpoint used by the
voxcpm-chat-tts Worker. Same positional payload as the official demo:
[text, control_instruction, reference_audio, use_prompt_text,
 prompt_text, cfg_value, normalize, denoise]

Runs the model in-process (no external backend). Tries HF ZeroGPU via
@spaces.GPU when available, otherwise falls back to CPU.
"""

import os
import tempfile
import threading

import numpy as np
import gradio as gr
import soundfile as sf

try:
    import spaces

    HAS_SPACES = True
except Exception:  # pragma: no cover - local runs without the spaces package
    spaces = None
    HAS_SPACES = False

MODEL_ID = "openbmb/VoxCPM2"
LOCAL_MODEL_DIR = "model"
INFERENCE_TIMESTEPS = 10  # FINAL33 lock: cfg from caller, steps fixed at 10

_model = None
_model_lock = threading.Lock()


def _predownload():
    try:
        from huggingface_hub import snapshot_download

        if not os.path.isfile(os.path.join(LOCAL_MODEL_DIR, "config.json")):
            print(f"[backend] pre-downloading {MODEL_ID} -> {LOCAL_MODEL_DIR}", flush=True)
            snapshot_download(repo_id=MODEL_ID, local_dir=LOCAL_MODEL_DIR)
        print("[backend] model files ready", flush=True)
    except Exception as exc:  # lazy load from hub as fallback
        print(f"[backend] pre-download skipped: {exc}", flush=True)


def get_model():
    global _model
    if _model is None:
        with _model_lock:
            if _model is None:
                from voxcpm import VoxCPM

                if os.path.isfile(os.path.join(LOCAL_MODEL_DIR, "config.json")):
                    _model = VoxCPM.from_pretrained(LOCAL_MODEL_DIR, load_denoiser=False)
                else:
                    _model = VoxCPM.from_pretrained(MODEL_ID, load_denoiser=False)
                print(f"[backend] model loaded, sample_rate={_model.tts_model.sample_rate}", flush=True)
    return _model


def _generate_core(text, control, ref_path, use_prompt, prompt_text, cfg, normalize, denoise):
    model = get_model()
    target = (text or "").strip()
    if not target:
        raise ValueError("text is empty")
    ctrl = (control or "").strip()
    full_text = f"({ctrl}){target}" if ctrl else target
    ref = ref_path if (ref_path and os.path.exists(ref_path)) else None
    common = dict(
        cfg_value=float(cfg),
        inference_timesteps=INFERENCE_TIMESTEPS,
        normalize=bool(normalize),
        denoise=False,  # denoiser not loaded; match FINAL33 normalize=false path
    )
    if use_prompt and ref and (prompt_text or "").strip():
        wav = model.generate(
            text=full_text,
            prompt_wav_path=ref,
            prompt_text=prompt_text,
            reference_wav_path=ref,
            **common,
        )
    elif ref:
        wav = model.generate(text=full_text, reference_wav_path=ref, **common)
    elif use_prompt and (prompt_text or "").strip():
        raise ValueError("hifi mode requires reference audio")
    else:
        wav = model.generate(text=full_text, **common)
    return (int(model.tts_model.sample_rate), np.asarray(wav, dtype=np.float32))


def _gpu_target(text, control, ref_data, use_prompt, prompt_text, cfg, normalize, denoise):
    tmp = None
    try:
        ref_path = None
        if ref_data is not None:
            arr, sr_in = ref_data
            fd, tmp = tempfile.mkstemp(suffix=".wav")
            os.close(fd)
            sf.write(tmp, arr, int(sr_in))
            ref_path = tmp
        return _generate_core(text, control, ref_path, use_prompt, prompt_text, cfg, normalize, denoise)
    finally:
        if tmp and os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


if HAS_SPACES:
    generate_gpu = spaces.GPU(duration=600)(_gpu_target)
else:
    generate_gpu = _gpu_target


def generate_tts_audio(text, control, ref_path, use_prompt, prompt_text, cfg, normalize, denoise):
    ref_data = None
    if ref_path and os.path.exists(ref_path):
        try:
            arr, sr_in = sf.read(ref_path, dtype="float32")
            ref_data = (arr, int(sr_in))
        except Exception as exc:
            print(f"[backend] failed to read reference audio: {exc}", flush=True)
            ref_data = None
    try:
        return generate_gpu(text, control, ref_data, use_prompt, prompt_text, cfg, normalize, denoise)
    except Exception as exc:
        # ZeroGPU unavailable / quota exhausted -> CPU fallback in-process.
        print(f"[backend] GPU path failed ({exc}); falling back to CPU", flush=True)
        return _gpu_target(text, control, ref_data, use_prompt, prompt_text, cfg, normalize, denoise)


_predownload()

with gr.Blocks(title="VoxCPM2 Backend (Moneyloveme)") as demo:
    gr.Markdown("## VoxCPM2 backend — API-compatible with the official demo `generate` endpoint")
    text = gr.Textbox(label="Text")
    control = gr.Textbox(label="Control instruction")
    ref_audio = gr.Audio(label="Reference audio", type="filepath", sources=None)
    use_prompt = gr.Checkbox(label="Use prompt text (hifi)", value=False)
    prompt_text = gr.Textbox(label="Prompt text (reference transcript)")
    cfg_value = gr.Slider(minimum=1.0, maximum=3.0, step=0.05, value=2.0, label="CFG")
    normalize = gr.Checkbox(label="Normalize text", value=False)
    denoise = gr.Checkbox(label="Denoise", value=False)
    btn = gr.Button("Generate")
    out_audio = gr.Audio(label="Generated audio")
    btn.click(
        generate_tts_audio,
        inputs=[text, control, ref_audio, use_prompt, prompt_text, cfg_value, normalize, denoise],
        outputs=[out_audio],
        api_name="generate",
    )

demo.queue(default_concurrency_limit=1)
demo.launch()
