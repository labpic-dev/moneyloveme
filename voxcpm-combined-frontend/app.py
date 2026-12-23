import base64
import json
import logging
import os
import random
import re
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import BoundedSemaphore, Lock
from typing import Iterator, Optional

import gradio as gr
import numpy as np

os.environ["TOKENIZERS_PARALLELISM"] = "false"
os.environ.setdefault("OPENBLAS_NUM_THREADS", "4")
os.environ.setdefault("OMP_NUM_THREADS", "4")
os.environ.setdefault("MKL_NUM_THREADS", "4")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger(__name__)

NANOVLLM_API_BASE = os.environ.get("NANOVLLM_API_BASE", "").rstrip("/")
if not NANOVLLM_API_BASE:
    raise RuntimeError("NANOVLLM_API_BASE environment variable is required but not set.")
NANOVLLM_API_KEY = os.environ.get("NANOVLLM_API_KEY", "").strip()
if not NANOVLLM_API_KEY:
    raise RuntimeError("NANOVLLM_API_KEY environment variable is required but not set.")

# --- FINAL33 fixed-seed lock (2026-12-23) -------------------------------------
# A fixed seed is sent to the Nano-vLLM backend (GenerateRequest.seed), where the
# engine derives per-step RNG from (seed + seed_step). The same text + reference
# audio + cfg therefore reproduces the same performance on every request.
# Set VOXCPM_DEFAULT_SEED to override the locked default; -1 means random.
# NOTE: inference_timesteps is NOT a per-request field on this backend. It is
# startup config (NANOVLLM_SERVERPOOL_INFERENCE_TIMESTEPS, default 10 which is
# the FINAL33 step count) and the /generate schema has no field for it, so it
# is deliberately not sent per request.
DEFAULT_SEED = int(os.environ.get("VOXCPM_DEFAULT_SEED", "20261223"))


def _resolve_seed(value) -> int:
    try:
        seed = int(value)
    except (TypeError, ValueError):
        seed = DEFAULT_SEED
    if seed < 0:
        seed = random.randint(0, 2**32 - 1)
    return seed % (2**32)
# Shared secret proving to the backend that we are its frontend, so it may trust
# the client-IP header we forward. Optional: when unset, no IP header is sent and
# the backend falls back to per-source-IP limiting.
FORWARDER_TOKEN = os.environ.get("NANOVLLM_FORWARDER_TOKEN", "").strip()
logger.info(
    "Forwarder identity: %s",
    f"enabled (token {len(FORWARDER_TOKEN)} chars), client IP will be forwarded"
    if FORWARDER_TOKEN
    else "DISABLED (NANOVLLM_FORWARDER_TOKEN unset) -- backend will rate-limit by "
         "the Space egress IP and per-user limiting will NOT work",
)
DEFAULT_ASR_MODEL_REF = "FunAudioLLM/SenseVoiceSmall"
MAX_REFERENCE_AUDIO_SECONDS = 50.0
DEFAULT_MAX_TARGET_TEXT_CHARS = 1200

# Measured against the deployed tokenizer; used when it cannot be loaded.
_TOKENS_PER_CHAR_LATIN = 0.31
_TOKENS_PER_CHAR_KHMER = 3.01
_TOKENS_PER_CHAR_MYANMAR = 3.01
_TOKENS_PER_CHAR_THAI = 2.09
_TOKENS_PER_CHAR_CJK = 1.02
_TOKENS_PER_CHAR_OTHER = 1.25
_TOKEN_ESTIMATE_SAFETY = 1.05

_persistent_root = None
_request_log_dir = None
_active_generation_requests = 0
_active_generation_lock = Lock()
_tokenizer = None
_tokenizer_lock = Lock()
_tokenizer_failed = False


def _get_int_env(name: str, default: int) -> int:
    value = os.environ.get(name, "").strip()
    if not value:
        return default
    return int(value)


def _get_float_env(name: str, default: float) -> float:
    value = os.environ.get(name, "").strip()
    if not value:
        return default
    return float(value)


def _get_bool_env(name: str, default: bool) -> bool:
    value = os.environ.get(name, "").strip().lower()
    if not value:
        return default
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"Invalid boolean env: {name}={value!r}")


def _api_timeout(read_timeout_env: str, default_read_timeout: float) -> tuple[float, float]:
    return (
        _get_float_env("NANOVLLM_API_CONNECT_TIMEOUT", 5.0),
        _get_float_env(read_timeout_env, default_read_timeout),
    )


def _api_headers(request: Optional[gr.Request] = None) -> dict[str, str]:
    """Auth headers, plus the real end-user IP when we can observe it.

    Every request reaching the backend comes from this Space's egress IP, so the
    backend cannot tell one demo user from another. We forward the IP we already
    resolve for the per-user request log and let the backend rate-limit on it.

    The IP header alone is not trusted by the backend: it also requires the
    shared forwarder token below, because the backend port is publicly reachable
    and an IP header by itself is trivially forged. If the token is not
    configured we send no IP header at all, so the backend keeps its old
    single-bucket behaviour rather than trusting unverified input.
    """
    headers = {"Authorization": f"Bearer {NANOVLLM_API_KEY}"}
    if FORWARDER_TOKEN:
        headers["X-Voxcpm-Forwarder-Token"] = FORWARDER_TOKEN
        client_ip = _client_ip(request)
        if client_ip:
            headers["X-Voxcpm-Client-IP"] = client_ip
    return headers


# The remote engine rejects a request when
#   prompt_len + max_generate_length > max_model_len
# The frontend's character cap cannot express that: token cost per character
# varies by roughly 12x across scripts (Latin ~0.24 tok/char, Khmer ~2.98), so a
# 1200-char Khmer string is rejected while the same length of English is fine.
# Budget in tokens instead.
#
# prompt_len is built from (see nanovllm_voxcpm/models/voxcpm2/engine.py):
#   text tokens                          = len(tokenize(prompt_text + target_text)) + 1
#   reference audio block                = 1 + N + 1
#   prompt latents block (ultimate only) = N + 2
# where N = audio tokens = ceil(seconds * AUDIO_TOKENS_PER_SECOND).
# Ultimate Cloning sends the same clip as both reference and prompt latents, so
# its audio cost is doubled.
DEFAULT_PROMPT_TOKEN_BUDGET = 2096
PROMPT_TOKEN_BUDGET = max(
    1, _get_int_env("MAX_PROMPT_TOKENS", DEFAULT_PROMPT_TOKEN_BUDGET)
)
AUDIO_TOKENS_PER_SECOND = _get_float_env("AUDIO_TOKENS_PER_SECOND", 6.25)
TOKENIZER_MODEL_PATH = os.environ.get("TOKENIZER_MODEL_PATH", "").strip()


# The remote Nano-vLLM worker pool runs with NANOVLLM_SERVERPOOL_MAX_NUM_SEQS=16,
# so the frontend must never keep more than 16 requests in flight. With the
# backend's queue-reader starvation fixed server-side, saturating the pool is no
# longer fatal; 16 total (generate 14 + ASR 2) is the ceiling that still matches
# the scheduler batch capacity.
MAX_ACTIVE_GENERATIONS = max(1, _get_int_env("NANOVLLM_MAX_CONCURRENT_GENERATIONS", 16))
# ASR and generate share the same remote backend budget. Keep their Gradio
# concurrency limits summing to MAX_ACTIVE_GENERATIONS so the queue never
# admits much more work than the backend can take.
if MAX_ACTIVE_GENERATIONS == 1:
    ASR_CONCURRENCY_LIMIT = 1
    GENERATE_CONCURRENCY_LIMIT = 1
else:
    ASR_CONCURRENCY_LIMIT = min(
        MAX_ACTIVE_GENERATIONS - 1,
        max(1, _get_int_env("ASR_CONCURRENCY_LIMIT", 2)),
    )
    GENERATE_CONCURRENCY_LIMIT = max(
        1,
        min(
            MAX_ACTIVE_GENERATIONS - ASR_CONCURRENCY_LIMIT,
            _get_int_env(
                "GENERATION_CONCURRENCY_LIMIT",
                MAX_ACTIVE_GENERATIONS - ASR_CONCURRENCY_LIMIT,
            ),
        ),
    )
MAX_GENERATIONS_PER_SESSION = max(
    0, _get_int_env("MAX_CONCURRENT_GENERATIONS_PER_SESSION", 1)
)
MAX_GENERATIONS_PER_IP = max(
    0, _get_int_env("MAX_CONCURRENT_GENERATIONS_PER_IP", 3)
)
MAX_TARGET_TEXT_CHARS = max(
    1, _get_int_env("MAX_TARGET_TEXT_CHARS", DEFAULT_MAX_TARGET_TEXT_CHARS)
)

_generation_slots = BoundedSemaphore(MAX_ACTIVE_GENERATIONS)
_active_limits: dict[str, int] = {}
_active_limits_lock = Lock()


class SessionBusyError(RuntimeError):
    def __init__(self, scope: str):
        super().__init__(f"concurrent generation limit reached for {scope}")
        self.scope = scope


class TargetTextTooLongError(ValueError):
    def __init__(self, length: int, max_chars: int):
        super().__init__(f"target text is too long: {length} > {max_chars} characters")
        self.length = length
        self.max_chars = max_chars


class PromptTooLongError(ValueError):
    """The estimated prompt exceeds what the engine will accept."""

    def __init__(self, estimated_tokens: int, budget: int, audio_tokens: int):
        super().__init__(
            f"prompt is too long: ~{estimated_tokens} tokens > {budget} "
            f"(audio contributes {audio_tokens})"
        )
        self.estimated_tokens = estimated_tokens
        self.budget = budget
        self.audio_tokens = audio_tokens


def _get_tokenizer():
    """Load the engine's tokenizer locally so we can size prompts before sending.

    Returns None when unavailable; callers then fall back to the character cap.
    """
    global _tokenizer, _tokenizer_failed
    if _tokenizer is not None:
        return _tokenizer
    if _tokenizer_failed or not TOKENIZER_MODEL_PATH:
        return None
    with _tokenizer_lock:
        if _tokenizer is not None:
            return _tokenizer
        try:
            from transformers import LlamaTokenizerFast

            from nanovllm_voxcpm.models.voxcpm2.utils import (
                mask_multichar_chinese_tokens,
            )

            _tokenizer = mask_multichar_chinese_tokens(
                LlamaTokenizerFast.from_pretrained(TOKENIZER_MODEL_PATH)
            )
            logger.info("Prompt tokenizer loaded from %s", TOKENIZER_MODEL_PATH)
        except Exception as exc:
            _tokenizer_failed = True
            logger.warning(
                "Prompt tokenizer unavailable (%s); falling back to the character cap.",
                exc,
            )
            return None
    return _tokenizer


def _estimate_text_tokens(text: str) -> Optional[int]:
    """Estimate token count.

    Uses the real tokenizer when it is available locally (exact), otherwise a
    script-aware heuristic. The heuristic matters: Latin text costs ~0.24
    tokens/char while Khmer costs ~2.98, a 12x difference that a plain character
    cap cannot express. Factors below are measured against the deployed
    tokenizer and rounded up, so the estimate errs on the safe side.
    """
    tokenizer = _get_tokenizer()
    if tokenizer is not None:
        try:
            return len(tokenizer(text)) + 1  # + audio_start_token
        except Exception:
            pass
    if not text:
        return 1
    total = 0.0
    for ch in text:
        code = ord(ch)
        if code < 128:
            total += _TOKENS_PER_CHAR_LATIN
        elif 0x1780 <= code <= 0x17FF:      # Khmer
            total += _TOKENS_PER_CHAR_KHMER
        elif 0x1000 <= code <= 0x109F:      # Myanmar
            total += _TOKENS_PER_CHAR_MYANMAR
        elif 0x0E00 <= code <= 0x0E7F:      # Thai
            total += _TOKENS_PER_CHAR_THAI
        elif 0x3000 <= code <= 0x9FFF:      # CJK, kana, hangul
            total += _TOKENS_PER_CHAR_CJK
        else:
            total += _TOKENS_PER_CHAR_OTHER
    return int(total * _TOKEN_ESTIMATE_SAFETY) + 1


def _estimate_audio_tokens(duration_seconds: float) -> int:
    if duration_seconds <= 0:
        return 0
    return int(-(-duration_seconds * AUDIO_TOKENS_PER_SECOND // 1))  # ceil


def _estimate_prompt_tokens(
    text_tokens: int, audio_tokens: int, audio_copies: int
) -> int:
    if audio_copies <= 0:
        return text_tokens
    # reference block: 1 + N + 1 ; ultimate-cloning prompt block: N + 2
    total = text_tokens
    total += 1 + audio_tokens + 1
    if audio_copies >= 2:
        total += audio_tokens + 2
    return total


def _limit_keys(request: Optional[gr.Request]) -> list[tuple[str, int]]:
    if request is None:
        return []
    limits: list[tuple[str, int]] = []
    session_hash = getattr(request, "session_hash", None)
    if session_hash and MAX_GENERATIONS_PER_SESSION > 0:
        limits.append((f"session:{session_hash}", MAX_GENERATIONS_PER_SESSION))
    ip = _client_ip(request)
    if ip and MAX_GENERATIONS_PER_IP > 0:
        limits.append((f"ip:{ip}", MAX_GENERATIONS_PER_IP))
    return limits


def _acquire_limits(limits: list[tuple[str, int]]) -> None:
    if not limits:
        return
    with _active_limits_lock:
        for key, limit in limits:
            if _active_limits.get(key, 0) >= limit:
                raise SessionBusyError(key)
        for key, _ in limits:
            _active_limits[key] = _active_limits.get(key, 0) + 1


def _release_limits(limits: list[tuple[str, int]]) -> None:
    if not limits:
        return
    with _active_limits_lock:
        for key, _ in limits:
            current = _active_limits.get(key, 0)
            if current <= 1:
                _active_limits.pop(key, None)
            else:
                _active_limits[key] = current - 1


@contextmanager
def _backend_slot() -> Iterator[None]:
    acquired = _generation_slots.acquire(
        timeout=_get_float_env("GENERATION_SLOT_TIMEOUT", 180.0)
    )
    if not acquired:
        raise BackendBusyError("Timed out waiting for a backend generation slot")
    try:
        yield
    finally:
        _generation_slots.release()


@contextmanager
def _generation_slot(request: Optional[gr.Request]) -> Iterator[None]:
    limits = _limit_keys(request)
    _acquire_limits(limits)
    try:
        with _backend_slot():
            yield
    finally:
        _release_limits(limits)


def _client_ip(request: Optional[gr.Request]) -> Optional[str]:
    """Best-effort real client IP.

    On Hugging Face Spaces the client IP is available as ``client.host`` and is
    also propagated in ``x-forwarded-for`` (verified against
    gradio/request_ip_headers). Prefer the forwarded header chain, then the
    direct peer address.

    The *last* entry of ``x-forwarded-for`` is used, not the first: a client may
    send its own ``x-forwarded-for`` header, and the Space's proxy appends the
    address it actually saw. The first entry is therefore attacker-controlled,
    while the last one is the one appended by the trusted hop. Taking the first
    entry would let a caller rotate a spoofed value on every request and bypass
    the backend's per-client rate limit.
    """
    if request is None:
        return None
    raw_request = getattr(request, "request", None)
    if raw_request is None:
        return None
    try:
        headers = dict(raw_request.headers)
    except Exception:
        headers = {}
    forwarded_for = headers.get("x-forwarded-for", "")
    if forwarded_for:
        hops = [part.strip() for part in forwarded_for.split(",") if part.strip()]
        if hops:
            return hops[-1] or None
    for header_name in ("x-real-ip", "x-client-ip", "cf-connecting-ip"):
        value = headers.get(header_name, "")
        if value.strip():
            return value.strip()
    client = getattr(raw_request, "client", None)
    host = getattr(client, "host", None) if client is not None else None
    return host or None


class BackendBusyError(RuntimeError):
    pass


class BackendTimeoutError(TimeoutError):
    pass


# ---------- Request Logging ----------


def _configure_cache_dirs() -> None:
    global _persistent_root, _request_log_dir
    persistent_root = Path(os.environ.get("SPACE_PERSISTENT_ROOT", "/data")).expanduser()
    if not persistent_root.exists():
        logger.info("Persistent storage not detected. Request logs disabled.")
        return

    logs_dir = Path(
        os.environ.get("REQUEST_LOG_DIR", str(persistent_root / "logs"))
    ).expanduser()
    logs_dir.mkdir(parents=True, exist_ok=True)
    _persistent_root = persistent_root
    _request_log_dir = logs_dir
    logger.info(f"Persistent storage detected at {persistent_root}")
    logger.info(f"Request logs will be written to daily files under {_request_log_dir}")


_configure_cache_dirs()


def _append_request_log(payload: dict) -> None:
    if _request_log_dir is None:
        return
    now = datetime.now(timezone.utc)
    record = {"timestamp": now.isoformat(), **payload}
    log_path = _request_log_dir / f"{now.date().isoformat()}.jsonl"
    with log_path.open("a", encoding="utf-8") as fp:
        fp.write(json.dumps(record, ensure_ascii=False) + "\n")


def _begin_generation_request() -> int:
    global _active_generation_requests
    with _active_generation_lock:
        _active_generation_requests += 1
        return _active_generation_requests


def _end_generation_request() -> int:
    global _active_generation_requests
    with _active_generation_lock:
        _active_generation_requests = max(0, _active_generation_requests - 1)
        return _active_generation_requests


def _get_active_generation_requests() -> int:
    with _active_generation_lock:
        return _active_generation_requests


# ---------- Remote ASR & Denoise via HTTP API ----------


def _api_asr(audio_path: str, request: Optional[gr.Request] = None) -> str:
    """Call POST /asr on the nanovllm server to transcribe audio."""
    import requests

    path = Path(audio_path)
    wav_b64 = base64.b64encode(path.read_bytes()).decode("utf-8")
    wav_fmt = path.suffix.lstrip(".").lower() or "wav"

    with _backend_slot():
        try:
            resp = requests.post(
                f"{NANOVLLM_API_BASE}/asr",
                headers=_api_headers(request),
                json={"wav_base64": wav_b64, "wav_format": wav_fmt},
                timeout=_api_timeout("NANOVLLM_API_ASR_TIMEOUT", 30.0),
            )
        except requests.Timeout as exc:
            raise BackendTimeoutError("ASR request timed out") from exc
        if resp.status_code == 429:
            raise BackendBusyError("ASR backend is busy")
        resp.raise_for_status()
        return resp.json().get("text", "")


def _api_denoise(audio_path: str, request: Optional[gr.Request] = None) -> str:
    """Call POST /denoise on the nanovllm server, return path to denoised temp file.

    Must be called while already holding a backend slot (the generate path holds
    one for the whole request), so it does not acquire another one.
    """
    import requests

    path = Path(audio_path)
    wav_b64 = base64.b64encode(path.read_bytes()).decode("utf-8")
    wav_fmt = path.suffix.lstrip(".").lower() or "wav"

    try:
        resp = requests.post(
            f"{NANOVLLM_API_BASE}/denoise",
            headers=_api_headers(request),
            json={"wav_base64": wav_b64, "wav_format": wav_fmt},
            timeout=_api_timeout("NANOVLLM_API_DENOISE_TIMEOUT", 60.0),
        )
    except requests.Timeout as exc:
        raise BackendTimeoutError("Denoise request timed out") from exc
    if resp.status_code == 429:
        raise BackendBusyError("Denoise backend is busy")
    resp.raise_for_status()

    denoised_b64 = resp.json()["wav_base64"]
    denoised_bytes = base64.b64decode(denoised_b64)

    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".wav")
    tmp.write(denoised_bytes)
    tmp.close()
    return tmp.name


# ---------- Text Normalization (CPU-only, from VoxCPM text_normalize.py) ----------

_chinese_char_pattern = re.compile(r"[\u4e00-\u9fff]+")
_text_normalizer = None
_text_normalizer_lock = Lock()


def _contains_chinese(text: str) -> bool:
    return bool(_chinese_char_pattern.search(text))


def _replace_corner_mark(text: str) -> str:
    text = text.replace("\u00b2", "\u5e73\u65b9")
    text = text.replace("\u00b3", "\u7acb\u65b9")
    text = text.replace("\u221a", "\u6839\u53f7")
    text = text.replace("\u2248", "\u7ea6\u7b49\u4e8e")
    text = text.replace("<", "\u5c0f\u4e8e")
    return text


def _remove_bracket(text: str) -> str:
    text = text.replace("\uff08", " ").replace("\uff09", " ")
    text = text.replace("\u3010", " ").replace("\u3011", " ")
    text = text.replace("\u2018", "").replace("\u2019", "")
    text = text.replace("\u2014\u2014", " ")
    return text


def _spell_out_number(text: str, inflect_parser) -> str:
    new_text = []
    st = None
    for i, c in enumerate(text):
        if not c.isdigit():
            if st is not None:
                num_str = inflect_parser.number_to_words(text[st:i])
                new_text.append(num_str)
                st = None
            new_text.append(c)
        else:
            if st is None:
                st = i
    if st is not None and st < len(text):
        num_str = inflect_parser.number_to_words(text[st:])
        new_text.append(num_str)
    return "".join(new_text)


def _replace_blank(text: str) -> str:
    out_str = []
    for i, c in enumerate(text):
        if c == " ":
            if (
                i + 1 < len(text) and text[i + 1].isascii() and text[i + 1] != " "
                and i - 1 >= 0 and text[i - 1].isascii() and text[i - 1] != " "
            ):
                out_str.append(c)
        else:
            out_str.append(c)
    return "".join(out_str)


def _clean_markdown(md_text: str) -> str:
    import regex

    md_text = re.sub(r"```.*?```", "", md_text, flags=re.DOTALL)
    md_text = re.sub(r"`[^`]*`", "", md_text)
    md_text = re.sub(r"!\[[^\]]*\]\([^\)]+\)", "", md_text)
    md_text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", md_text)
    md_text = re.sub(r"^(\s*)-\s+", r"\1", md_text, flags=re.MULTILINE)
    md_text = re.sub(r"<[^>]+>", "", md_text)
    md_text = re.sub(r"^#{1,6}\s*", "", md_text, flags=re.MULTILINE)
    md_text = re.sub(r"\n\s*\n", "\n", md_text)
    md_text = md_text.strip()
    return md_text


def _clean_text(text: str) -> str:
    import regex

    text = _clean_markdown(text)
    text = regex.compile(r"\p{Emoji_Presentation}|\p{Emoji}\uFE0F", flags=regex.UNICODE).sub("", text)
    text = text.replace("\n", " ").replace("\t", " ")
    text = text.replace("\u201c", '"').replace("\u201d", '"')
    return text


def _get_text_normalizer():
    global _text_normalizer
    if _text_normalizer is not None:
        return _text_normalizer
    with _text_normalizer_lock:
        if _text_normalizer is not None:
            return _text_normalizer
        from wetext import Normalizer
        import inflect

        _text_normalizer = {
            "zh_tn": Normalizer(lang="zh", operator="tn", remove_erhua=True),
            "en_tn": Normalizer(lang="en", operator="tn"),
            "inflect": inflect.engine(),
        }
        logger.info("TextNormalizer loaded.")
    return _text_normalizer


def normalize_text(text: str) -> str:
    """Normalize text (numbers, dates, abbreviations) for TTS input."""
    tn = _get_text_normalizer()
    lang = "zh" if _contains_chinese(text) else "en"
    text = _clean_text(text)
    if lang == "zh":
        text = text.replace("=", "\u7b49\u4e8e")
        if re.search(r"([\d$%^*_+\u2265\u2264\u2260\u00d7\u00f7?=])", text):
            text = re.sub(r"(?<=[a-zA-Z0-9])-(?=\d)", " - ", text)
        text = tn["zh_tn"].normalize(text)
        text = _replace_blank(text)
        text = _replace_corner_mark(text)
        text = _remove_bracket(text)
    else:
        text = tn["en_tn"].normalize(text)
        text = _spell_out_number(text, tn["inflect"])
    return text


def _safe_prompt_wav_recognition(
    use_prompt_text: bool, prompt_wav: Optional[str], request: Optional[gr.Request] = None
) -> str:
    if not use_prompt_text or prompt_wav is None or not prompt_wav.strip():
        return ""
    try:
        return _api_asr(prompt_wav, request=request)
    except Exception as exc:
        logger.warning(f"ASR recognition failed: {exc}")
        raise gr.Error(_get_i18n_text("asr_failed_error", request)) from exc


# ---------- Audio helpers ----------


class AudioDecodeError(ValueError):
    """The uploaded audio could not be decoded by soundfile or ffprobe."""

    def __init__(self, path: str):
        super().__init__(f"Cannot determine audio duration: {path}")
        self.path = path


def _get_audio_duration_seconds(audio_path: str) -> float:
    import soundfile as sf
    try:
        info = sf.info(audio_path)
        return float(info.frames) / float(info.samplerate)
    except Exception:
        pass
    import subprocess
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", audio_path],
            capture_output=True, text=True, timeout=10,
        )
        if result.returncode == 0 and result.stdout.strip():
            return float(result.stdout.strip())
    except (FileNotFoundError, subprocess.TimeoutExpired, ValueError):
        pass
    raise AudioDecodeError(audio_path)


def _validate_reference_audio_duration(
    audio_path: str, request: Optional[gr.Request] = None
) -> None:
    try:
        duration_seconds = _get_audio_duration_seconds(audio_path)
    except AudioDecodeError as exc:
        # The file has a recognized extension but the contents are not decodable
        # (truncated upload, renamed file, unsupported codec). Reporting this as a
        # generic backend failure is misleading, so surface it as input validation.
        raise gr.Error(_get_i18n_text("reference_audio_unreadable_error", request)) from exc
    if duration_seconds > MAX_REFERENCE_AUDIO_SECONDS:
        raise gr.Error(_get_i18n_text("reference_audio_too_long_error", request))


# ---------- Nano-vLLM HTTP API Client ----------


def _api_generate(payload: dict, request: Optional[gr.Request] = None) -> str:
    """Call POST /generate, receive streaming MP3, save to temp file and return path."""
    import requests

    url = f"{NANOVLLM_API_BASE}/generate"
    logger.info("Calling POST /generate ...")
    tmp = None
    try:
        resp = requests.post(
            url,
            headers=_api_headers(request),
            json=payload,
            stream=True,
            timeout=_api_timeout("NANOVLLM_API_GENERATE_TIMEOUT", 120.0),
        )
        if resp.status_code == 429:
            raise BackendBusyError("Generate backend is busy")
        resp.raise_for_status()

        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".mp3")
        for chunk in resp.iter_content(chunk_size=64 * 1024):
            tmp.write(chunk)
        tmp.close()
        return tmp.name
    except requests.Timeout as exc:
        raise BackendTimeoutError("Generate request timed out") from exc
    except Exception:
        if tmp is not None:
            tmp.close()
        if tmp is not None and os.path.exists(tmp.name):
            os.unlink(tmp.name)
        raise


def _api_get_info() -> dict:
    import requests

    resp = requests.get(
        f"{NANOVLLM_API_BASE}/info",
        headers=_api_headers(),
        timeout=10,
    )
    resp.raise_for_status()
    return resp.json()


# ---------- Generation via HTTP API ----------


def generate_tts_audio(
    text_input: str,
    control_instruction: str = "",
    reference_wav_path_input: Optional[str] = None,
    use_prompt_text: bool = False,
    prompt_text_input: str = "",
    cfg_value_input: float = 2.0,
    do_normalize: bool = True,
    denoise: bool = True,
    seed_input: Optional[float] = None,
    accent_prompt_wav_path_input: Optional[str] = None,
    accent_prompt_text_input: str = "",
    request: Optional[gr.Request] = None,
) -> str:
    started_at = time.monotonic()
    active_at_start = _begin_generation_request()
    seed = _resolve_seed(seed_input)
    request_payload = {
        "event": "tts_request",
        "ui_language": _resolve_ui_language(request),
        "text": (text_input or "").strip(),
        "control_instruction": (control_instruction or "").strip(),
        "use_prompt_text": bool(use_prompt_text),
        "prompt_text": (prompt_text_input or "").strip(),
        "cfg_value": float(cfg_value_input),
        "do_normalize": bool(do_normalize),
        "denoise": bool(denoise),
        "seed": seed,
        "has_reference_audio": bool(reference_wav_path_input and reference_wav_path_input.strip()),
        "has_accent_prompt": bool(accent_prompt_wav_path_input and accent_prompt_wav_path_input.strip()),
        "active_generation_requests_at_start": active_at_start,
        "client_ip": _client_ip(request) if request is not None else None,
    }
    logger.info(
        "TTS request started: active=%s, has_ref=%s, use_prompt_text=%s",
        active_at_start,
        request_payload["has_reference_audio"],
        request_payload["use_prompt_text"],
    )
    if request_payload["has_reference_audio"]:
        try:
            request_payload["reference_audio_duration_seconds"] = round(
                _get_audio_duration_seconds(reference_wav_path_input), 3
            )
        except AudioDecodeError:
            request_payload["reference_audio_unreadable"] = True
        except Exception as exc:
            request_payload["reference_audio_duration_error"] = str(exc)

    try:
        text = (text_input or "").strip()
        if not text:
            raise ValueError("Please input text to synthesize.")

        control = (control_instruction or "").strip()
        final_text = f"({control}){text}" if control and not use_prompt_text else text

        if do_normalize:
            try:
                original = final_text
                final_text = normalize_text(final_text)
                if final_text != original:
                    logger.info(f"Text normalized: '{original[:60]}' -> '{final_text[:60]}'")
            except Exception as exc:
                logger.warning(f"Text normalization failed, using original: {exc}")

        prompt_text_clean = (prompt_text_input or "").strip()
        if use_prompt_text and not reference_wav_path_input:
            raise ValueError("Ultimate Cloning Mode requires a reference audio clip.")
        if use_prompt_text and not prompt_text_clean:
            raise ValueError(
                "Ultimate Cloning Mode requires a transcript. "
                "Please wait for ASR or fill it in manually."
            )
        if not use_prompt_text:
            prompt_text_clean = ""

        has_ref = reference_wav_path_input and reference_wav_path_input.strip()
        has_accent = bool(accent_prompt_wav_path_input and accent_prompt_wav_path_input.strip())
        accent_text_clean = (accent_prompt_text_input or "").strip()
        if has_accent and not has_ref:
            raise ValueError("Accent prompt requires a reference audio (combined mode).")
        if has_accent and not accent_text_clean:
            raise ValueError("Accent prompt requires its transcript text.")
        if has_accent and use_prompt_text:
            raise ValueError("Use either Ultimate Cloning or an accent prompt, not both.")
        ref_duration = 0.0
        if has_ref:
            _validate_reference_audio_duration(reference_wav_path_input, request)
        if has_accent:
            _validate_reference_audio_duration(accent_prompt_wav_path_input, request)
            try:
                ref_duration = _get_audio_duration_seconds(reference_wav_path_input)
            except AudioDecodeError:
                # Already surfaced by _validate_reference_audio_duration above.
                ref_duration = 0.0

        if len(final_text) > MAX_TARGET_TEXT_CHARS:
            raise TargetTextTooLongError(len(final_text), MAX_TARGET_TEXT_CHARS)

        # Character caps cannot express the engine's token budget: the same char
        # count can cost 12x more tokens in Khmer than in English. Size the prompt
        # in tokens and reject before spending a backend slot.
        text_tokens = _estimate_text_tokens(prompt_text_clean + final_text)
        if text_tokens is not None:
            audio_tokens = _estimate_audio_tokens(ref_duration)
            # Ultimate Cloning encodes the clip twice (reference + prompt latents).
            audio_copies = 2 if (has_ref and (use_prompt_text or has_accent)) else (1 if has_ref else 0)
            estimated = _estimate_prompt_tokens(text_tokens, audio_tokens, audio_copies)
            request_payload["estimated_prompt_tokens"] = estimated
            request_payload["prompt_token_budget"] = PROMPT_TOKEN_BUDGET
            if estimated > PROMPT_TOKEN_BUDGET:
                raise PromptTooLongError(estimated, PROMPT_TOKEN_BUDGET, audio_tokens)

        denoised_tmp = None
        api_payload: dict = {
            "target_text": final_text,
            "cfg_value": float(cfg_value_input),
            "seed": seed,
        }

        with _generation_slot(request):
            try:
                if has_ref:
                    actual_ref_path = reference_wav_path_input
                    if denoise:
                        logger.info("Applying server-side denoise to reference audio ...")
                        try:
                            denoised_tmp = _api_denoise(reference_wav_path_input, request=request)
                            actual_ref_path = denoised_tmp
                            logger.info("Denoise completed.")
                        except Exception as exc:
                            logger.warning(f"Denoise failed, using original audio: {exc}")

                    ref_path = Path(actual_ref_path)
                    wav_b64 = base64.b64encode(ref_path.read_bytes()).decode("utf-8")
                    wav_fmt = ref_path.suffix.lstrip(".").lower() or "wav"

                    # Combined mode: reference audio = identity (the user's own
                    # voice), prompt audio = accent/prosody sample to continue
                    # from. The backend accepts prompt_* and ref_audio_* together
                    # (nanovllm-voxcpm generate.py) and the model builds a
                    # reference-isolation prefix + continuation suffix.
                    if has_accent:
                        logger.info("[Combined mode] reference voice + accent prompt")
                        accent_path = Path(accent_prompt_wav_path_input)
                        accent_b64 = base64.b64encode(accent_path.read_bytes()).decode("utf-8")
                        accent_fmt = accent_path.suffix.lstrip(".").lower() or "wav"
                        api_payload["prompt_wav_base64"] = accent_b64
                        api_payload["prompt_wav_format"] = accent_fmt
                        api_payload["prompt_text"] = accent_text_clean
                        api_payload["ref_audio_wav_base64"] = wav_b64
                        api_payload["ref_audio_wav_format"] = wav_fmt
                    elif use_prompt_text:
                        logger.info("[Ultimate Cloning] reference audio + transcript")
                        api_payload["prompt_wav_base64"] = wav_b64
                        api_payload["prompt_wav_format"] = wav_fmt
                        api_payload["prompt_text"] = prompt_text_clean
                        api_payload["ref_audio_wav_base64"] = wav_b64
                        api_payload["ref_audio_wav_format"] = wav_fmt
                    else:
                        logger.info("[Controllable Cloning] reference audio only")
                        api_payload["ref_audio_wav_base64"] = wav_b64
                        api_payload["ref_audio_wav_format"] = wav_fmt
                else:
                    logger.info(f"[Voice Design] control: {control[:50] if control else 'None'}")

                logger.info(f"Generating: '{final_text[:80]}...'")
                mp3_path = _api_generate(api_payload, request=request)
            finally:
                if denoised_tmp and os.path.exists(denoised_tmp):
                    try:
                        os.unlink(denoised_tmp)
                    except OSError:
                        pass

        try:
            duration_seconds = round(time.monotonic() - started_at, 3)
            _append_request_log(
                {**request_payload, "status": "success", "duration_seconds": duration_seconds}
            )
        except Exception as exc:
            logger.warning(f"Failed to append request log: {exc}")

        return mp3_path

    except SessionBusyError as exc:
        duration_seconds = round(time.monotonic() - started_at, 3)
        logger.warning("Concurrent generation limit reached for %s", exc.scope)
        try:
            _append_request_log(
                {
                    **request_payload,
                    "status": "session_busy",
                    "limit_scope": exc.scope,
                    "duration_seconds": duration_seconds,
                }
            )
        except Exception:
            pass
        raise gr.Error(_get_i18n_text("session_busy_error", request)) from exc
    except TargetTextTooLongError as exc:
        duration_seconds = round(time.monotonic() - started_at, 3)
        try:
            _append_request_log(
                {
                    **request_payload,
                    "status": "rejected",
                    "error": str(exc),
                    "duration_seconds": duration_seconds,
                }
            )
        except Exception:
            pass
        raise gr.Error(
            _get_i18n_text("target_text_too_long_error", request).format(
                max_chars=exc.max_chars
            )
        ) from exc
    except PromptTooLongError as exc:
        duration_seconds = round(time.monotonic() - started_at, 3)
        logger.warning(
            "Prompt too long: ~%s tokens > budget %s (audio %s tokens)",
            exc.estimated_tokens,
            exc.budget,
            exc.audio_tokens,
        )
        try:
            _append_request_log(
                {
                    **request_payload,
                    "status": "rejected",
                    "error": str(exc),
                    "estimated_prompt_tokens": exc.estimated_tokens,
                    "duration_seconds": duration_seconds,
                }
            )
        except Exception:
            pass
        raise gr.Error(
            _get_i18n_text("prompt_too_long_error", request).format(
                estimated_tokens=exc.estimated_tokens,
                budget=exc.budget,
            )
        ) from exc
    except BackendBusyError as exc:
        duration_seconds = round(time.monotonic() - started_at, 3)
        logger.warning("TTS backend busy after %.3fs: %s", duration_seconds, exc)
        try:
            _append_request_log(
                {**request_payload, "status": "backend_busy", "error": str(exc), "duration_seconds": duration_seconds}
            )
        except Exception:
            pass
        raise gr.Error(_get_i18n_text("backend_busy_error", request)) from exc
    except BackendTimeoutError as exc:
        duration_seconds = round(time.monotonic() - started_at, 3)
        logger.warning("TTS backend timeout after %.3fs: %s", duration_seconds, exc)
        try:
            _append_request_log(
                {**request_payload, "status": "backend_timeout", "error": str(exc), "duration_seconds": duration_seconds}
            )
        except Exception:
            pass
        raise gr.Error(_get_i18n_text("backend_timeout_error", request)) from exc
    except (ValueError, gr.Error) as exc:
        duration_seconds = round(time.monotonic() - started_at, 3)
        try:
            _append_request_log(
                {**request_payload, "status": "rejected", "error": str(exc), "duration_seconds": duration_seconds}
            )
        except Exception:
            pass
        if isinstance(exc, gr.Error):
            raise
        raise gr.Error(str(exc)) from exc
    except Exception as exc:
        duration_seconds = round(time.monotonic() - started_at, 3)
        logger.exception("Generation failed")
        try:
            _append_request_log(
                {**request_payload, "status": "error", "error": str(exc), "duration_seconds": duration_seconds}
            )
        except Exception:
            pass
        raise gr.Error(_get_i18n_text("backend_retry_error", request)) from exc
    finally:
        remaining = _end_generation_request()
        logger.info(
            "TTS request finished: duration=%.3fs, remaining_active=%s",
            time.monotonic() - started_at,
            remaining,
        )


# ---------- Inline i18n (en + zh-CN) ----------


_USAGE_INSTRUCTIONS_EN = (
    "**VoxCPM2 — Three Modes of Speech Generation:**\n\n"
    "🎨 **Voice Design** — Create a brand-new voice  \n"
    "No reference audio required. Describe the desired voice characteristics "
    "(gender, age, tone, emotion, pace …) in **Control Instruction**, and VoxCPM2 "
    "will craft a unique voice from your description alone.\n\n"
    "🎛️ **Controllable Cloning** — Clone a voice with optional style guidance  \n"
    "Upload a reference audio clip, then use **Control Instruction** to steer "
    "emotion, speaking pace, and overall style while preserving the original timbre.\n\n"
    "🎙️ **Ultimate Cloning** — Reproduce every vocal nuance through audio continuation  \n"
    "Turn on **Ultimate Cloning Mode** and provide (or auto-transcribe) the reference audio's transcript. "
    "The model treats the reference clip as a spoken prefix and seamlessly **continues** from it, faithfully preserving every vocal detail."
    "Note: This mode will disable Control Instruction.\n\n"
    "### [A Voice Chef's Guide to VoxCPM2](https://voxcpm.readthedocs.io/en/latest/cookbook.html)"
)

_EXAMPLES_FOOTER_EN = (
    "---\n"
    "**💡 Voice Description Examples:**  \n"
    "Try the following Control Instructions to explore different voices:  \n\n"
    "**Example 1 — Gentle & Melancholic Girl**  \n"
    '`Control Instruction`: *"A young girl with a soft, sweet voice. '
    'Speaks slowly with a melancholic, slightly tsundere tone."*  \n'
    '`Target Text`: *"I never asked you to stay… It\'s not like I care or anything. '
    'But… why does it still hurt so much now that you\'re gone?"*  \n\n'
    "**Example 2 — Laid-Back Surfer Dude**  \n"
    '`Control Instruction`: *"Relaxed young male voice, slightly nasal, '
    'lazy drawl, very casual and chill."*  \n'
    '`Target Text`: *"Dude, did you see that set? The waves out there are totally gnarly today. '
    "Just catching barrels all morning — it's like, totally righteous, you know what I mean?\"*"
)

_USAGE_INSTRUCTIONS_ZH = (
    "**VoxCPM2 — 三种语音生成方式：**\n\n"
    "🎨 **声音设计（Voice Design）**  \n"
    "无需参考音频。在 **Control Instruction** 中描述目标音色特征"
    "（性别、年龄、语气、情绪、语速等），VoxCPM2 即可为你从零创造独一无二的声音。\n\n"
    "🎛️ **可控克隆（Controllable Cloning）**  \n"
    "上传参考音频，同时可选地使用 **Control Instruction** 来指定情绪、语速、风格等表达方式，"
    "在保留原始音色的基础上灵活控制说话风格。\n\n"
    "🎙️ **极致克隆（Ultimate Cloning）**  \n"
    "开启 **极致克隆模式** 并提供参考音频的文字内容（可自动识别）。"
    "模型会将参考音频视为已说出的前文，以**音频续写**的方式完整还原参考音频中的所有声音细节。"
    "注意：该模式与可控克隆模式互斥，将禁用Control Instruction。\n\n"
    "### [VoxCPM 2 最佳实践指南](https://voxcpm.readthedocs.io/en/latest/cookbook.html)\n\n"
)

_EXAMPLES_FOOTER_ZH = (
    "---\n"
    "**💡 声音描述示例（中英文均可）：**  \n\n"
    "**示例 1 — 深宫太后**  \n"
    '`Control Instruction`: *"中老年女性，声音低沉阴冷，语速缓慢而有力，'
    '字字深思熟虑，带有深不可测的城府与威慑感。"*  \n'
    '`Target Text`: *"哀家在这深宫待了四十年，什么风浪没见过？你以为瞒得过哀家？"*  \n\n'
    "**示例 2 — 暴躁驾校教练**  \n"
    '`Control Instruction`: *"暴躁的中年男声，语速快，充满无奈和愤怒"*  \n'
    '`Target Text`: *"踩离合！踩刹车啊！你往哪儿开呢？前面是树你看不见吗？'
    '我教了你八百遍了，打死方向盘！你是不是想把车给我开到沟里去？"*  \n\n'
    "---\n"
    "**🗣️ 方言生成指南：**  \n"
    "要生成地道的方言语音，请在 **Target Text** 中直接使用方言词汇和句式，"
    "并在 **Control Instruction** 中描述方言特征。  \n\n"
    "**示例 — 广东话**  \n"
    '`Control Instruction`: *"粤语，中年男性，语气平淡"*  \n'
    '✅ 正确（粤语表达）：*"伙計，唔該一個A餐，凍奶茶少甜！"*  \n'
    '❌ 错误（普通话原文）：*"伙计，麻烦来一个A餐，冻奶茶少甜！"*  \n\n'
    "**示例 — 河南话**  \n"
    '`Control Instruction`: *"河南话，接地气的大叔"*  \n'
    '✅ 正确（河南话表达）：*"恁这是弄啥嘞？晌午吃啥饭？"*  \n'
    '❌ 错误（普通话原文）：*"你这是在干什么呢？中午吃什么饭？"*  \n\n'
    "🤖 **小技巧：** 不知道方言怎么写？可以用豆包、DeepSeek、Kimi 等 AI 助手"
    "将普通话翻译为方言文本，再粘贴到 Target Text 中即可。  \n\n"
)

_I18N_TRANSLATIONS = {
    "en": {
        "reference_audio_label": "🎤 Reference Audio (optional — upload for cloning)",
        "show_prompt_text_label": "🎙️ Ultimate Cloning Mode (transcript-guided cloning)",
        "show_prompt_text_info": "Auto-transcribes reference audio for every vocal nuance reproduced. Control Instruction will be disabled when active.",
        "prompt_text_label": "Transcript of Reference Audio (auto-filled via ASR, editable)",
        "prompt_text_placeholder": "The transcript of your reference audio will appear here …",
        "control_label": "🎛️ Control Instruction (optional — supports Chinese & English)",
        "control_placeholder": "e.g. A warm young woman / 年轻女性，温柔甜美 / Excited and fast-paced",
        "target_text_label": "✍️ Target Text — the content to speak",
        "generate_btn": "🔊 Generate Speech",
        "generated_audio_label": "Generated Audio",
        "advanced_settings_title": "⚙️ Advanced Settings",
        "ref_denoise_label": "Reference audio enhancement",
        "ref_denoise_info": "Apply ZipEnhancer denoising to the reference audio before cloning",
        "normalize_label": "Text normalization",
        "normalize_info": "Normalize numbers, dates, and abbreviations via wetext",
        "cfg_label": "CFG (guidance scale)",
        "cfg_info": "Higher → closer to the prompt / reference; lower → more creative variation",
        "reference_audio_too_long_error": "Reference audio is too long. Please upload audio no longer than 50 seconds.",
        "reference_audio_unreadable_error": "This reference audio could not be read. Please check that the file is a valid audio file (the upload may be truncated or use an unsupported codec) and try again.",
        "denoise_busy_error": "Too many reference-audio enhancement requests are running. Please try again in a moment.",
        "denoise_failed_error": "Reference audio enhancement failed. Please try disabling denoise or use a cleaner clip.",
        "backend_retry_error": "The backend is temporarily unstable. Please try again in a moment.",
        "backend_busy_error": "The backend is busy. Please wait for your turn in the queue and try again.",
        "backend_timeout_error": "The backend request timed out. Please try shorter text or reference audio.",
        "session_busy_error": "You already have a generation in progress. Please wait for it to finish before starting another one.",
        "target_text_too_long_error": "Target text is too long (limit: {max_chars} characters). Please split it into shorter chunks.",
        "prompt_too_long_error": "This input is too long for the model to process: about {estimated_tokens} tokens, but the limit is {budget}. Scripts such as Khmer, Burmese or Thai use several tokens per character, so the same character count can be far heavier than English. Please shorten the text, the reference transcript, or the reference audio.",
        "asr_failed_error": "ASR failed. Please fill the transcript manually or try another reference audio.",
        "usage_instructions": _USAGE_INSTRUCTIONS_EN,
        "examples_footer": _EXAMPLES_FOOTER_EN,
    },
    "zh-CN": {
        "reference_audio_label": "🎤 参考音频（可选 — 上传后用于克隆）",
        "show_prompt_text_label": "🎙️ 极致克隆模式（基于文本引导的极致克隆）",
        "show_prompt_text_info": "自动识别参考音频文本，完整还原音色、节奏、情感等全部声音细节。开启后 Control Instruction 将暂时禁用",
        "prompt_text_label": "参考音频内容文本（ASR 自动填充，可手动编辑）",
        "prompt_text_placeholder": "参考音频的文字内容将自动识别并显示在此处 …",
        "control_label": "🎛️ Control Instruction（可选 — 支持中英文描述）",
        "control_placeholder": "如：年轻女性，温柔甜美 / A warm young woman / 暴躁老哥，语速飞快",
        "target_text_label": "✍️ Target Text — 要合成的目标文本",
        "generate_btn": "🔊 开始生成",
        "generated_audio_label": "生成结果",
        "advanced_settings_title": "⚙️ 高级设置",
        "ref_denoise_label": "参考音频降噪增强",
        "ref_denoise_info": "克隆前使用 ZipEnhancer 对参考音频进行降噪处理",
        "normalize_label": "文本规范化",
        "normalize_info": "自动规范化数字、日期及缩写（基于 wetext）",
        "cfg_label": "CFG（引导强度）",
        "cfg_info": "数值越高 → 越贴合提示/参考音色；数值越低 → 生成风格更自由",
        "reference_audio_too_long_error": "参考音频太长了，请上传不超过 50 秒的音频。",
        "reference_audio_unreadable_error": "无法读取该参考音频。请确认文件是有效的音频格式（可能上传不完整，或使用了暂不支持的编码），然后重试。",
        "denoise_busy_error": "当前参考音频降噪请求过多，请稍后再试。",
        "denoise_failed_error": "参考音频降噪失败，请尝试关闭降噪或更换更干净的音频。",
        "backend_retry_error": "后端暂时不稳定，请稍后再试。",
        "backend_busy_error": "后端当前繁忙，请等待排队后重试。",
        "backend_timeout_error": "后端请求超时，请尝试缩短文本或参考音频后重试。",
        "session_busy_error": "你已有一个生成任务在进行中，请等待完成后再提交新的任务。",
        "target_text_too_long_error": "目标文本过长（上限 {max_chars} 字符），请拆分成更短的段落。",
        "prompt_too_long_error": "输入超出模型处理上限：约 {estimated_tokens} tokens，上限为 {budget}。高棉语、缅甸语、泰语等文字每个字符会占多个 token，同样字符数可能远重于英文。请缩短目标文本、参考音频文本或参考音频。",
        "asr_failed_error": "ASR 识别失败，请手动填写参考音频文本，或更换一段参考音频后重试。",
        "usage_instructions": _USAGE_INSTRUCTIONS_ZH,
        "examples_footer": _EXAMPLES_FOOTER_ZH,
    },
    "zh-Hans": None,
    "zh": None,
}
_I18N_TRANSLATIONS["zh-Hans"] = _I18N_TRANSLATIONS["zh-CN"]
_I18N_TRANSLATIONS["zh"] = _I18N_TRANSLATIONS["zh-CN"]

for _d in _I18N_TRANSLATIONS.values():
    if _d is not None:
        for _k, _v in _I18N_TRANSLATIONS["en"].items():
            _d.setdefault(_k, _v)

I18N = gr.I18n(**_I18N_TRANSLATIONS)


def _resolve_ui_language(request: Optional[gr.Request] = None) -> str:
    if request is None:
        return "en"
    accept_language = str(request.headers.get("accept-language", "")).lower()
    if accept_language.startswith("zh"):
        return "zh-CN"
    return "en"


def _get_i18n_text(key: str, request: Optional[gr.Request] = None) -> str:
    locale = _resolve_ui_language(request)
    return _I18N_TRANSLATIONS.get(locale, _I18N_TRANSLATIONS["en"]).get(
        key, _I18N_TRANSLATIONS["en"].get(key, key)
    )


# ---------- Gradio queue hardening ----------
#
# Gradio's Queue keeps a per-session message channel in an LRUCache(2000) and
# hands out queue position updates with a bare subscript:
#
#     def send_message(self, event, event_message):
#         ...
#         messages = self.pending_messages_per_session[event.session_hash]   # KeyError
#
# That entry disappears whenever a client cancels or disconnects (routes.py does
# an explicit `del`) or when the LRU evicts an old session. broadcast_estimations
# is called from start_processing's dispatch loop, so a missing entry raises
# KeyError inside that loop, and its `finally` sets self.stopped = True. The task
# is started with a bare create_task and has no done callback, so nothing logs it.
#
# Result: the process stays up, /health returns 200 and the page still loads, but
# every queue/join returns 503 {"detail": "Queue is stopped."} and retrying never
# helps -- only a restart recovers it. Verified on the live Space on 11-11.
#
# Upstream added event_analytics bounds in 6.25 but left this path unguarded, so
# patch send_message here: skip the message when the session is already gone.
def _harden_gradio_queue() -> None:
    from gradio.queueing import Queue

    original = getattr(Queue, "send_message", None)
    if original is None or getattr(original, "_voxcpm_hardened", False):
        return

    def send_message(self, event, event_message):
        if not getattr(event, "alive", True):
            return
        pending = getattr(self, "pending_messages_per_session", None)
        if pending is None:
            return
        messages = pending.get(event.session_hash)
        if messages is None:
            # The client is gone (cancelled, disconnected, or LRU-evicted).
            # Dropping the update keeps the queue loop alive.
            return
        event_message.event_id = event._id
        try:
            messages.put_nowait(event_message)
        except Exception:
            # A full or already-closed channel must never kill the queue loop.
            pass

    send_message._voxcpm_hardened = True
    Queue.send_message = send_message


_harden_gradio_queue()


# ---------- Theme & CSS ----------

DEFAULT_TARGET_TEXT = (
    "VoxCPM2 is a creative multilingual TTS model from ModelBest, "
    "designed to generate highly realistic speech."
)

_CUSTOM_CSS = """
.logo-container {
    text-align: center;
    margin: 0.5rem 0 1rem 0;
}
.logo-container img {
    height: 80px;
    width: auto;
    max-width: 200px;
    display: inline-block;
}

/* Toggle switch style */
.switch-toggle {
    padding: 8px 12px;
    border-radius: 8px;
    background: var(--block-background-fill);
}
.switch-toggle input[type="checkbox"] {
    appearance: none;
    -webkit-appearance: none;
    width: 44px;
    height: 24px;
    background: #ccc;
    border-radius: 12px;
    position: relative;
    cursor: pointer;
    transition: background 0.3s ease;
    flex-shrink: 0;
}
.switch-toggle input[type="checkbox"]::after {
    content: "";
    position: absolute;
    top: 2px;
    left: 2px;
    width: 20px;
    height: 20px;
    background: white;
    border-radius: 50%;
    transition: transform 0.3s ease;
    box-shadow: 0 1px 3px rgba(0,0,0,0.2);
}
.switch-toggle input[type="checkbox"]:checked {
    background: var(--color-accent);
}
.switch-toggle input[type="checkbox"]:checked::after {
    transform: translateX(20px);
}
"""

_APP_THEME = gr.themes.Soft(
    primary_hue="blue",
    secondary_hue="gray",
    neutral_hue="slate",
    font=[gr.themes.GoogleFont("Inter"), "Arial", "sans-serif"],
)


# ---------- UI ----------


def create_demo_interface():
    assets_dir = Path.cwd().absolute() / "assets"
    if assets_dir.exists():
        gr.set_static_paths(paths=[assets_dir])

    def _on_toggle_instant(checked):
        if checked:
            return (
                gr.update(visible=True, value="", placeholder="Recognizing reference audio..."),
                gr.update(visible=False),
            )
        return (
            gr.update(visible=False),
            gr.update(visible=True, interactive=True),
        )

    def _run_asr_if_needed(checked, audio_path, request: gr.Request = None):
        if not checked or not audio_path:
            return gr.update()
        logger.info("Running ASR on reference audio...")
        asr_text = _safe_prompt_wav_recognition(True, audio_path, request=request)
        logger.info(f"ASR result: {asr_text[:60]}...")
        return gr.update(
            value=asr_text,
            placeholder=_get_i18n_text("prompt_text_placeholder", request),
        )

    with gr.Blocks() as interface:
        if (assets_dir / "voxcpm_logo.png").exists():
            gr.HTML(
                '<div class="logo-container">'
                '<img src="/gradio_api/file=assets/voxcpm_logo.png" alt="VoxCPM Logo">'
                "</div>"
            )

        gr.Markdown(I18N("usage_instructions"))

        with gr.Row():
            with gr.Column():
                reference_wav = gr.Audio(
                    sources=["upload", "microphone"],
                    type="filepath",
                    label=I18N("reference_audio_label"),
                )
                show_prompt_text = gr.Checkbox(
                    value=False,
                    label=I18N("show_prompt_text_label"),
                    info=I18N("show_prompt_text_info"),
                    elem_classes=["switch-toggle"],
                )
                prompt_text = gr.Textbox(
                    value="",
                    label=I18N("prompt_text_label"),
                    placeholder=I18N("prompt_text_placeholder"),
                    lines=2,
                    visible=False,
                )
                control_instruction = gr.Textbox(
                    value="",
                    label=I18N("control_label"),
                    placeholder=I18N("control_placeholder"),
                    lines=2,
                )
                text = gr.Textbox(
                    value=DEFAULT_TARGET_TEXT,
                    label=I18N("target_text_label"),
                    lines=3,
                )

                with gr.Accordion(I18N("advanced_settings_title"), open=False):
                    DoDenoisePromptAudio = gr.Checkbox(
                        value=False,
                        label=I18N("ref_denoise_label"),
                        elem_classes=["switch-toggle"],
                        info=I18N("ref_denoise_info"),
                    )
                    DoNormalizeText = gr.Checkbox(
                        value=False,
                        label=I18N("normalize_label"),
                        elem_classes=["switch-toggle"],
                        info=I18N("normalize_info"),
                    )
                    cfg_value = gr.Slider(
                        minimum=1.0,
                        maximum=3.0,
                        value=2.0,
                        step=0.1,
                        label=I18N("cfg_label"),
                        info=I18N("cfg_info"),
                    )
                    seed_input = gr.Number(
                        value=DEFAULT_SEED,
                        precision=0,
                        minimum=-1,
                        maximum=4294967295,
                        label="Seed (FINAL33 lock, -1 = random)",
                        info="Fixed seed makes the same text + reference reproduce the same voice. Used seed is recorded in the request log.",
                    )
                    accent_prompt_wav = gr.Audio(
                        sources=["upload"],
                        type="filepath",
                        label="Accent prompt audio (optional, combined mode)",
                        info="A short clip of the target accent. Reference audio keeps the speaker identity; this clip drives accent and rhythm.",
                    )
                    accent_prompt_text = gr.Textbox(
                        value="",
                        label="Accent prompt transcript (required with accent audio)",
                        lines=2,
                    )
                run_btn = gr.Button(I18N("generate_btn"), variant="primary", size="lg")

            with gr.Column():
                audio_output = gr.Audio(label=I18N("generated_audio_label"))
                gr.Markdown(I18N("examples_footer"))

        show_prompt_text.change(
            fn=_on_toggle_instant,
            inputs=[show_prompt_text],
            outputs=[prompt_text, control_instruction],
        ).then(
            fn=_run_asr_if_needed,
            inputs=[show_prompt_text, reference_wav],
            outputs=[prompt_text],
            concurrency_id="tts_asr",
            concurrency_limit=ASR_CONCURRENCY_LIMIT,
        )

        run_btn.click(
            fn=generate_tts_audio,
            inputs=[
                text,
                control_instruction,
                reference_wav,
                show_prompt_text,
                prompt_text,
                cfg_value,
                DoNormalizeText,
                DoDenoisePromptAudio,
                seed_input,
                accent_prompt_wav,
                accent_prompt_text,
            ],
            outputs=[audio_output],
            show_progress=True,
            api_name="generate",
            concurrency_id="tts_generate",
            concurrency_limit=GENERATE_CONCURRENCY_LIMIT,
        )

    return interface


def run_demo(
    server_name: str = "0.0.0.0", server_port: int = 7860, show_error: bool = True
):
    interface = create_demo_interface()
    interface.queue(
        max_size=_get_int_env("GRADIO_QUEUE_MAX_SIZE", 200),
        default_concurrency_limit=_get_int_env("GRADIO_DEFAULT_CONCURRENCY_LIMIT", 1),
    ).launch(
        server_name=server_name,
        server_port=int(os.environ.get("PORT", server_port)),
        show_error=show_error,
        i18n=I18N,
        theme=_APP_THEME,
        css=_CUSTOM_CSS,
        # Pin SSR off. Gradio >= 6.25 starts a Node front proxy when SSR is on,
        # which moves the app to a different internal port and adds a hot-reload
        # supervisor -- an architecture change, not a version bump. It also
        # ignores GRADIO_SSR_MODE here on purpose: the Spaces runtime may export
        # that variable, and we do not want the serving topology to depend on it.
        ssr_mode=False,
    )


if __name__ == "__main__":
    run_demo()
