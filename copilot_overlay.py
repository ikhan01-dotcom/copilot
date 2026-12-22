"""
Live Interview Copilot (Multi-User / Personalized Edition)
Semi-transparent, always-on-top desktop overlay with best-effort Windows capture protection.
Loads personalized profile, custom 1-click topic buttons, and intent matchers from user_profile.json.
"""
import sys
import os
import io
import time
import json
import threading
import queue
import re
import base64
import tempfile
import ctypes
from ctypes import wintypes
import struct
import zlib
import collections
from answer_layout import numbered_answer
from recall import CARDS, card_key, recall_points
from practice_bank import lookup as bank_lookup, technical_detail, related_context
from local_engine import LiveSpeech, LocalAnswers

# Enable Per-Monitor DPI awareness so screen capture & overlay crispness are 1:1
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

import win32gui
import win32con

APP_TITLE = "Interview Copilot"
try:
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Copilot.InterviewPractice")
except Exception:
    pass

import numpy as np
import scipy.io.wavfile as wavfile
import soundcard as sc
import speech_recognition as sr
import tkinter as tk
from tkinter import ttk, messagebox
import http.client
import ssl
import urllib.request
import urllib.error

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(SCRIPT_DIR, "config.json")
PROFILE_FILE = os.path.join(SCRIPT_DIR, "user_profile.json")

def load_config():
    defaults = {
        "gemini_api_key": "",
        "openrouter_api_key": "",
        "deepgram_api_key": "",
        "active_provider": "auto",
        "answer_language": "English",
    }
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                cfg = defaults.copy(); cfg.update(json.load(f))
                if cfg.get("deepgram_protected"):
                    try:
                        import win32crypt
                        cfg["deepgram_api_key"] = win32crypt.CryptUnprotectData(base64.b64decode(cfg["deepgram_protected"]), None, None, None, 1)[1].decode()
                    except Exception: cfg["deepgram_api_key"] = ""
                return cfg
        except Exception:
            pass
    return defaults

def save_config(cfg):
    try:
        saved = dict(cfg); key = saved.pop("deepgram_api_key", "")
        if key:
            import win32crypt
            saved["deepgram_protected"] = base64.b64encode(win32crypt.CryptProtectData(key.encode(), "Deepgram", None, None, None, 1)).decode("ascii")
        with tempfile.NamedTemporaryFile(mode="w", dir=SCRIPT_DIR, delete=False, encoding="utf-8") as f:
            json.dump(saved, f, indent=2); temp = f.name
        os.replace(temp, CONFIG_FILE)
    except Exception:
        pass

def load_profile():
    if os.path.exists(PROFILE_FILE):
        try:
            with open(PROFILE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    with open(os.path.join(SCRIPT_DIR, "profile.example.json"), encoding="utf-8") as f:
        return json.load(f)

# ─────────────────────────────────────────────
# SPEECH TRANSCRIPTION & LLM CALLERS (Gemini 3.5 & OpenRouter)
# ─────────────────────────────────────────────
INTERVIEW_CUSTOM_VOCAB = [
    "Embedded C", "bare-metal", "I2C", "SPI", "UART",
    "CAN bus", "RS-485", "SDA", "SCL", "MOSI", "MISO", "CPOL", "CPHA", "8051",
    "TMOD", "TCON", "SCON", "DPTR", "ATmega328P", "ARM Cortex", "FreeRTOS", "RTOS",
    "Watchdog Timer", "Single Event Upset", "SEU", "Triple Modular Redundancy", "TMR",
    "EPS", "MPPT", "PWM", "OBC", "ADCS", "TMTC", "DMA", "ISR",
    "volatile", "brownout", "Safe Mode", "CubeSat", "clock stretching"
]

CANDIDATE_MODELS = [
    ("gemini-3.5-flash-lite", "minimal"),
    ("gemini-3.1-flash-lite", "minimal"),
    ("gemini-flash-lite-latest", None),
    ("gemini-4-hydrogen", "low"),
]

class _KeepAlivePool:
    """Thread-safe HTTPS keep-alive pool to avoid repeat TCP+TLS handshakes (~250-400ms saved per call)."""
    def __init__(self, max_per_host=4):
        self._lock = threading.Lock()
        self._pools = {}
        self._max_per_host = max_per_host
        self._ssl_ctx = ssl.create_default_context()

    def acquire(self, host, timeout=6.0):
        now = time.monotonic()
        with self._lock:
            q = self._pools.get(host)
            while q:
                conn, ts = q.pop()
                if now - ts < 45.0 and conn.sock is not None:
                    conn.timeout = timeout
                    try:
                        conn.sock.settimeout(timeout)
                    except Exception:
                        pass
                    return conn, True
                try:
                    conn.close()
                except Exception:
                    pass
        return http.client.HTTPSConnection(host, timeout=timeout, context=self._ssl_ctx), False

    def release(self, host, conn):
        if conn is None or conn.sock is None:
            return
        with self._lock:
            q = self._pools.setdefault(host, collections.deque())
            if len(q) >= self._max_per_host:
                old, _ = q.popleft()
                try:
                    old.close()
                except Exception:
                    pass
            q.append((conn, time.monotonic()))

    def prewarm(self, host, timeout=4.0):
        def _warm():
            try:
                conn = http.client.HTTPSConnection(host, timeout=timeout, context=self._ssl_ctx)
                conn.connect()
                self.release(host, conn)
            except Exception:
                pass
        threading.Thread(target=_warm, daemon=True).start()

_HTTP_POOL = _KeepAlivePool()

def _https_post(host, path, body_bytes, headers, timeout=6.5):
    """POST using a pooled keep-alive HTTPS connection with automatic 1-time reconnect on stale sockets."""
    req_headers = dict(headers)
    req_headers.setdefault("Connection", "keep-alive")
    conn, reused = _HTTP_POOL.acquire(host, timeout=timeout)
    try:
        conn.request("POST", path, body=body_bytes, headers=req_headers)
        resp = conn.getresponse()
        return conn, resp
    except (http.client.HTTPException, OSError):
        try:
            conn.close()
        except Exception:
            pass
        if not reused:
            raise
        fresh = http.client.HTTPSConnection(host, timeout=timeout, context=_HTTP_POOL._ssl_ctx)
        fresh.request("POST", path, body=body_bytes, headers=req_headers)
        resp = fresh.getresponse()
        return fresh, resp

def _extract_gemini_text(data):
    chunks = []
    for step in data.get("steps", []):
        if step.get("type") == "model_output":
            for item in step.get("content", []):
                if item.get("type") == "text" and item.get("text"):
                    chunks.append(item["text"])
    if not chunks:
        for out in data.get("outputs", []):
            if out.get("type") == "text" and out.get("text"):
                chunks.append(out["text"])
    return " ".join(chunks)

def _clean_spoken_text(text, preserve_newlines=False):
    if not text:
        return ""
    # Strip markdown bold/headers/bullets so spoken answers read cleanly
    cleaned = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
    cleaned = re.sub(r"(?m)^\s*[-*•]\s+", "", cleaned)
    if preserve_newlines:
        lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in cleaned.splitlines()]
        non_empty = [ln for ln in lines if ln]
        return "\n\n".join(non_empty).strip()
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned

def _normalize_tech_transcript(text):
    """Fixes common phonetic mishearings from fallback STT on Indian technical interviews."""
    if not text:
        return ""
    t = text.strip()
    replacements = [
        (r"\b(?:i\s*(?:to|too|two)\s*see|i\s*2\s*c|eye\s*to\s*see)\b", "I2C"),
        (r"\ba\s+d\s+c\b", "ADC"),
        (r"\bd\s+m\s+a\b", "DMA"),
        (r"\b(?:you\s*art|u\s*art)\b", "UART"),
        (r"\b(?:s\s*p\s*i)\b", "SPI"),
        (r"\b(?:team\s*mode|t\s*mode|t\s*mod)\b", "TMOD"),
        (r"\b(?:t\s*con)\b", "TCON"),
        (r"\b(?:s\s*con)\b", "SCON"),
        (r"\b(?:free\s*r\s*tos|free\s*our\s*toss|free\s*rtos)\b", "FreeRTOS"),
        (r"\b(?:s\s*e\s*u)\b", "SEU"),
        (r"\b(?:i\s*s\s*r)\b", "ISR"),
        (r"\b(?:l\s*298\s*and|l\s*298\s*n)\b", "L298N"),
        (r"\b(?:p\s*w\s*m)\b", "PWM"),
        (r"\b(?:a\s*s\s*7265\s*x?)\b", "AS7265x"),
        (r"\b(?:hetero\s+structure)\b", "heterostructure"),
    ]
    for pat, rep in replacements:
        t = re.sub(pat, rep, t, flags=re.IGNORECASE)
    return t

def transcribe_with_gemini(api_key, wav_bytes, extra_vocab=None):
    """High-accuracy multilingual (English/Indian-English/Hinglish) technical ASR via gemini-3.5-transcribe."""
    if not api_key or not wav_bytes:
        return None
    vocab = list(INTERVIEW_CUSTOM_VOCAB)
    if extra_vocab:
        for term in extra_vocab:
            if term and term not in vocab and len(vocab) < 95:
                vocab.append(term)
    b64_audio = base64.b64encode(wav_bytes).decode("ascii")
    payload = {
        "model": "gemini-3.5-transcribe",
        "store": False,
        "input": [
            {
                "type": "audio",
                "data": b64_audio,
                "mime_type": "audio/wav",
            }
        ],
        "generation_config": {
            "transcription_config": {
                "custom_vocabulary": vocab,
            }
        },
    }
    conn = None
    try:
        conn, resp = _https_post(
            "generativelanguage.googleapis.com",
            "/v1beta/interactions",
            json.dumps(payload).encode("utf-8"),
            {"Content-Type": "application/json", "x-goog-api-key": api_key},
            timeout=5.5,
        )
        raw = resp.read()
        status, will_close = resp.status, resp.will_close
        if not will_close:
            _HTTP_POOL.release("generativelanguage.googleapis.com", conn)
            conn = None
        if status != 200:
            return None
        data = json.loads(raw.decode("utf-8"))
        transcript = _extract_gemini_text(data).strip()
        return re.sub(r"\s+", " ", transcript)
    except Exception:
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

ANSWER_LANGUAGES = ("English", "Hinglish", "Both")

ANSWER_LANGUAGE = (
    "Answer only in English. Understand Hindi, Romanized Hindi, Hinglish and mixed-language "
    "questions, but never mirror their language or repeat the question. Use natural spoken "
    "English even if the interviewer requests Hindi. Preserve proper names and technical terms."
)

ANSWER_LANGUAGE_HINGLISH = (
    "Answer in natural spoken Hinglish (conversational Hindi written strictly in Roman/English script, "
    "blended with exact English technical terms like I2C, SPI, UART, Embedded C, Watchdog Timer). "
    "Never use Devanagari script. Understand English, Hindi, or Hinglish questions and answer directly in "
    "crisp first-person Hinglish ('Maine...', 'Mera approach...', 'Is project me...'). Preserve proper names and technical terms."
)

ANSWER_LANGUAGE_BOTH = (
    "Provide two concise spoken versions in one reply using exact labels:\n"
    "English: <45-65 word crisp first-person spoken English answer>\n"
    "Hinglish: <45-65 word crisp first-person spoken Hinglish answer in Roman/English script with exact English technical terms; never use Devanagari script>."
)

def _get_language_instruction(lang="English"):
    if lang == "Hinglish":
        return ANSWER_LANGUAGE_HINGLISH
    if lang == "Both":
        return ANSWER_LANGUAGE_BOTH
    return ANSWER_LANGUAGE

def _format_topic_answer(item, lang="English"):
    if not isinstance(item, dict):
        return ""
    eng = (item.get("answer") or "").strip()
    hing = (item.get("answer_hinglish") or "").strip()
    if lang == "Hinglish":
        return hing or eng
    if lang == "Both":
        if eng and hing:
            return f"English: {eng}\n\nHinglish: {hing}"
        return eng or hing
    return eng

_HINGLISH_MARKERS_RE = re.compile(
    r"\b(?:maine|mera|meri|mere|mujhe|humne|hamne|humara|hamara|kiya|kiye|karta|karti|karte|"
    r"tha|thi|hai|hain|hoon|hun|kyunki|isliye|apne|aur|mein|liye|kaise|iske|isko|karna|"
    r"hota|hoti|hote|karke|wala|wali|se|ko|ka|ki|ke|bhi|sirf|ya|jab|toh|taaki|banaya|"
    r"banayi|humein|isme|jaise|wahan|yahan|pehle|phir|bina|jabki|chahiye|sakta|sakti|sakte|"
    r"gaya|gayi|gaye|raha|rahi|rahe|deta|deti|dete|leta|leti)\b"
)

def _needs_english_retry(answer):
    if not answer:
        return False
    if re.search(r"[\u0900-\u097f]", answer):
        return True
    # Require multiple markers to avoid mistaking technical names for Hindi.
    markers = re.findall(r"\b(?:maine|mera|meri|mere|mujhe|humne|hamne|humara|hamara|kiya|kiye|karta|karti|tha|thi|hai|hain|hoon|hun|kyunki|isliye|apne|aur|mein|liye|kaise|iske|isko|karna|hota|hoti)\b", answer.lower())
    return len(set(markers)) >= 2

def _needs_hinglish_retry(answer):
    if not answer:
        return False
    if re.search(r"[\u0900-\u097f]", answer):
        return True
    if len(answer.split()) >= 12:
        markers = _HINGLISH_MARKERS_RE.findall(answer.lower())
        if len(set(markers)) < 2:
            return True
    return False

def _needs_language_retry(answer, lang="English"):
    if not answer:
        return False
    if lang == "Hinglish":
        return _needs_hinglish_retry(answer)
    if lang == "Both":
        if re.search(r"[\u0900-\u097f]", answer):
            return True
        low = answer.lower()
        return ("english:" not in low) or ("hinglish:" not in low)
    return _needs_english_retry(answer)

def _build_question_prompt(question, history_context=None, lang="English"):
    ctx_block = ""
    if history_context:
        lines = []
        for prev_q, prev_a in history_context[-2:]:
            if prev_q and prev_a:
                lines.append(f"Previous Question: {prev_q}\nMy Previous Answer: {prev_a}")
        if lines:
            ctx_block = (
                "Recent interview context (use ONLY if the new question refers to 'it', 'that', or follows up):\n"
                + "\n".join(lines)
                + "\n\n"
            )
    lang_instr = _get_language_instruction(lang)
    if lang == "Hinglish":
        style_line = (
            "Instruction: Answer ONLY the exact New Interviewer Question below directly in first-person Hinglish "
            "('Maine...', 'Mere project me...', 'Mera approach...'). Keep it 50 to 75 words, crisp spoken style, "
            "no bullet points or markdown lists, and directly address what was asked without switching topics.\n"
        )
        tail = "Spoken Hinglish Answer:"
    elif lang == "Both":
        style_line = (
            "Instruction: Answer ONLY the exact New Interviewer Question below directly in first-person, "
            "crisp spoken style, no bullet points or markdown lists, without switching topics.\n"
        )
        tail = "Spoken Answers:"
    else:
        style_line = (
            "Instruction: Answer ONLY the exact New Interviewer Question below directly in first-person "
            "('I...', 'In my project...', 'My approach...'). Keep it 50 to 75 words, crisp spoken style, "
            "no bullet points or markdown lists, and directly address what was asked without switching to a different topic.\n"
        )
        tail = "Spoken Answer:"
    return (
        f"{ctx_block}"
        f"{style_line}"
        f"New Interviewer Question: {question}\n"
        f"{lang_instr}\n{tail}"
    )

def call_gemini(api_key, question, system_prompt, history_context=None, lang="English", on_chunk=None, cancel_event=None):
    if not api_key:
        return None
    user_prompt = _build_question_prompt(question, history_context, lang=lang)
    preserve_nl = (lang == "Both")
    use_stream = on_chunk is not None
    max_tokens = 650 if lang == "Both" else 420
    for model, thinking_level in CANDIDATE_MODELS:
        if cancel_event and cancel_event.is_set():
            return None
        gen_cfg = {"max_output_tokens": max_tokens}
        if thinking_level:
            gen_cfg["thinking_level"] = thinking_level

        payload = {
            "model": model,
            "store": False,
            "system_instruction": system_prompt,
            "input": user_prompt,
            "generation_config": gen_cfg,
        }
        if use_stream:
            payload["stream"] = True

        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        }
        if use_stream:
            headers["Accept"] = "text/event-stream"

        conn = None
        try:
            conn, resp = _https_post(
                "generativelanguage.googleapis.com",
                "/v1beta/interactions",
                json.dumps(payload).encode("utf-8"),
                headers,
                timeout=7.0,
            )
            status = resp.status
            ctype = (resp.getheader("Content-Type") or "").lower()
            if status != 200:
                body = resp.read().decode("utf-8", errors="ignore")
                if not resp.will_close:
                    _HTTP_POOL.release("generativelanguage.googleapis.com", conn)
                    conn = None
                if "API_KEY_INVALID" in body or (status in (401, 403) and "key" in body.lower()):
                    return "❌ Invalid Gemini API key. Click ⚙️ to update."
                continue

            if use_stream and "text/event-stream" in ctype:
                chunks = []
                cancelled = False
                while True:
                    if cancel_event and cancel_event.is_set():
                        cancelled = True
                        break
                    raw_line = resp.readline()
                    if not raw_line:
                        break
                    if not raw_line.startswith(b"data:"):
                        continue
                    data_str = raw_line[5:].strip().decode("utf-8", errors="ignore")
                    if not data_str or data_str == "[DONE]":
                        if data_str == "[DONE]":
                            break
                        continue
                    try:
                        ev = json.loads(data_str)
                    except Exception:
                        continue
                    ev_type = ev.get("event_type") or ""
                    piece = ""
                    if ev_type in ("step.delta", "content.delta") or ("delta" in ev and not ev_type):
                        delta = ev.get("delta") or {}
                        if delta.get("type") == "text" and delta.get("text"):
                            piece = delta["text"]
                    elif ev_type == "step.start":
                        step = ev.get("step") or {}
                        if step.get("type") == "model_output":
                            parts = [it["text"] for it in step.get("content", []) if it.get("type") == "text" and it.get("text")]
                            if parts:
                                piece = "".join(parts)
                    if piece:
                        chunks.append(piece)
                        try:
                            on_chunk(_clean_spoken_text("".join(chunks), preserve_newlines=preserve_nl))
                        except Exception:
                            pass
                if not cancelled and not resp.will_close:
                    _HTTP_POOL.release("generativelanguage.googleapis.com", conn)
                    conn = None
                if cancelled:
                    return None
                text = _clean_spoken_text("".join(chunks), preserve_newlines=preserve_nl)
                if text:
                    return text
            else:
                raw = resp.read()
                if not resp.will_close:
                    _HTTP_POOL.release("generativelanguage.googleapis.com", conn)
                    conn = None
                data = json.loads(raw.decode("utf-8"))
                text = _clean_spoken_text(_extract_gemini_text(data), preserve_newlines=preserve_nl)
                if text:
                    return text
        except Exception:
            continue
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
    return None

OPENROUTER_MODELS = [
    "openrouter/auto"
]

def call_openrouter(api_key, question, system_prompt, history_context=None, lang="English", on_chunk=None, cancel_event=None):
    if not api_key:
        return None
    user_prompt = _build_question_prompt(question, history_context, lang=lang)
    preserve_nl = (lang == "Both")
    use_stream = on_chunk is not None
    max_tokens = 450 if lang == "Both" else 240
    for model in OPENROUTER_MODELS:
        if cancel_event and cancel_event.is_set():
            return None
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt}
            ],
            "max_tokens": max_tokens,
            "temperature": 0.3,
        }
        if use_stream:
            payload["stream"] = True

        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "HTTP-Referer": "https://localhost",
            "X-Title": "Live Interview Copilot",
        }
        if use_stream:
            headers["Accept"] = "text/event-stream"

        conn = None
        try:
            conn, resp = _https_post(
                "openrouter.ai",
                "/api/v1/chat/completions",
                json.dumps(payload).encode("utf-8"),
                headers,
                timeout=8.0,
            )
            status = resp.status
            ctype = (resp.getheader("Content-Type") or "").lower()
            if status != 200:
                resp.read()
                if not resp.will_close:
                    _HTTP_POOL.release("openrouter.ai", conn)
                    conn = None
                if status in (401, 403):
                    return "❌ Invalid OpenRouter API key. Click ⚙️ to update it."
                continue

            if use_stream and "text/event-stream" in ctype:
                chunks = []
                cancelled = False
                while True:
                    if cancel_event and cancel_event.is_set():
                        cancelled = True
                        break
                    raw_line = resp.readline()
                    if not raw_line:
                        break
                    if not raw_line.startswith(b"data:"):
                        continue
                    data_str = raw_line[5:].strip().decode("utf-8", errors="ignore")
                    if not data_str or data_str == "[DONE]":
                        if data_str == "[DONE]":
                            break
                        continue
                    try:
                        ev = json.loads(data_str)
                    except Exception:
                        continue
                    choices = ev.get("choices") or []
                    if choices:
                        delta = choices[0].get("delta") or {}
                        piece = delta.get("content") or ""
                        if piece:
                            chunks.append(piece)
                            try:
                                on_chunk(_clean_spoken_text("".join(chunks), preserve_newlines=preserve_nl))
                            except Exception:
                                pass
                if not cancelled and not resp.will_close:
                    _HTTP_POOL.release("openrouter.ai", conn)
                    conn = None
                if cancelled:
                    return None
                text = _clean_spoken_text("".join(chunks), preserve_newlines=preserve_nl)
                if text:
                    return text
            else:
                raw = resp.read()
                if not resp.will_close:
                    _HTTP_POOL.release("openrouter.ai", conn)
                    conn = None
                data = json.loads(raw.decode("utf-8"))
                return _clean_spoken_text(data["choices"][0]["message"]["content"], preserve_newlines=preserve_nl)
        except Exception:
            continue
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
    return None

# ─────────────────────────────────────────────
# SCREEN VISION CAPTURE & MULTIMODAL SOLVER (Alt+S)
# ─────────────────────────────────────────────
class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]

def capture_screen_png_bytes():
    """
    Captures the physical screen via Win32 GDI BitBlt into compact PNG bytes.
    Because our overlay has WDA_EXCLUDEFROMCAPTURE (0x11), Windows DWM automatically
    omits our overlay from the screenshot, capturing ONLY the interviewer's screen/code underneath!
    """
    u32 = ctypes.WinDLL("user32", use_last_error=True)
    g32 = ctypes.WinDLL("gdi32", use_last_error=True)
    u32.GetDC.argtypes = [wintypes.HWND]
    u32.GetDC.restype = wintypes.HDC
    u32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    u32.ReleaseDC.restype = ctypes.c_int
    g32.GetDeviceCaps.argtypes = [wintypes.HDC, ctypes.c_int]
    g32.GetDeviceCaps.restype = ctypes.c_int
    g32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    g32.CreateCompatibleDC.restype = wintypes.HDC
    g32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    g32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    g32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    g32.SelectObject.restype = wintypes.HGDIOBJ
    g32.BitBlt.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                           wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
    g32.BitBlt.restype = wintypes.BOOL
    g32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
                              wintypes.LPVOID, ctypes.c_void_p, wintypes.UINT]
    g32.GetDIBits.restype = ctypes.c_int
    g32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    g32.DeleteObject.restype = wintypes.BOOL
    g32.DeleteDC.argtypes = [wintypes.HDC]
    g32.DeleteDC.restype = wintypes.BOOL

    hdc_screen = u32.GetDC(None)
    if not hdc_screen:
        return None
    hdc_mem = None
    hbmp = None
    try:
        w = g32.GetDeviceCaps(hdc_screen, 118) or u32.GetSystemMetrics(0)
        h = g32.GetDeviceCaps(hdc_screen, 117) or u32.GetSystemMetrics(1)
        if w <= 0 or h <= 0:
            return None
        hdc_mem = g32.CreateCompatibleDC(hdc_screen)
        hbmp = g32.CreateCompatibleBitmap(hdc_screen, w, h)
        old_obj = g32.SelectObject(hdc_mem, hbmp)
        # SRCCOPY = 0x00CC0020
        g32.BitBlt(hdc_mem, 0, 0, w, h, hdc_screen, 0, 0, 0x00CC0020)
        g32.SelectObject(hdc_mem, old_obj)

        bmi = _BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.biWidth = w
        bmi.biHeight = -h  # top-down DIB
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = 0

        buf_len = w * h * 4
        raw_buf = ctypes.create_string_buffer(buf_len)
        lines = g32.GetDIBits(hdc_mem, hbmp, 0, h, raw_buf, ctypes.byref(bmi), 0)
        if not lines:
            return None

        arr = np.frombuffer(raw_buf, dtype=np.uint8).reshape((h, w, 4))
        # Downscale 2x if high-DPI (>1600px wide) for ultra-fast <200ms API upload
        if w > 1600:
            arr = arr[::2, ::2, :]
        rgb = np.ascontiguousarray(arr[:, :, [2, 1, 0]])
        oh, ow, _ = rgb.shape

        raw_rows = b"".join(b"\x00" + rgb[y].tobytes() for y in range(oh))
        comp = zlib.compress(raw_rows, 6)

        def _chunk(tag, data):
            crc = zlib.crc32(tag + data) & 0xFFFFFFFF
            return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

        ihdr = struct.pack(">IIBBBBB", ow, oh, 8, 2, 0, 0, 0)
        return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", comp) + _chunk(b"IEND", b"")
    except Exception:
        return None
    finally:
        if hbmp:
            g32.DeleteObject(hbmp)
        if hdc_mem:
            g32.DeleteDC(hdc_mem)
        u32.ReleaseDC(None, hdc_screen)

def call_gemini_vision(api_key, png_bytes, system_prompt, lang="English"):
    """Solves coding problems, Embedded C snippets, circuit diagrams, or MCQs visible on screen."""
    if not api_key or not png_bytes:
        return None
    b64_img = base64.b64encode(png_bytes).decode("ascii")
    lang_note = _get_language_instruction(lang)
    preserve_nl = (lang == "Both")
    vision_prompt = (
        "Examine the technical question, coding problem, C/Python snippet, circuit schematic, datasheet, or MCQ visible on this screen. "
        f"{lang_note} "
        "Give the exact correct answer/approach directly in 60 to 95 words (if code or an equation/option is needed, state the exact option/key lines concisely followed by why it works). No markdown bullet lists."
    )
    for model, thinking_level in [("gemini-3.5-flash-lite", "minimal"), ("gemini-4-hydrogen", "low")]:
        gen_cfg = {"max_output_tokens": 900}
        if thinking_level:
            gen_cfg["thinking_level"] = thinking_level
        payload = {
            "model": model,
            "store": False,
            "system_instruction": system_prompt,
            "input": [
                {"type": "image", "data": b64_img, "mime_type": "image/png"},
                {"type": "text", "text": vision_prompt},
            ],
            "generation_config": gen_cfg,
        }
        conn = None
        try:
            conn, resp = _https_post(
                "generativelanguage.googleapis.com",
                "/v1beta/interactions",
                json.dumps(payload).encode("utf-8"),
                {"Content-Type": "application/json", "x-goog-api-key": api_key},
                timeout=10.0,
            )
            raw = resp.read()
            status, will_close = resp.status, resp.will_close
            if not will_close:
                _HTTP_POOL.release("generativelanguage.googleapis.com", conn)
                conn = None
            if status != 200:
                continue
            data = json.loads(raw.decode("utf-8"))
            text = _clean_spoken_text(_extract_gemini_text(data), preserve_newlines=preserve_nl)
            if text:
                return text
        except Exception:
            continue
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
    return None

# ─────────────────────────────────────────────
# SCREEN CAPTURE EXCLUSION & CLICK-THROUGH STEALTH (Zoom, Meet, Teams, OBS)
# ─────────────────────────────────────────────
_u32 = ctypes.WinDLL("user32", use_last_error=True)
_u32.GetParent.argtypes = [wintypes.HWND]
_u32.GetParent.restype = wintypes.HWND
_u32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
_u32.GetAncestor.restype = wintypes.HWND
_u32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
_u32.SetWindowDisplayAffinity.restype = wintypes.BOOL
_u32.GetWindowDisplayAffinity.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_u32.GetWindowDisplayAffinity.restype = wintypes.BOOL

_GWL_EXSTYLE = -20
_WS_EX_LAYERED = 0x00080000
_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_APPWINDOW = 0x00040000

try:
    _get_exstyle = _u32.GetWindowLongPtrW
    _set_exstyle = _u32.SetWindowLongPtrW
except AttributeError:
    _get_exstyle = _u32.GetWindowLongW
    _set_exstyle = _u32.SetWindowLongW
_get_exstyle.argtypes = [wintypes.HWND, ctypes.c_int]
_get_exstyle.restype = ctypes.c_ssize_t
_set_exstyle.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
_set_exstyle.restype = ctypes.c_ssize_t

def _get_window_hwnds(window):
    wid = window.winfo_id()
    parent = _u32.GetParent(wid)
    ancestor = _u32.GetAncestor(wid, 3)       # GA_ROOTOWNER
    root_ancestor = _u32.GetAncestor(wid, 2)  # GA_ROOT
    return [h for h in dict.fromkeys([root_ancestor, parent, ancestor, wid]) if h]

def make_window_capture_invisible(window):
    """Request capture protection. Capture software may ignore this setting."""
    try:
        window.update_idletasks()
        hwnds = _get_window_hwnds(window)
        success = False
        for h in hwnds:
            res = _u32.SetWindowDisplayAffinity(h, 0x00000011)
            if res:
                success = True
            else:
                _u32.SetWindowDisplayAffinity(h, 0x00000001)

        if hwnds:
            aff = wintypes.DWORD()
            _u32.GetWindowDisplayAffinity(hwnds[0], ctypes.byref(aff))
            if aff.value in (0x11, 0x01):
                success = True
        return success
    except Exception:
        return False

def set_window_click_through(window, enabled):
    """Toggles Win32 WS_EX_TRANSPARENT mouse pass-through so clicks fall straight through to apps underneath."""
    try:
        window.update_idletasks()
        for h in _get_window_hwnds(window):
            style = _get_exstyle(h, _GWL_EXSTYLE)
            if enabled:
                new_style = style | _WS_EX_LAYERED | _WS_EX_TRANSPARENT
            else:
                new_style = style & ~_WS_EX_TRANSPARENT
            if new_style != style:
                _set_exstyle(h, _GWL_EXSTYLE, new_style)
        return True
    except Exception:
        return False

# ─────────────────────────────────────────────
# MAIN APPLICATION
# ─────────────────────────────────────────────
class FriendCopilotOverlay:
    def __init__(self, root):
        self.root = root
        self.config = load_config()
        self.profile = load_profile()
        self.is_listening = False
        self.recognizer = sr.Recognizer()
        self.recognizer.energy_threshold = 300
        self.recognizer.dynamic_energy_threshold = True
        self.recognizer.operation_timeout = 3.5

        self.conversation_phases = []
        self._next_phase_id = 1
        self._last_selected_item = None
        self._ui_queue = queue.Queue()
        self._answer_cache = {}
        self.last_question = ""
        self.last_answer = ""
        self.last_speech_time = 0.0
        self.last_matched_topic = None
        self.session = 0
        self.active_turn = None
        self._pending_turns = set()
        self._preview_slot = threading.BoundedSemaphore(1)
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        self._setup_window()
        self._setup_ui()
        self._bind_hotkeys()
        self.speech = LiveSpeech()
        self.local = LocalAnswers()
        if self.config.get("local_speech", True):
            threading.Thread(target=self.speech.load, daemon=True).start()
        self._configure_local_answers()
        self.root.after(15, self._drain_ui_queue)

        # Enforce screen share stealth immediately and after window realization
        self.root.after(30, self._apply_screen_capture_exclusion)
        self.root.after(250, self._apply_screen_capture_exclusion)
        self.root.after(1000, self._apply_screen_capture_exclusion)

        # Automatically re-enforce stealth whenever the window is unhidden or mapped
        self.root.bind("<Map>", self._on_map)

        # Pre-warm TLS connections to configured AI providers to remove first-call handshake latency
        if self.config.get("gemini_api_key", "").strip():
            _HTTP_POOL.prewarm("generativelanguage.googleapis.com")
        if self.config.get("openrouter_api_key", "").strip():
            _HTTP_POOL.prewarm("openrouter.ai")

        if not any(self.config.get(k) for k in ("gemini_api_key", "openrouter_api_key", "deepgram_api_key")):
            self.root.after(600, self._ask_for_api_key)

    def _setup_window(self):
        self.root.attributes("-toolwindow", True)
        self.root.title(APP_TITLE)
        self.root.bind("<Unmap>", self._on_unmap)
        self.root.geometry("820x660+40+20")
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", 0.92)
        self.root.overrideredirect(False)
        self.root.configure(bg="#0A0F1E")
        self.root.resizable(True, True)

        ico_path = os.path.join(SCRIPT_DIR, "copilot.ico")
        if os.path.exists(ico_path):
            try:
                self.root.iconbitmap(ico_path)
            except Exception:
                pass

    def _on_map(self, event):
        if event.widget == self.root:
            self.root.after(50, self._apply_screen_capture_exclusion)

    def _apply_screen_capture_exclusion(self):
        """Report the Windows setting only."""
        try:
            if not self.root.winfo_exists():
                return False
            success = make_window_capture_invisible(self.root)
            if hasattr(self, "stealth_lbl") and self.stealth_lbl.winfo_exists():
                if success:
                    self.stealth_lbl.configure(text="🛡️ Capture filter requested", fg="#34D399")
                else:
                    self.stealth_lbl.configure(text="⚠️ Capture filter unavailable", fg="#EF4444")
            return success
        except Exception:
            return False

    def _bind_hotkeys(self):
        self.root.bind_all("<Control-h>", lambda e: self._toggle_hide())
        self.root.bind_all("<Control-q>", lambda e: self._close())
        self.root.bind_all("<Control-n>", lambda e: self._clear_phases())
        self.root.bind_all("<Control-l>", lambda e: self._cycle_answer_language())
        self.root.bind_all("<Control-Return>", lambda e: self._on_manual_submit())

    def _configure_local_answers(self):
        enabled = self.config.get("local_answers", True) and self.config.get("active_provider", "auto") == "auto"
        if not enabled:
            self.local.close()
            self.engine_label.configure(text="Cloud", fg="#94A3B8")
            return
        if self.local.closed.is_set():
            self.local = LocalAnswers()
        if self.local.ready or getattr(self, "_loading_local", None) is self.local:
            return
        engine = self._loading_local = self.local
        self.engine_label.configure(text="Loading Qwen…", fg="#FBBF24")

        def loaded():
            if self.local is engine and not engine.closed.is_set():
                self._loading_local = None
                self.engine_label.configure(text="Qwen + cloud" if engine.ready else "Cloud",
                                            fg="#34D399" if engine.ready else "#94A3B8")

        def load():
            try:
                engine.start()
            finally:
                self._post_ui(loaded)
        threading.Thread(target=load, daemon=True).start()

    def _get_answer_language(self):
        lang_var = getattr(self, "lang_var", None)
        if lang_var is not None:
            try:
                val = lang_var.get()
                if val in ANSWER_LANGUAGES:
                    return val
            except Exception:
                pass
        cfg = getattr(self, "config", None) or {}
        val = cfg.get("answer_language", "English")
        return val if val in ANSWER_LANGUAGES else "English"

    def _set_answer_language(self, lang, persist=True):
        if lang not in ANSWER_LANGUAGES:
            lang = "English"
        if hasattr(self, "lang_var"):
            self.lang_var.set(lang)
        if isinstance(getattr(self, "config", None), dict):
            self.config["answer_language"] = lang
            if persist:
                save_config(self.config)
        lang_btns = getattr(self, "_lang_buttons", None)
        if lang_btns:
            for name, btn in lang_btns.items():
                try:
                    if name == lang:
                        btn.configure(bg="#2563EB", fg="#FFFFFF")
                    else:
                        btn.configure(bg="#1E293B", fg="#94A3B8")
                except Exception:
                    pass
        if getattr(self, "_last_selected_item", None) is not None:
            self._load_direct_topic(self._last_selected_item)
            return
        if getattr(self, "conversation_phases", None):
            latest = self.conversation_phases[-1]
            q = (latest.get("question") or "").strip()
            if bank_lookup(q) or card_key(q):
                _, answer = self._match_intent(q)
                latest["answer"] = self.last_answer = answer
                self._update_quick_points(answer)
                self._render_phases()
                self._set_status(f"⚡ Instant ({lang})", "#34D399")
                return
            cache = getattr(self, "_answer_cache", None)
            if cache and q and not q.startswith("Topic:"):
                cached = cache.get((q.lower(), lang))
                if cached:
                    latest["answer"] = cached
                    self.last_answer = cached
                    self._update_quick_points(cached)
                    self._render_phases()
                    self._set_status(f"⚡ Instant ({lang}) — Read aloud!", "#34D399")
                    return
        if hasattr(self, "status_lbl"):
            self._set_status(f"🌐 Answer language: {lang}", "#38BDF8")

    def _cycle_answer_language(self):
        cur = self._get_answer_language()
        nxt = ANSWER_LANGUAGES[(ANSWER_LANGUAGES.index(cur) + 1) % len(ANSWER_LANGUAGES)]
        self._set_answer_language(nxt)

    @staticmethod
    def _kw_in_text(keyword, text):
        """Word-boundary match so short acronyms ('eps', 'spi', 'seu', 'isr') never match inside unrelated words."""
        kw = keyword.strip().lower()
        if not kw:
            return False
        pattern = r"(?<![a-z0-9])" + re.escape(kw) + r"(?![a-z0-9])"
        return bool(re.search(pattern, text))

    def _is_specific_or_followup_question(self, q):
        """Returns True when the interviewer asks a specific technical/behavioral detail rather than a broad topic overview."""
        t = q.lower().strip()
        allowed_why_overviews = [
            "why this company", "why work here", "why space",
            "why hire", "why should we hire", "why select you",
        ]
        if any(p in t for p in allowed_why_overviews) and " and " not in t:
            return False

        specific_guards = [
            "does that", "why does", "why did", "why do ", "why is ", "why are ", "why use ", "why would",
            "what happens", "what if", "suppose", "hypothetically", "mean zero", "is it possible",
            "difference between", "what is the difference", "how do you", "how would you", "how did you",
            "how does", "how can", "how to ", "how is ", "how are ", "explain how", "when would you",
            "kyun use", "kaise kaam", "kaise hota", "kya fark", "kya antar", "code likho",
            "write a ", "write code", "write an ", "implement ", "calculate", "derive", "formula",
            "debug", "troubleshoot", "prevent", "mitigate", "avoid ",
            "clock stretching", "framing error", "baud rate", "cpol", "cpha", "arbitration",
            "nack", "pull-up", "pullup", "9-clock", "bus lock", "sda low", "scl low",
            "dma", "adc", "dac", "malloc", "calloc", "stack overflow", "heap", "memory leak", "volatile memory",
            "dangling pointer", "null pointer", "function pointer", "endian", "struct ", "union ",
            "static keyword", "const keyword", "inline ", "reentrant", "atomic",
            "freertos", "rtos", "mutex", "semaphore", "deadlock", "priority inversion", "context switch",
            "watchdog", "wdt", "boot loop", "used for", "purpose of",
            "weakness", "biggest challenge", "mistake", "failure", "conflict", "disagree",
            "tell me about a time", "difficult bug", "hardest bug",
        ]
        return any(g in t for g in specific_guards) or bool(re.search(r"\back\b", t))

    def _match_intent(self, q):
        t = q.lower().strip()
        entry = bank_lookup(q)
        if entry:
            return entry["title"], _format_topic_answer(entry, self._get_answer_language())
        key = card_key(t)
        if key:
            _, english, hinglish = CARDS[key]
            return (key.upper(), _format_topic_answer(
                {"answer": english, "answer_hinglish": hinglish}, self._get_answer_language()))
        if not t or self._is_specific_or_followup_question(t) or technical_detail(t):
            return (None, None)

        lang = self._get_answer_language()
        topics = self.profile.get("master_topics", [])
        best_match = None
        best_item_id = None
        best_len = 0
        for item in topics:
            kws = item.get("keywords", [])
            for k in kws:
                if self._kw_in_text(k, t) and len(k) > best_len:
                    ans = _format_topic_answer(item, lang)
                    best_match = (item.get("title", item.get("id")), ans)
                    best_item_id = item.get("id")
                    best_len = len(k)

        # For the multi-protocol comparison topic ('protocols'), only use the 4-protocol overview
        # if the user asked about bus/communication protocols in general OR mentioned >=2 protocols.
        if best_item_id == "protocols":
            proto_hits = sum(1 for p in ("spi", "i2c", "uart", "can", "rs485", "rs-485") if self._kw_in_text(p, t))
            general_proto = any(g in t for g in ("bus protocol", "communication protocol", "serial communication", "satellite bus", "protocols"))
            if proto_hits < 2 and not general_proto:
                return (None, None)

        if best_match:
            return best_match
        return (None, None)

    def _post_ui(self, fn):
        """Thread-safe dispatch from background audio/network threads to the Tkinter main thread."""
        self._ui_queue.put(fn)

    def _drain_ui_queue(self):
        try:
            while True:
                fn = self._ui_queue.get_nowait()
                try:
                    fn()
                except Exception:
                    pass
        except queue.Empty:
            pass
        try:
            if self.root.winfo_exists():
                self.root.after(15, self._drain_ui_queue)
        except Exception:
            pass

    def _is_out_of_box_question(self, q):
        """Detects scenario-based, unexpected, brainteaser, or unfamiliar technical questions."""
        t = q.lower()
        triggers = [
            "what if", "suppose", "how would you handle", "how would you design", "hypothetically",
            "if a component fails", "failure in orbit", "anomaly", "never worked with", "have you worked with",
            "out of the box", "trade-off", "scenario", "brownout", "radiation", "unexpected", "freertos",
            "rtos", "deadlock", "concurrency", "troubleshoot", "unknown", "spinning", "fail-safe", "corrupt",
            "what happens when", "disagree", "brainteaser", "edge case", "unfamiliar", "how does a satellite",
            "tell me about a time", "conflict", "what would you do", "zero gravity", "vacuum", "thermal drift",
            "out-of-the-box", "out of box"
        ]
        return any(trig in t for trig in triggers)

    def _setup_ui(self):
        try:
            style = ttk.Style()
            style.theme_use('clam')
            style.configure("Horizontal.TScale", background="#0A0F1E", troughcolor="#1E293B", bordercolor="#0A0F1E", lightcolor="#38BDF8", darkcolor="#38BDF8")
        except Exception:
            pass

        # Top bar
        topbar = tk.Frame(self.root, bg="#060C1A", padx=8, pady=6)
        topbar.pack(fill=tk.X)

        c_name = self.profile.get("candidate_name", "Interview")
        d_title = self.profile.get("domain_title", "Copilot")
        tk.Label(topbar, text=f"🎯 {c_name} • {d_title}", font=("Segoe UI", 10, "bold"),
                 fg="#38BDF8", bg="#060C1A").pack(side=tk.LEFT)

        # Active Stealth Indicator badge
        self.stealth_lbl = tk.Label(topbar, text="Checking capture filter…", font=("Segoe UI", 8, "bold"),
                                    fg="#34D399", bg="#060C1A")
        self.stealth_lbl.pack(side=tk.LEFT, padx=(8, 0))

        tk.Button(topbar, text="✕", command=self._close, font=("Segoe UI", 9, "bold"),
                  fg="#94A3B8", bg="#060C1A", relief=tk.FLAT, activebackground="#EF4444",
                  activeforeground="#FFFFFF", cursor="hand2").pack(side=tk.RIGHT, padx=2)

        tk.Button(topbar, text="⚙", command=self._ask_for_api_key, font=("Segoe UI", 9),
                  fg="#94A3B8", bg="#060C1A", relief=tk.FLAT, cursor="hand2").pack(side=tk.RIGHT, padx=2)

        tk.Button(topbar, text="Minimize (Ctrl+H)", command=self._toggle_hide, font=("Segoe UI", 8),
                  fg="#64748B", bg="#060C1A", relief=tk.FLAT, cursor="hand2").pack(side=tk.RIGHT, padx=6)

        # Opacity slider, Language Mode & Stealth Mask
        alpha_frame = tk.Frame(self.root, bg="#0A0F1E", padx=10, pady=2)
        alpha_frame.pack(fill=tk.X)
        tk.Label(alpha_frame, text="Opacity:", font=("Segoe UI", 8), fg="#64748B", bg="#0A0F1E").pack(side=tk.LEFT)
        self.alpha_var = tk.DoubleVar(value=0.92)
        alpha_slider = ttk.Scale(alpha_frame, from_=0.3, to=1.0, orient=tk.HORIZONTAL,
                                 variable=self.alpha_var, command=self._update_alpha, length=85)
        alpha_slider.pack(side=tk.LEFT, padx=4)

        tk.Label(alpha_frame, text="Answer (Ctrl+L):", font=("Segoe UI", 8, "bold"),
                 fg="#94A3B8", bg="#0A0F1E").pack(side=tk.LEFT, padx=(10, 4))
        saved_lang = self.config.get("answer_language", "English")
        if saved_lang not in ANSWER_LANGUAGES:
            saved_lang = "English"
        self.lang_var = tk.StringVar(value=saved_lang)
        self._lang_buttons = {}
        for lang_opt in ANSWER_LANGUAGES:
            active = (lang_opt == saved_lang)
            btn = tk.Button(
                alpha_frame,
                text=lang_opt,
                command=lambda l=lang_opt: self._set_answer_language(l),
                font=("Segoe UI", 8, "bold"),
                bg="#2563EB" if active else "#1E293B",
                fg="#FFFFFF" if active else "#94A3B8",
                activebackground="#38BDF8",
                activeforeground="#000000",
                relief=tk.FLAT,
                padx=8,
                pady=1,
                cursor="hand2",
            )
            btn.pack(side=tk.LEFT, padx=2)
            self._lang_buttons[lang_opt] = btn

        # Controls & Mic
        ctrl = tk.Frame(self.root, bg="#0A0F1E", padx=10, pady=4)
        ctrl.pack(fill=tk.X)

        self.mic_btn = tk.Button(ctrl, text="🎤 Start Listening", command=self._toggle_mic,
                                 font=("Segoe UI", 9, "bold"), bg="#10B981", fg="#000000",
                                 relief=tk.FLAT, padx=10, pady=4, cursor="hand2")
        self.mic_btn.pack(side=tk.LEFT)

        self.audio_source_var = tk.StringVar(value="Interviewer (Device Audio)")
        self.src_menu = ttk.Combobox(ctrl, textvariable=self.audio_source_var,
                                     values=["Interviewer (Device Audio)", "My Microphone"],
                                     state="readonly", width=24, font=("Segoe UI", 8))
        self.src_menu.current(0)
        self.src_menu.pack(side=tk.LEFT, padx=6)

        self.status_lbl = tk.Label(ctrl, text="● Ready", font=("Segoe UI", 8),
                                   fg="#10B981", bg="#0A0F1E")
        self.status_lbl.pack(side=tk.LEFT, padx=4)

        # Dynamic Master Topic Buttons
        topics = self.profile.get("master_topics", [])
        if topics:
            topic_hdr = tk.Frame(self.root, bg="#0A0F1E", padx=10, pady=1)
            topic_hdr.pack(fill=tk.X, pady=(2, 0))
            tk.Label(topic_hdr, text="⚡ 1-CLICK MASTER TOPIC ANSWERS:", font=("Segoe UI", 8, "bold"),
                     fg="#38BDF8", bg="#0A0F1E").pack(side=tk.LEFT)

            # Split topics into rows of max 4 buttons
            row_frame = None
            for idx, item in enumerate(topics):
                if idx % 4 == 0:
                    row_frame = tk.Frame(self.root, bg="#0A0F1E", padx=10, pady=1)
                    row_frame.pack(fill=tk.X)

                b_label = item.get("button_label", item.get("id"))
                tk.Button(row_frame, text=b_label,
                          command=lambda it=item: self._load_direct_topic(it),
                          font=("Segoe UI", 8), bg="#1E293B", fg="#CBD5E1",
                          activebackground="#10B981", activeforeground="#FFFFFF",
                          relief=tk.FLAT, padx=6, pady=2, cursor="hand2").pack(side=tk.LEFT, padx=2)

        # Heard question display
        tk.Label(self.root, text="QUESTION HEARD:", font=("Segoe UI", 8, "bold"),
                 fg="#64748B", bg="#0A0F1E", anchor="w").pack(fill=tk.X, padx=10, pady=(6, 0))
        self.q_label = tk.Label(self.root, text="Waiting for question...",
                                font=("Segoe UI", 9), fg="#94A3B8", bg="#111827",
                                anchor="w", justify=tk.LEFT, wraplength=480, padx=8, pady=6)
        self.q_label.pack(fill=tk.X, padx=10)

        # Manual input
        manual = tk.Frame(self.root, bg="#0A0F1E", padx=10, pady=3)
        manual.pack(fill=tk.X)
        self.manual_entry = tk.Entry(manual, font=("Segoe UI", 9), bg="#1E293B", fg="#FFFFFF",
                                     insertbackground="#38BDF8", relief=tk.FLAT, width=44)
        self.manual_entry.pack(side=tk.LEFT, ipady=5, padx=(0, 6))
        self.manual_entry.bind("<Return>", lambda e: self._on_manual_submit())
        tk.Button(manual, text="Ask", command=self._on_manual_submit, font=("Segoe UI", 9, "bold"),
                  bg="#2563EB", fg="#FFFFFF", relief=tk.FLAT, padx=10, pady=4, cursor="hand2").pack(side=tk.LEFT)
        self.engine_label = tk.Label(manual, text="", font=("Segoe UI", 8), bg="#0A0F1E")
        self.engine_label.pack(side=tk.RIGHT)

        # Answer box (multi-phase scrollable)
        ans_hdr = tk.Frame(self.root, bg="#0A0F1E", padx=10, pady=2)
        ans_hdr.pack(fill=tk.X, pady=(4, 0))
        tk.Label(ans_hdr, text="💬 SPEAK THIS ALOUD (MULTI-PHASE):", font=("Segoe UI", 8, "bold"),
                 fg="#34D399", bg="#0A0F1E").pack(side=tk.LEFT)

        tk.Button(ans_hdr, text="📋 Copy", command=self._copy_answer,
                  font=("Segoe UI", 8), bg="#1E293B", fg="#94A3B8",
                  relief=tk.FLAT, padx=6, pady=1, cursor="hand2").pack(side=tk.RIGHT, padx=2)

        tk.Button(ans_hdr, text="🧹 New Q", command=self._clear_phases,
                  font=("Segoe UI", 8, "bold"), bg="#1E293B", fg="#38BDF8",
                  activebackground="#2563EB", activeforeground="#FFFFFF",
                  relief=tk.FLAT, padx=6, pady=1, cursor="hand2").pack(side=tk.RIGHT, padx=2)

        ans_container = tk.Frame(self.root, bg="#0A0F1E")
        ans_container.pack(fill=tk.BOTH, expand=True, padx=10, pady=3)

        # Two-panel interview view. Left gives immediate cues. Right holds the complete answer.
        points_panel = tk.Frame(ans_container, bg="#111827", width=230)
        points_panel.pack(side=tk.LEFT, fill=tk.Y, padx=(0, 8))
        points_panel.pack_propagate(False)
        tk.Label(points_panel, text="Quick points", bg="#111827", fg="#38BDF8",
                 font=("Segoe UI", 10, "bold"), anchor="w").pack(fill=tk.X, padx=8, pady=(8, 3))
        self.points_label = tk.Label(points_panel, text="Waiting for the question…", bg="#111827",
                                     fg="#F8FAFC", font=("Segoe UI", 10, "bold"),
                                     justify=tk.LEFT, anchor="nw", wraplength=205)
        self.points_label.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)
        answer_panel = tk.Frame(ans_container, bg="#0A0F1E")
        answer_panel.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        tk.Label(answer_panel, text="Full answer", bg="#0A0F1E", fg="#34D399",
                 font=("Segoe UI", 10, "bold"), anchor="w").pack(fill=tk.X)
        ans_container = answer_panel

        self.answer_scroll = ttk.Scrollbar(ans_container)
        self.answer_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        self.answer_text = tk.Text(ans_container, font=("Segoe UI", 9, "normal"), bg="#0D1A30", fg="#FFFFFF",
                                   relief=tk.FLAT, padx=10, pady=8, wrap=tk.WORD,
                                   insertbackground="#38BDF8", height=9,
                                   yscrollcommand=self.answer_scroll.set, borderwidth=1,
                                   highlightbackground="#1E3A8A", highlightcolor="#38BDF8", highlightthickness=1)
        self.answer_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.answer_scroll.config(command=self.answer_text.yview)

        self.answer_text.tag_configure("header", font=("Segoe UI", 8, "bold"), foreground="#38BDF8")
        self.answer_text.tag_configure("question", font=("Segoe UI", 8, "italic"), foreground="#94A3B8")
        self.answer_text.tag_configure("body", font=("Segoe UI", 9), foreground="#F8FAFC", spacing1=2, spacing3=4, lmargin2=19)
        self.answer_text.tag_configure("divider", font=("Segoe UI", 7), foreground="#334155")
        self.answer_text.tag_configure("placeholder", font=("Segoe UI", 9, "italic"), foreground="#64748B")

        self.answer_text.insert(tk.END, "Your AI-powered answer will appear here instantly as you speak...", "placeholder")
        self.answer_text.configure(state=tk.DISABLED)

        # Adjust buttons
        adj = tk.Frame(self.root, bg="#0A0F1E", padx=10, pady=4)
        adj.pack(fill=tk.X)
        tk.Label(adj, text="Adjust:", font=("Segoe UI", 8), fg="#475569", bg="#0A0F1E").pack(side=tk.LEFT)
        for mode in ["Shorter", "More Technical", "Expand", "In Hinglish", "In English"]:
            tk.Button(adj, text=mode, command=lambda m=mode: self._adjust(m),
                      font=("Segoe UI", 8), bg="#1E293B", fg="#94A3B8",
                      relief=tk.FLAT, padx=7, pady=2, cursor="hand2").pack(side=tk.LEFT, padx=3)

    def _update_alpha(self, val):
        self.root.attributes("-alpha", float(val))

    def _close(self):
        if getattr(self, "local", None):
            self.local.close()
        self.is_listening = False
        self.session += 1
        self.active_turn = None
        self.root.destroy()

    def _on_unmap(self, event):
        if event.widget == self.root and self.is_listening:
            self._stop_listening_ui()

    def _toggle_hide(self):
        if self.is_listening:
            self._stop_listening_ui()
        self.root.iconify()

    def _post_audio(self, session, fn):
        def deliver():
            if session == self.session and self.is_listening:
                fn()
        self._post_ui(deliver)

    def _toggle_mic(self):
        if not self.is_listening:
            self.is_listening = True
            self.last_speech_time = 0.0
            self.last_matched_topic = None
            self.mic_btn.configure(text="⏹ Stop Listening", bg="#EF4444", fg="#FFFFFF")
            self._set_status("🔴 Listening...", "#F87171")
            source_choice = str(self.audio_source_var.get())
            self.session += 1
            threading.Thread(target=self._audio_loop, args=(source_choice, self.session), daemon=True).start()
        else:
            self.is_listening = False
            self._stop_listening_ui()

    def _stop_listening_ui(self):
        self._pending_turns.clear()
        self.active_turn = None
        self.session += 1
        self.is_listening = False
        self.mic_btn.configure(text="🎤 Start Listening", bg="#10B981", fg="#000000")
        self._set_status("● Ready", "#10B981")

    def _alloc_phase_id(self):
        pid = self._next_phase_id
        self._next_phase_id += 1
        return pid

    def _update_quick_points(self, answer):
        if not hasattr(self, "points_label"):
            return
        if not answer or answer.startswith("⏳"):
            self.points_label.configure(text=answer or "Waiting for the question…")
            return
        if answer.startswith(("❌", "Preparing", "Listening")):
            self.points_label.configure(text=answer)
            return
        cues = recall_points(answer, self.profile.get("master_topics", []))
        self.points_label.configure(text="\n\n".join("• " + cue for cue in cues))

    def _clear_phases(self):
        self.active_turn = None
        self._pending_turns.clear()
        self._last_selected_item = None
        if hasattr(self, "points_label"):
            self.points_label.configure(text="Waiting for the question…")
        self.conversation_phases = []
        self.last_speech_time = 0.0
        self.last_matched_topic = None
        self.q_label.configure(text="Waiting for question...")
        self.answer_text.configure(state=tk.NORMAL)
        self.answer_text.delete("1.0", tk.END)
        self.answer_text.insert(tk.END, "Your AI-powered answer will appear here instantly as you speak...", "placeholder")
        self.answer_text.configure(state=tk.DISABLED)
        self._set_status("● Ready", "#10B981")

    def _audio_loop(self, source_choice, session):
        if self.session != session:
            return
        if self.config.get("deepgram_api_key", "").strip():
            initialized = ctypes.windll.ole32.CoInitialize(None) >= 0
            try:
                fs = 16000
                use_loopback = "device" in source_choice.lower() or "interviewer" in source_choice.lower()
                if use_loopback:
                    spk = sc.default_speaker()
                    dev = sc.get_microphone(id=str(spk.name), include_loopback=True)
                else:
                    dev = sc.default_microphone()
                with dev.recorder(samplerate=fs, channels=1) as rec:
                    self._stream_deepgram(rec, fs, session, self.config["deepgram_api_key"].strip())
                return
            except Exception:
                self._post_audio(session, lambda: self._set_status("⚠️ Deepgram unavailable; switching to built-in STT", "#FBBF24"))

            finally:
                if initialized:
                    ctypes.windll.ole32.CoUninitialize()

        initialized = ctypes.windll.ole32.CoInitialize(None) >= 0
        fs = 16000
        chunk_frames = int(0.10 * fs)
        use_loopback = "device" in source_choice.lower() or "interviewer" in source_choice.lower()

        # Pre-roll buffer preserves the first 0.6s of speech so leading words ('What...', 'How...') are never clipped
        preroll = collections.deque(maxlen=6)
        speech_chunks = []
        voiced_ticks = 0
        silence_ticks = 0
        min_voiced_ticks = 5       # >= 0.50s of actual voiced speech (ignores clicks/taps)
        end_silence_ticks = 4  # Allow a short natural pause on unfamiliar questions.
        decoder = technical = None
        decoded_chunks = 0
        preview = ""
        max_speech_ticks = 240     # up to 24s full question length
        noise_floor = 0.0008 if use_loopback else 0.0025

        try:
            if self.session != session:
                return
            if use_loopback:
                spk = sc.default_speaker()
                dev = sc.get_microphone(id=str(spk.name), include_loopback=True)
            else:
                dev = sc.default_microphone()

            with dev.recorder(samplerate=fs, channels=1) as rec:
                while self.is_listening and self.session == session:
                    data = rec.record(numframes=chunk_frames)
                    if self.session != session:
                        return
                    rms = float(np.sqrt(np.mean(data ** 2)))
                    if use_loopback:
                        threshold = 0.0018
                    else:
                        threshold = max(0.0032, min(0.014, noise_floor * 2.4))
                    if rms > threshold:
                        if not speech_chunks:
                            speech_chunks.extend(preroll)
                            preroll.clear()
                            turn = object()
                            speech = getattr(self, "speech", None)
                            decoder = speech.begin(fs) if speech else None
                            technical = speech.begin(fs, technical=True) if decoder else None
                            decoded_chunks = 0
                            preview = ""
                            self._post_audio(session, lambda t=turn: self._begin_question(t))
                        speech_chunks.append(data)
                        voiced_ticks += 1
                        # Two bounded snapshots on the existing Google STT path.
                        # Final recognition never waits for this worker.
                        if decoder is None and voiced_ticks in (12, 30) and self._preview_slot.acquire(False):
                            threading.Thread(target=self._transcribe_preview,
                                             args=(tuple(speech_chunks), fs, session, turn),
                                             daemon=True).start()
                        silence_ticks = 0
                    else:
                        if speech_chunks:
                            speech_chunks.append(data)
                            silence_ticks += 1
                        else:
                            preroll.append(data)
                            if not use_loopback:
                                noise_floor = 0.92 * noise_floor + 0.08 * rms
                    if decoder is not None and len(speech_chunks) > decoded_chunks:
                        try:
                            pcm = np.concatenate(speech_chunks[decoded_chunks:], axis=0)
                            decoded_chunks = len(speech_chunks)
                            chunk = (np.clip(pcm, -1, 1) * 32767).astype("<i2").tobytes()
                            if technical is not None and technical.AcceptWaveform(chunk):
                                technical = None
                            if decoder.AcceptWaveform(chunk):
                                decoder = None  # Full audio fallback for segmented results.
                            else:
                                partial = _normalize_tech_transcript(json.loads(decoder.PartialResult()).get("partial", ""))
                                if partial and partial != preview:
                                    preview = partial
                                    self._post_audio(session, lambda t=turn, q=partial: self._preview_question(q, t))
                        except Exception:
                            decoder = None
                    # Final decoding can recover the last word missing from a partial.
                    # Only a confident complete card may end the turn early.
                    local_text = ""
                    if decoder is not None and silence_ticks == 2 and voiced_ticks >= min_voiced_ticks:
                        if len(speech_chunks) <= 60:
                            local_text = _normalize_tech_transcript(LiveSpeech.technical_question(technical))
                        if not self._instant_voice_question(local_text):
                            local_text = _normalize_tech_transcript(LiveSpeech.finish(decoder))
                        decoder = technical = None
                    if speech_chunks and (self._instant_voice_question(local_text) or silence_ticks >= end_silence_ticks or len(speech_chunks) >= max_speech_ticks):
                        decoder = None
                        preview = ""
                        if voiced_ticks >= min_voiced_ticks:
                            full_data = np.concatenate(speech_chunks, axis=0)
                            speech_chunks = []
                            voiced_ticks = 0
                            silence_ticks = 0
                            if self._instant_voice_question(local_text):
                                self._post_audio(session, lambda t=turn, q=local_text: self._end_question(t, q))
                                continue
                            threading.Thread(
                                target=self._transcribe_and_query,
                                args=(full_data, fs, session, turn),
                                daemon=True,
                            ).start()
                        else:
                            self._post_audio(session, lambda t=turn: self._end_question(t, ""))
                            speech_chunks = []
                            voiced_ticks = 0
                            silence_ticks = 0
        except Exception:
            def disconnected():
                self._stop_listening_ui()
                self._set_status("Audio unavailable. Check the selected source.", "#EF4444")
            self._post_audio(session, disconnected)
        finally:
            if initialized:
                ctypes.windll.ole32.CoUninitialize()

    @staticmethod
    def _instant_voice_question(text):
        return bool(text and (bank_lookup(text) or card_key(text) or text.lower().strip(" .?!") in (
            "tell me about yourself", "introduce yourself",
            "what are your strengths", "why should we hire you")))

    def _stream_deepgram(self, recorder, fs, session, key):
        """Low-latency multilingual streaming transcription with noise-tolerant endpointing."""
        from websockets.sync.client import connect
        url = ("wss://api.deepgram.com/v1/listen?model=nova-3&language=multi"
               "&language_hint=hi&language_hint=en&encoding=linear16"
               f"&sample_rate={fs}&channels=1&interim_results=true"
               "&endpointing=350&utterance_end_ms=1000&punctuate=true"
               "&keyterm=Embedded%20C&keyterm=I2C&keyterm=SPI&keyterm=UART"
               "&keyterm=Watchdog&keyterm=brownout&keyterm=Safe%20Mode&keyterm=PWM&keyterm=telemetry")
        turn = None
        final_parts = []
        next_preview = 0.0
        with connect(url, additional_headers={"Authorization": "Token " + key}, open_timeout=8, close_timeout=1) as ws:
            self._post_audio(session, lambda: self._set_status("Listening · Deepgram", "#34D399"))
            while self.is_listening and self.session == session:
                samples = recorder.record(numframes=fs // 10)
                if self.session != session:
                    return
                ws.send((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())
                while True:
                    try:
                        event = json.loads(ws.recv(timeout=0))
                    except TimeoutError:
                        break
                    if event.get("type") == "Error":
                        raise RuntimeError(event.get("description", "Deepgram error"))
                    kind = event.get("type")
                    if kind not in ("Results", "UtteranceEnd"):
                        continue
                    alternatives = event.get("channel", {}).get("alternatives") or [{}]
                    text = alternatives[0].get("transcript", "").strip()
                    if text and turn is None:
                        turn = object()
                        next_preview = 0
                        self._post_audio(session, lambda t=turn: self._begin_question(t))
                    if turn is None:
                        continue
                    # A final segment may also carry speech_final. Include it just once.
                    question = " ".join(final_parts + [text]).strip()
                    if text and event.get("is_final"):
                        final_parts.append(text)
                    if kind == "UtteranceEnd" or event.get("speech_final"):
                        self._post_audio(session, lambda q=question, t=turn: self._end_question(t, q))
                        turn, final_parts = None, []
                    elif text and time.monotonic() >= next_preview:
                        next_preview = time.monotonic() + 0.15
                        self._post_audio(session, lambda q=question, t=turn: self._preview_question(q, t))

    def _begin_question(self, turn):
        self._pending_turns.add(turn)
        self.active_turn = turn
        self._set_status("Hearing question...", "#FBBF24")
        self.points_label.configure(text="Listening for key words...")

    def _end_question(self, turn, question):
        if turn not in self._pending_turns:
            return
        self._pending_turns.discard(turn)
        current = self.active_turn is turn
        if current:
            self.active_turn = None
        if question and not self._is_noise_transcript(question):
            if current:
                self._on_phrase_transcribed(question)
            elif self.active_turn is not None:
                # An older transcription must not replace the next live preview.
                cues = self.points_label.cget("text")
                heard = self.q_label.cget("text")
                self._on_phrase_transcribed(question)
                self.points_label.configure(text=cues)
                self.q_label.configure(text=heard)
            else:
                self._on_phrase_transcribed(question)
        elif current:
            self._update_quick_points(self.last_answer)
            self._set_status("Listening...", "#F87171")

    def _transcribe_preview(self, chunks, fs, session, turn):
        try:
            if self.session != session:
                return
            pcm = (np.clip(np.concatenate(chunks), -1, 1) * 32767).astype("<i2")
            recognizer = sr.Recognizer()
            recognizer.operation_timeout = 2.5
            audio = sr.AudioData(pcm.tobytes(), fs, 2)
            if self.session != session:
                return
            text = recognizer.recognize_google(audio, language="en-IN")
            if text and not self._is_noise_transcript(text):
                self._post_audio(session, lambda: self._preview_question(_normalize_tech_transcript(text), turn))
        except (sr.UnknownValueError, sr.RequestError, OSError):
            pass  # Optional preview. Full recognition runs independently.
        finally:
            self._preview_slot.release()

    def _quick_cues(self, question):
        text = question.lower()
        lang = self._get_answer_language()
        hinglish = (lang == "Hinglish")
        if bank_lookup(question) or card_key(question):
            return self._match_intent(question)[1]
        # Partial transcripts are for cues only. Never send a guess to the answer history.
        if any(word in text for word in ("difference between", "compare", " vs ", "antar", "fark", "अंतर")):
            return ("Dono terms define karo. Main trade-off compare karo. Har ek ka practical use case do."
                    if hinglish else "Define both terms. Contrast the key trade-off. Give a use case for each.")
        if any(word in text for word in ("debug", "troubleshoot", "failure", "not working")):
            return ("Symptom explain karo. Ek-ek cause isolate karo. Fix verify karne ka step batao."
                    if hinglish else "Describe the symptom. Isolate one cause at a time. Explain how to verify the fix.")
        if "i2c" in text and "spi" not in text:
            return ("SDA aur SCL par pull-ups hote hain. Device address bhejkar ACK check karo. Clock speed ya bus recovery batao."
                    if hinglish else "SDA and SCL use pull-ups. Address the device and check ACK. Mention clock speed or bus recovery.")
        if any(word in text for word in ("introduce yourself", "about yourself", "apne baare", "अपने बारे")):
            return ("Background batao. Core skills samjhao. Ek example do."
                    if hinglish else "Background. Core skills. One relevant example.")
        matches = ((len(k), item) for item in self.profile.get("master_topics", [])
                   for k in item.get("keywords", []) if self._kw_in_text(k, text))
        _, item = max(matches, key=lambda pair: pair[0], default=(0, {}))
        if item.get("answer") or item.get("answer_hinglish"):
            return _format_topic_answer(item, lang)
        if len(text.split()) < 3:
            return ""
        return ("Main idea pehle bolo. Ek technical reason do. Apne project ka concrete example jodo."
                if hinglish else "Give the main idea first. Explain one reason. Add a concrete example.")

    def _preview_question(self, question, turn):
        if self.active_turn is not turn:
            return
        self.q_label.configure(text=question[:260])
        cues = self._quick_cues(question)
        if cues:
            self._update_quick_points(cues)

    def _get_profile_vocab(self):
        extra = []
        c_name = self.profile.get("candidate_name", "").strip()
        if c_name:
            extra.append(c_name)
        for item in self.profile.get("master_topics", []):
            for kw in item.get("keywords", [])[:4]:
                if kw and len(kw) >= 3:
                    extra.append(kw)
        return extra

    @staticmethod
    def _is_noise_transcript(text):
        if not text:
            return True
        cleaned = re.sub(r"[^\w\s\u0900-\u097F]", "", text).strip().lower()
        if len(cleaned) < 3:
            return True
        noise_phrases = {
            "um", "uh", "hmm", "hm", "mm", "ah", "oh", "okay", "ok",
            "yeah", "yes", "no", "so", "well", "right", "you", "thank you", "thanks"
        }
        return cleaned in noise_phrases

    def _transcribe_and_query(self, audio_data, fs, session, turn):
        if session is not None and session != self.session:
            return
        try:
            self._post_audio(session, lambda: self._set_status("⚡ Transcribing question...", "#38BDF8"))
            pcm = (np.clip(audio_data, -1.0, 1.0) * 32767).astype(np.int16)
            buf = io.BytesIO()
            wavfile.write(buf, fs, pcm)
            wav_bytes = buf.getvalue()

            gemini_key = self.config.get("gemini_api_key", "").strip()
            extra_vocab = self._get_profile_vocab()

            results = queue.Queue()

            def recognize(provider):
                text = None
                try:
                    if provider == "gemini":
                        text = transcribe_with_gemini(gemini_key, wav_bytes, extra_vocab)
                    else:
                        audio = sr.AudioData(pcm.tobytes(), fs, 2)
                        raw = self.recognizer.recognize_google(audio, language="en-IN")
                        text = _normalize_tech_transcript(raw) if raw else None
                except Exception:
                    pass
                finally:
                    results.put((provider, (text or "").strip()))

            providers = ["gemini", "google"] if gemini_key else ["google"]
            for provider in providers:
                threading.Thread(target=recognize, args=(provider,), daemon=True).start()
            text = ""
            deadline = time.monotonic() + 4.5
            for _ in providers:
                try:
                    provider, candidate = results.get(timeout=max(0, deadline - time.monotonic()))
                except queue.Empty:
                    break
                if candidate and not self._is_noise_transcript(candidate):
                    text = candidate
                    if provider == "gemini":
                        break
                    # Brief preference for multilingual recognition if both are ready.
                    deadline = min(deadline, time.monotonic() + 0.15)
        except Exception:
            text = ""
        self._post_audio(session, lambda: self._end_question(turn, text))

    def _get_recent_history(self):
        history = []
        for p in self.conversation_phases[-3:]:
            q = (p.get("question") or "").strip()
            a = (p.get("answer") or "").strip()
            if q and a and not q.startswith("Topic:") and not a.startswith("⏳"):
                history.append((q, a))
        return history[-2:]

    def _on_phrase_transcribed(self, question):
        question = question.strip()
        if not question:
            return
        self._last_selected_item = None

        latest = self.conversation_phases[-1] if self.conversation_phases else None
        brief_only = re.fullmatch(r"(?:(?:please|can you|could you|बस|कृपया|थोड़ा|thoda)\s+)*(?:(?:in\s+)?(?:short|brief|briefly|shorter)|(?:शॉर्ट|शार्ट|संक्षेप|संक्षिप्त)\s+(?:में|मे)|(?:एक|ek)\s+(?:वाक्य|लाइन|sentence|line)\s+(?:में|mein|me))(?:\s+(?:बताइए|बताइये|बताएं|बताओ|bataiye|batao|please))?[.!?।]*$", question, re.I)
        if latest and brief_only:
            question = latest.get("question", "") + ". " + question
            self.conversation_phases.pop()

        history_context = self._get_recent_history()
        # A repeated standalone question can reuse its full answer across turns.
        if re.match(r"^(?:what is|what are|define|explain|how does|compare)\s", question, re.I) and not re.search(
                r"\b(it|they|he|she|that|this|these|those|its|them|their|same|above|previous|again|more|your|you|his|her)\b", question, re.I):
            history_context = []
        lang = self._get_answer_language()
        topic, instant_answer = self._match_intent(question)
        phase_id = self._alloc_phase_id()

        if instant_answer:
            self._append_phase(phase_id, topic, question, instant_answer, is_direct_topic=False)
            self._update_quick_points(instant_answer)
            word_count = len(question.split())
            has_extra_clause = bool(re.search(r"\b(and|also|specifically|detail|focus on|along with|aur|detail me)\b", question, re.I)) or word_count > 10
            if has_extra_clause and not bank_lookup(question) and not card_key(question):
                self._set_status(f"⚡ Matched ({topic}) — Tailoring to exact question...", "#38BDF8")
                threading.Thread(
                    target=self._fetch_answer,
                    args=(phase_id, question, topic, True, history_context, lang),
                    daemon=True,
                ).start()
            else:
                self._set_status(f"✅ Ready ({topic} • {lang}) — Read aloud!", "#34D399")
        else:
            cache = getattr(self, "_answer_cache", None)
            cached_ans = cache.get((question.lower(), lang)) if cache and not history_context else None
            is_oob = self._is_out_of_box_question(question)
            resolved_topic = "🎲 Out-of-Box Scenario" if is_oob else "Tailored Engineering"
            if cached_ans:
                self._append_phase(phase_id, resolved_topic, question, cached_ans, is_direct_topic=False)
                self._update_quick_points(cached_ans)
                self._set_status(f"⚡ Instant ({lang}) — Read aloud!", "#34D399")
                return

            status_text = f"🎲 Out-of-Box ({lang}) — Generating..." if is_oob else f"💡 Generating {lang} answer..."
            status_color = "#F59E0B" if is_oob else "#38BDF8"

            self._append_phase(phase_id, resolved_topic, question, "⏳ Generating tailored answer...", is_direct_topic=False)
            self._update_quick_points(self._quick_cues(question) or "Preparing answer...")
            self._set_status(status_text, status_color)
            threading.Thread(
                target=self._fetch_answer,
                args=(phase_id, question, resolved_topic, False, history_context, lang),
                daemon=True,
            ).start()

    def _append_phase(self, phase_id, topic, question, answer, is_direct_topic=False):
        self.last_speech_time = time.time()
        if len(self.conversation_phases) >= 50:
            self.conversation_phases.pop(0)
            for idx, existing in enumerate(self.conversation_phases, start=1):
                existing["phase"] = idx

        phase_num = len(self.conversation_phases) + 1
        phase_item = {
            "id": phase_id,
            "phase": phase_num,
            "topic": topic,
            "question": question,
            "answer": answer,
            "is_direct_topic": is_direct_topic,
        }
        self.conversation_phases.append(phase_item)
        self.last_question = question
        self.last_answer = answer
        self.last_matched_topic = topic
        self.q_label.configure(text=question[:220])
        self._render_phases()

    def _display_phase(self, topic, question, answer, is_direct_topic=False):
        phase_id = self._alloc_phase_id()
        self._append_phase(phase_id, topic, question, answer, is_direct_topic=is_direct_topic)
        self._update_quick_points(answer)
        return phase_id

    def _render_phases(self):
        self.answer_text.configure(state=tk.NORMAL)
        self.answer_text.delete("1.0", tk.END)

        for i, item in enumerate(self.conversation_phases):
            p_num = item["phase"]
            topic = item["topic"]
            q = item.get("question", "").strip()
            ans = numbered_answer(item["answer"])

            if i > 0:
                self.answer_text.insert(tk.END, "\n" + "─" * 64 + "\n", "divider")

            self.answer_text.insert(tk.END, f"🔹 Phase {p_num} • {topic}\n", "header")
            if q and not q.startswith("Topic:"):
                self.answer_text.insert(tk.END, f'"{q}"\n', "question")
            self.answer_text.insert(tk.END, f"{ans}\n", "body")

        self.answer_text.configure(state=tk.DISABLED)
        if len(self.conversation_phases) > 1:
            self.answer_text.see(tk.END)
        else:
            self.answer_text.see("1.0")

    def _fetch_answer(self, phase_id, question, topic, has_instant_answer=False, history_context=None, lang=None):
        gemini_key = self.config.get("gemini_api_key", "").strip()
        or_key = self.config.get("openrouter_api_key", "").strip()
        pref = self.config.get("active_provider", "auto")
        if lang not in ANSWER_LANGUAGES:
            lang = self._get_answer_language()
        sys_prompt = self.profile.get("system_prompt", "Answer strictly in first-person.")

        reference = related_context(question)
        if reference:
            sys_prompt += "\n" + reference

        # If Out-of-Box scenario or question is detected, inject high-priority guidance
        if topic == "🎲 Out-of-Box Scenario" or self._is_out_of_box_question(question):
            sys_prompt += (
                "\n\n[CRITICAL: OUT-OF-THE-BOX / SCENARIO QUESTION DETECTED]\n"
                "The interviewer asked a scenario, problem-solving, brainteaser, or unfamiliar technical question.\n"
                "Instructions for the candidate:\n"
                "1. Speak strictly in first-person ('I would...', 'In my system...', 'My approach is...').\n"
                "2. Keep the answer strictly between 50 and 75 words. Crisp, decisive, and confident.\n"
                "3. Address the exact scenario and state assumptions. Use units in calculations.\n"
                "4. Distinguish documented work from proposed tests. Never invent a project result.\n"
                "5. Explain a relevant verification step. If information is missing, say what to check."
            )

        sys_prompt += "\n\n" + _get_language_instruction(lang)

        last_emit = [0.0]
        def _emit_stream(partial):
            if has_instant_answer or not partial or re.search(r"[\u0900-\u097f]", partial):
                return
            now = time.monotonic()
            if now - last_emit[0] < 0.055:
                return
            last_emit[0] = now
            self._post_ui(lambda pid=phase_id, p=partial: self._stream_phase_answer(pid, p))

        answer = None
        if pref == "openrouter" and or_key:
            answer = call_openrouter(or_key, question, sys_prompt, history_context, lang=lang, on_chunk=_emit_stream)
        elif pref == "gemini" and gemini_key:
            answer = call_gemini(gemini_key, question, sys_prompt, history_context, lang=lang, on_chunk=_emit_stream)
        elif (gemini_key and or_key) or (pref == "auto" and getattr(self, "local", None) and self.local.ready):
            res_q = queue.Queue()
            cancel_event = threading.Event()
            winner_lock = threading.Lock()
            stream_owner = [None]

            def _make_racer_stream(name):
                def _on_chunk(partial):
                    if cancel_event.is_set() or has_instant_answer or not partial or len(partial) < 8 or re.search(r"[\u0900-\u097f\u4e00-\u9fff]", partial):
                        return
                    with winner_lock:
                        if stream_owner[0] is None:
                            stream_owner[0] = name
                        if stream_owner[0] != name:
                            return
                    _emit_stream(partial)
                return _on_chunk

            def _worker(name, fn, key):
                ans = None
                try:
                    ans = fn(key, question, sys_prompt, history_context, lang=lang,
                             on_chunk=_make_racer_stream(name), cancel_event=cancel_event)
                except Exception:
                    ans = None
                valid = bool(ans and not ans.startswith("❌") and not ans.startswith("API Error"))
                if name == "local" and valid:
                    valid = len(ans.split()) >= 8 and not _needs_language_retry(ans, lang) and not re.search(r"[\u4e00-\u9fff]", ans)
                res_q.put((name, ans, valid))

            racers = []
            if pref == "auto" and getattr(self, "local", None) and self.local.ready:
                relevant = [item["answer"] for item in self.profile.get("master_topics", [])
                            if any(self._kw_in_text(k, question.lower()) for k in item.get("keywords", []))]
                context = "Background: " + " ".join(relevant[:2]) if relevant else ""
                if not context and re.search(r"\b(your|you|yourself|aap)\b", question, re.I):
                    context = "Background: " + next((t["answer"] for t in self.profile.get("master_topics", []) if t["id"] == "intro"), "")
                if reference:
                    context = reference
                racers.append(("local", self.local.answer, context))
            if gemini_key:
                racers.append(("gemini", call_gemini, gemini_key))
            if or_key:
                racers.append(("openrouter", call_openrouter, or_key))
            for racer in racers:
                threading.Thread(target=_worker, args=racer, daemon=True).start()

            err_candidate = None
            deadline = time.monotonic() + 8.5
            for _ in racers:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                try:
                    source, ans, valid = res_q.get(timeout=rem)
                except queue.Empty:
                    break
                if valid:
                    answer = ans
                    break
                with winner_lock:
                    if stream_owner[0] == source:
                        stream_owner[0] = None
                if ans and ans.startswith("❌") and err_candidate is None:
                    err_candidate = ans
            cancel_event.set()
            if not answer and err_candidate:
                answer = err_candidate
        elif gemini_key:
            answer = call_gemini(gemini_key, question, sys_prompt, history_context, lang=lang, on_chunk=_emit_stream)
        elif or_key:
            answer = call_openrouter(or_key, question, sys_prompt, history_context, lang=lang, on_chunk=_emit_stream)

        if _needs_language_retry(answer, lang):
            provider, key = (call_openrouter, or_key) if or_key and (pref == "openrouter" or not gemini_key) else (call_gemini, gemini_key)
            retry_notes = {
                "English": "\nRewrite your response entirely in English.",
                "Hinglish": "\nRewrite your response entirely in natural Roman-script Hinglish (NO Devanagari script, keep English technical terms).",
                "Both": "\nRewrite using exact labels:\nEnglish: <answer>\nHinglish: <Roman-script Hinglish answer, NO Devanagari>.",
            }
            answer = provider(key, question, sys_prompt + retry_notes[lang], history_context, lang=lang)
            if _needs_language_retry(answer, lang):
                if has_instant_answer:
                    self._post_ui(lambda: self._set_status(f"Showing saved {lang} answer", "#38BDF8"))
                    return
                if lang == "English":
                    answer = "English answer unavailable. Please try again."
                elif lang == "Hinglish":
                    answer = "Hinglish answer unavailable. Please try again."
                else:
                    answer = "Answer unavailable in both languages. Please try again."

        is_fallback = False
        if not answer or answer.startswith("❌"):
            if has_instant_answer:
                self._post_ui(lambda: self._set_status(f"✅ Ready ({topic} • {lang}) — Read aloud!", "#34D399"))
                return
            if answer and answer.startswith("❌"):
                self._post_ui(lambda pid=phase_id, a=answer, t=topic: self._update_phase_answer(pid, t, a, False))
                return
            is_fallback = True
            eng_fb = self.profile.get("fallback_default", "I focus on first-principles engineering and structured delivery.")
            hing_fb = self.profile.get("fallback_default_hinglish", "Main first-principles engineering aur structured delivery par focus karta hoon.")
            if lang == "Hinglish":
                answer = hing_fb
            elif lang == "Both":
                answer = f"English: {eng_fb}\n\nHinglish: {hing_fb}"
            else:
                answer = eng_fb

        if re.search(r"\b(?:one|1|single)\s+(?:sentence|line)\b|\b(?:ek)\s+(?:sentence|line|vakya)\b", question, re.I):
            if lang == "Both" and "Hinglish:" in answer:
                parts = re.split(r"(?i)\n+Hinglish:\s*", answer.strip(), maxsplit=1)
                if len(parts) == 2:
                    e1 = re.split(r"(?<=[.!?।])\s+", parts[0].strip())[0]
                    h1 = re.split(r"(?<=[.!?।])\s+", parts[1].strip())[0]
                    answer = f"{e1}\n\nHinglish: {h1}"
            else:
                answer = re.split(r"(?<=[.!?।])\s+", answer.strip())[0]

        cache = getattr(self, "_answer_cache", None)
        if cache is not None and not is_fallback and answer and "unavailable" not in answer.lower() and not history_context:
            if len(cache) >= 64:
                cache.pop(next(iter(cache)))
            cache[(question.lower().strip(), lang)] = answer

        self._post_ui(lambda pid=phase_id, a=answer, t=topic: self._update_phase_answer(pid, t, a, has_instant_answer))

    def _stream_phase_answer(self, phase_id, partial_text):
        if not partial_text or not getattr(self, "conversation_phases", None):
            return
        for p in self.conversation_phases:
            if p.get("id") == phase_id:
                if p.get("answer") == partial_text:
                    return
                p["answer"] = partial_text
                if self.conversation_phases[-1].get("id") == phase_id:
                    self.last_answer = partial_text
                    if self.active_turn is None and len(partial_text) >= 24:
                        self._update_quick_points(partial_text)
                self._render_phases()
                break

    def _update_phase_answer(self, phase_id, topic, answer, has_instant_answer):
        target_found = False
        if self.conversation_phases:
            for p in self.conversation_phases:
                if p.get("id") == phase_id:
                    p["answer"] = answer
                    target_found = True
                    break
            if target_found:
                if self.conversation_phases[-1].get("id") == phase_id:
                    self.last_answer = answer
                    if self.active_turn is None:
                        self._update_quick_points(answer)
                self._render_phases()

        if target_found and self.active_turn is None and self.conversation_phases[-1]["id"] == phase_id:
            status_msg = f"✅ Refined ({topic}) — Read aloud!" if has_instant_answer else "✅ Ready — Read aloud!"
            self._set_status(status_msg, "#34D399")

    def _load_direct_topic(self, item):
        self._last_selected_item = item
        lang = self._get_answer_language()
        if isinstance(item, dict):
            b_label = item.get("button_label", item.get("id"))
            t_title = item.get("title", b_label)
            t_ans = _format_topic_answer(item, lang)
        else:
            t_title = str(item)
            t_ans = ""

        if self.conversation_phases and self.conversation_phases[-1].get("is_direct_topic") and self.conversation_phases[-1].get("topic") == t_title:
            self.conversation_phases[-1]["answer"] = t_ans
            self.conversation_phases[-1]["question"] = f"Topic: {t_title}"
            self._update_quick_points(t_ans)
            self._render_phases()
        else:
            self._display_phase(t_title, f"Topic: {t_title}", t_ans, is_direct_topic=True)
        self._set_status(f"✅ Master Answer Loaded ({lang}) — Ready to speak!", "#34D399")

    def _copy_answer(self):
        if self.conversation_phases:
            full_text = []
            for p in self.conversation_phases:
                full_text.append(f"[Phase {p['phase']} • {p['topic']}]\n{numbered_answer(p['answer'])}")
            combined = "\n\n".join(full_text)
            self.root.clipboard_clear()
            self.root.clipboard_append(combined)
            self._set_status("📋 All phases copied to clipboard!", "#38BDF8")
        elif self.last_answer:
            self.root.clipboard_clear()
            self.root.clipboard_append(numbered_answer(self.last_answer))
            self._set_status("📋 Copied to clipboard!", "#38BDF8")

    def _on_manual_submit(self):
        q = self.manual_entry.get().strip()
        if q:
            self.manual_entry.delete(0, tk.END)
            self._on_phrase_transcribed(q)

    def _adjust(self, mode):
        if not self.conversation_phases:
            return
        latest = self.conversation_phases[-1]
        ans = latest["answer"]
        if not ans or "appears here" in ans or ans.startswith("⏳"):
            return

        pid = latest.get("id")
        lang = self._get_answer_language()
        if mode in ("In Hinglish", "In English"):
            target_lang = "Hinglish" if mode == "In Hinglish" else "English"
            if getattr(self, "_last_selected_item", None) is not None and latest.get("is_direct_topic"):
                self._set_answer_language(target_lang)
                return
            q = (latest.get("question") or "").strip()
            if q and not q.startswith("Topic:"):
                cache = getattr(self, "_answer_cache", None)
                cached = cache.get((q.lower(), target_lang)) if cache else None
                if cached:
                    latest["answer"] = cached
                    self.last_answer = cached
                    self._update_quick_points(cached)
                    self._render_phases()
                    self._set_status(f"⚡ Instant ({target_lang})", "#34D399")
                    return
                self._set_status(f"🌐 Converting to {target_lang}...", "#38BDF8")
                threading.Thread(
                    target=self._fetch_answer,
                    args=(pid, q, latest.get("topic", "Tailored Engineering"), False, None, target_lang),
                    daemon=True,
                ).start()
            return

        if mode == "Shorter":
            parts = ans.split(". ")
            new = ". ".join(parts[:2]) + ("." if not parts[0].endswith(".") else "")
        elif mode == "Simpler":
            new = (ans.replace("architecture", "system structure")
                      .replace("optimization", "performance tuning")
                      .replace("scalability", "growth capacity"))
        elif mode == "More Technical":
            if lang == "Hinglish":
                new = (ans + " Isme maine performance trade-offs evaluate kiye, modular interfaces structure kiye, "
                       "aur realistic workloads par throughput validate kiya.")
            else:
                new = (ans + " In doing so, I evaluated performance trade-offs, structured modular interfaces, "
                       "and validated throughput under realistic workloads.")
        elif mode == "Expand":
            if lang == "Hinglish":
                new = (ans + " Is poore kaam me maine clean documentation maintain ki, industry best practices follow ki, "
                       "aur technical requirements ke saath step-by-step verify kiya.")
            else:
                new = (ans + " Throughout this work, I maintained clean documentation, adhered to domain best practices, "
                       "and coordinated closely with technical stakeholders.")
        else:
            new = ans

        latest["answer"] = new
        self.last_answer = new
        self._update_quick_points(new)
        self._render_phases()
        self._set_status(f"✨ Adjusted ({mode})", "#38BDF8")

    def _set_status(self, text, color):
        self.status_lbl.configure(text=text, fg=color)

    def _ask_for_api_key(self):
        win = tk.Toplevel(self.root)
        win.attributes("-toolwindow", True)
        win.title("Interview Copilot - Settings")
        win.geometry("490x540")
        win.configure(bg="#0A0F1E")
        win.transient(self.root)
        win.after(40, lambda: make_window_capture_invisible(win))
        win.after(250, lambda: make_window_capture_invisible(win))

        tk.Label(win, text="🔑 Configure Your AI API Keys", font=("Segoe UI", 11, "bold"),
                 fg="#38BDF8", bg="#0A0F1E").pack(pady=(14, 2))
        tk.Label(win, text="Keys are stored locally on your machine in config.json.",
                 font=("Segoe UI", 8), fg="#64748B", bg="#0A0F1E").pack(pady=(0, 10))

        frame = tk.Frame(win, bg="#0A0F1E", padx=16)
        frame.pack(fill=tk.BOTH, expand=True)

        tk.Label(frame, text="Google Gemini API Key (100% Free):", font=("Segoe UI", 9, "bold"),
                 fg="#F8FAFC", bg="#0A0F1E", anchor="w").pack(fill=tk.X, pady=(4, 2))
        g_entry = tk.Entry(frame, font=("Segoe UI", 9), bg="#1E293B", fg="#FFFFFF",
                           insertbackground="#38BDF8", relief=tk.FLAT)
        g_entry.pack(fill=tk.X, ipady=4)
        g_entry.insert(0, self.config.get("gemini_api_key", ""))

        tk.Label(frame, text="Get free key at: https://aistudio.google.com/app/apikey",
                 font=("Segoe UI", 8), fg="#94A3B8", bg="#0A0F1E", anchor="w").pack(fill=tk.X, pady=(1, 10))

        tk.Label(frame, text="OpenRouter API Key (Optional Backup):", font=("Segoe UI", 9, "bold"),
                 fg="#F8FAFC", bg="#0A0F1E", anchor="w").pack(fill=tk.X, pady=(4, 2))
        or_entry = tk.Entry(frame, font=("Segoe UI", 9), bg="#1E293B", fg="#FFFFFF",
                            insertbackground="#38BDF8", relief=tk.FLAT)
        or_entry.pack(fill=tk.X, ipady=4)
        or_entry.insert(0, self.config.get("openrouter_api_key", ""))

        tk.Label(frame, text="Deepgram API Key · multilingual live transcription:", font=("Segoe UI", 9, "bold"),
                 fg="#38BDF8", bg="#0A0F1E", anchor="w").pack(fill=tk.X, pady=(4, 2))
        tk.Label(frame, text="Supports English, Hindi, Hinglish and code-switching.", font=("Segoe UI", 8),
                 fg="#94A3B8", bg="#0A0F1E", anchor="w").pack(fill=tk.X)
        dg_entry = tk.Entry(frame, show="•", font=("Segoe UI", 9), bg="#1E293B", fg="#FFFFFF",
                            insertbackground="#38BDF8", relief=tk.FLAT)
        dg_entry.pack(fill=tk.X, ipady=4, pady=(2, 10))
        dg_entry.insert(0, self.config.get("deepgram_api_key", ""))

        tk.Label(frame, text="Get key at: https://openrouter.ai/keys",
                 font=("Segoe UI", 8), fg="#94A3B8", bg="#0A0F1E", anchor="w").pack(fill=tk.X, pady=(1, 10))

        tk.Label(frame, text="Active Provider:", font=("Segoe UI", 9, "bold"),
                 fg="#F8FAFC", bg="#0A0F1E", anchor="w").pack(fill=tk.X, pady=(4, 2))
        pref_var = tk.StringVar(value=self.config.get("active_provider", "auto"))
        p_menu = ttk.Combobox(frame, textvariable=pref_var,
                              values=["auto (Qwen + configured cloud providers)", "gemini", "openrouter"],
                              state="readonly", font=("Segoe UI", 8))
        p_menu.pack(fill=tk.X, pady=(0, 14))

        def save():
            gk = g_entry.get().strip()
            ok = or_entry.get().strip()
            dk = dg_entry.get().strip()
            pr = pref_var.get().split()[0]
            self.config["gemini_api_key"] = gk
            self.config["openrouter_api_key"] = ok
            self.config["deepgram_api_key"] = dk
            self.config["active_provider"] = pr
            self._configure_local_answers()
            save_config(self.config)
            if gk:
                _HTTP_POOL.prewarm("generativelanguage.googleapis.com")
            if ok:
                _HTTP_POOL.prewarm("openrouter.ai")
            self._set_status("✅ Settings saved successfully", "#34D399")
            win.destroy()

        tk.Button(frame, text="💾 Save Settings", command=save, font=("Segoe UI", 9, "bold"),
                  bg="#10B981", fg="#000000", relief=tk.FLAT, pady=6, cursor="hand2").pack(fill=tk.X, pady=6)

def restore_existing():
    hwnd = win32gui.FindWindow("TkTopLevel", APP_TITLE)
    if not hwnd:
        return False
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    try:
        win32gui.SetForegroundWindow(hwnd)
    except win32gui.error:
        win32gui.FlashWindow(hwnd, True)
    return True

def main():
    if restore_existing():
        return
    root = tk.Tk()
    app = FriendCopilotOverlay(root)
    root.mainloop()

if __name__ == "__main__":
    main()
