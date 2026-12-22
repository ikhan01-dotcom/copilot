"""Offline benchmark. Uses synthetic speech in memory, never a microphone or cloud API."""
import json
from time import perf_counter, sleep
from unittest.mock import patch
import threading

import numpy as np
import win32com.client as com
from scipy.signal import resample_poly

import copilot_overlay as app
from local_engine import LiveSpeech, LocalAnswers


def speech_sample(question):
    stream = com.Dispatch('SAPI.SpMemoryStream')
    fmt = com.Dispatch('SAPI.SpAudioFormat')
    fmt.Type = 18
    stream.Format = fmt
    voice = com.Dispatch('SAPI.SpVoice')
    voice.AudioOutputStream = stream
    voice.Speak(question)
    data = np.frombuffer(bytes(stream.GetData()), dtype='<i2') / 32768.
    data = resample_poly(data, 16000, stream.Format.GetWaveFormatEx().SamplesPerSec)
    end = np.where(abs(data) > .005)[0][-1]
    return np.pad(data[:end], (0, 16000)).reshape(-1, 1), end / 16000


def benchmark_cards(questions=None):
    speech = LiveSpeech()
    speech.load()
    assert speech.model is not None
    root = app.tk.Tk()
    root.withdraw()
    config = dict(active_provider='auto', answer_language='Hinglish', local_answers=False, local_speech=False)
    with patch.object(app, 'load_config', return_value=config):
        ui = app.FriendCopilotOverlay(root)
    ui.speech = speech
    ui._post_audio = lambda session, action: action()
    ui._transcribe_and_query = lambda *args: None
    ui._transcribe_preview = lambda *args: None
    ui._fetch_answer = lambda *args: None
    root.update_idletasks()
    for question in questions or ('Tell me about yourself', 'What is I two C', 'What is S P I', 'Explain P W M', 'What are your strengths', 'What is volatile'):
        data, end = speech_sample(question)
        ui.is_listening = True
        before = len(ui.conversation_phases)
        pos = 0
        start = perf_counter()
        def read(numframes):
            nonlocal pos
            pos += numframes
            sleep(max(0, start + pos / 16000 - perf_counter()))
            if pos >= len(data):
                ui.is_listening = False
                return np.zeros((numframes, 1))
            return data[pos-numframes:pos]
        def finished(turn, text):
            app.FriendCopilotOverlay._end_question(ui, turn, text)
            root.update_idletasks()
            if len(ui.conversation_phases) > before:
                print(question, '->', text, round(1000*(perf_counter()-start-end)), 'ms', flush=True)
                ui.is_listening = False
        ui._end_question = finished
        with patch.object(app.sc, 'default_microphone') as mic:
            mic.return_value.recorder.return_value.__enter__.return_value.record = read
            ui._audio_loop('Microphone', ui.session)
        if len(ui.conversation_phases) == before:
            print(question, '-> cloud fallback needed', flush=True)
    ui._close()


def benchmark_model():
    local = LocalAnswers()
    try:
        start = perf_counter()
        local.start()
        if not local.ready:
            raise RuntimeError('Local model unavailable')
        print('Loaded in', round(perf_counter()-start, 2), 's', flush=True)
        for lang in ('English', 'Hinglish', 'Hinglish'):
            start = perf_counter()
            first = []
            def on_chunk(text):
                if text and not first:
                    first.append(perf_counter()-start)
            answer = local.answer('', 'Why does I2C need pull-up resistors?', '', [], lang, on_chunk, threading.Event())
            print(lang, 'first', round(first[0], 3) if first else None, 'full', round(perf_counter()-start, 3), answer, flush=True)
    finally:
        local.close()


if __name__ == '__main__':
    import sys
    if '--model' in sys.argv:
        benchmark_model()
    elif '--technical' in sys.argv:
        benchmark_cards(['What is a pointer', 'What is a deadlock', 'What is priority inversion',
                         'What is a satellite bus', 'What is a race condition', 'What is a link budget'])
    else:
        benchmark_cards()
