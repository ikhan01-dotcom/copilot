"""Project-local speech recognition and a private loopback llama.cpp worker."""
import atexit
import http.client
import json
from pathlib import Path
import secrets
import re
from practice_bank import ROWS
import socket
import subprocess
import sys
import threading

ROOT = Path(__file__).resolve().parent / 'local_ai'


class LiveSpeech:
    def __init__(self):
        self.model = None
        self.decoder = None
        self.grammar = None

    def load(self):
        try:
            folder = str(ROOT / 'speech')
            if folder not in sys.path:
                sys.path.append(folder)
            import vosk
            vosk.SetLogLevel(-1)
            self.decoder = vosk.KaldiRecognizer
            model = vosk.Model(str(ROOT / 'vosk-model-small-en-in-0.4'))
            self.grammar = self.make_grammar(model)
            self.model = model
        except Exception:
            self.model = None

    def begin(self, rate, technical=False):
        if self.model is not None:
            try:
                rec = self.decoder(self.model, rate, self.grammar) if technical else self.decoder(self.model, rate)
                rec.SetWords(True)
                return rec
            except Exception:
                return None

    @staticmethod
    def finish(rec):
        if rec is None:
            return ''
        try:
            data = json.loads(rec.FinalResult())
            words = data.get('result', [])
            if words and min(w['conf'] for w in words) >= 0.80:
                return data['text']
        except Exception:
            pass
        return ''

    @staticmethod
    def make_grammar(model):
        """Retry short utterances with spelled-out terms and common alternatives."""
        phrases = ['tell me about yourself', 'introduce yourself', 'what are your strengths',
                   'what are your weaknesses', 'what are your strengths and weaknesses',
                   'what is i two see', 'what is volatile', 'what is s p i',
                   'explain p w m', 'what is d m a', 'what is a d c', 'what is you art',
                   'what is voltage', 'what is current', 'what is a diode',
                   'what is a transistor', 'what is the difference between',
                   'how does it work', 'what is the function of', 'why do we need',
                   'what is volatile memory', 'what is volatile in c',
                   'what is i two see used for', 'what is a right to see', '[unk]']
        vocab = {}
        for row in ROWS:
            for alias in row['aliases']:
                phrase = re.sub(r"[^a-z0-9 ]", " ", alias.lower())
                phrase = " ".join(phrase.split())
                if not 2 <= len(phrase.split()) <= 14:
                    continue
                for word in phrase.split():
                    if word not in vocab:
                        vocab[word] = model.vosk_model_find_word(word) >= 0
                if all(vocab[w] for w in phrase.split()):
                    phrases.append(phrase)
        return json.dumps(sorted(set(phrases)))

    @staticmethod
    def technical_question(rec):
        """Accept complete, high-confidence phrases only. Keep unfamiliar words unmatched."""
        try:
            if rec is None:
                return ""
            words = json.loads(rec.FinalResult()).get('result', [])
            if words and words[0]['word'] == '[unk]' and words[0]['end'] <= .12:
                words.pop(0)
            text = ' '.join(w['word'] for w in words)
            if len(words) >= 3 and '[unk]' not in text and all(w['conf'] >= .94 for w in words):
                return text
        except Exception:
            pass
        return ''


class LocalAnswers:
    def __init__(self):
        self.process = None
        self.ready = False
        self.closed = threading.Event()
        self.token = secrets.token_urlsafe(32)
        self.slot = threading.Lock()
        atexit.register(self.close)

    def start(self):
        exe = ROOT / 'runtime' / 'llama-server.exe'
        model = ROOT / 'qwen.gguf'
        if not exe.is_file() or not model.exists() or model.stat().st_size != 2104932768:
            return
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            self.port = sock.getsockname()[1]
        command = [str(exe), '-m', str(model), '-c', '4096', '-np', '1',
                   '--host', '127.0.0.1', '--port', str(self.port), '--no-webui',
                   '--api-key', self.token, '-t', '5']
        for layers in ('auto', '0'):
            if self.closed.is_set():
                return
            try:
                self.process = subprocess.Popen(command + ['-ngl', layers], cwd=exe.parent,
                    creationflags=subprocess.CREATE_NO_WINDOW, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                for _ in range(240):
                    if self.closed.wait(.15) or self.process.poll() is not None:
                        break
                    conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=.4)
                    try:
                        conn.request('GET', '/health', headers=self.headers())
                        if conn.getresponse().status == 200 and not self.closed.is_set():
                            self.ready = True
                            return
                    except OSError:
                        pass
                    finally:
                        conn.close()
                self.process.terminate()
            except OSError:
                return

    def headers(self):
        return {'Authorization': 'Bearer ' + self.token, 'Content-Type': 'application/json'}

    def close(self):
        self.closed.set()
        self.ready = False
        if self.process and self.process.poll() is None:
            self.process.terminate()
            self.process.wait(timeout=5)

    def answer(self, key, question, system_prompt, history, lang, on_chunk, cancel_event):
        if not self.ready or not self.slot.acquire(False):
            return
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=9)
        try:
            style = {'English':'English only', 'Hinglish':'Hindi written in Roman letters, using English technical nouns. Never answer entirely in English.',
                     'Both':'two paragraphs labeled English: and Hinglish: (Latin letters only)'}[lang]
            messages = [dict(role='system', content='Answer this engineering interview question directly in '+style+
                        ' Give a complete spoken answer in 2-3 short sentences. No headings or bullets unless requested. Never invent personal experience.')]
            if lang == 'Hinglish':
                messages.extend([dict(role='user', content='What is the purpose of a watchdog timer?'),
                                 dict(role='assistant', content='Watchdog timer ka kaam system ko hang hone par recover karna hai. Agar firmware time par timer reset nahi karta, toh watchdog microcontroller ko restart kar deta hai.')])
            if key:
                messages.append(dict(role='user', content=key))
            for q, a in (history or [])[-1:]:
                messages.extend([dict(role='user', content=q[:300]), dict(role='assistant', content=a[:600])])
            messages.append(dict(role='user', content=question))
            payload = json.dumps(dict(messages=messages, max_tokens=320 if lang=='Both' else 180,
                                      temperature=.2, stream=True, cache_prompt=True))
            conn.request('POST', '/v1/chat/completions', payload, self.headers())
            response = conn.getresponse()
            if response.status != 200:
                return
            text = ''
            for line in response:
                if cancel_event.is_set():
                    return
                if not line.startswith(b'data: ') or line.strip()==b'data: [DONE]':
                    continue
                choice = json.loads(line[6:])['choices'][0]
                chunk = choice.get('delta', {}).get('content')
                if chunk:
                    text += chunk
                    on_chunk(text.strip())
                if choice.get('finish_reason') == 'stop':
                    return text.strip()
        finally:
            conn.close()
            self.slot.release()
