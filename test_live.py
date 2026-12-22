import unittest
import json
import threading
from unittest.mock import Mock, MagicMock, patch
import copilot_overlay as app

class LiveTests(unittest.TestCase):
    def setUp(self):
        self.ui = ui = object.__new__(app.FriendCopilotOverlay)
        ui.profile = app.load_profile()
        ui.session, ui.is_listening = 1, True
        ui._post_ui = lambda fn: fn()
        ui.points_label, ui.q_label, ui._set_status = Mock(), Mock(), Mock()
        ui._on_phrase_transcribed = Mock()
        ui._pending_turns = set()
        ui._preview_slot = threading.BoundedSemaphore(1)

    def test_early_cue_and_late_preview(self):
        ui = self.ui
        turn = object()
        ui._begin_question(turn)
        self.assertTrue(ui._preview_slot.acquire(False))
        with patch.object(app.sr.Recognizer, "recognize_google", return_value="How does I2C work"):
            ui._transcribe_preview([app.np.zeros((32000,1))],16000,1,turn)
        self.assertIn("SDA",ui.points_label.configure.call_args.kwargs["text"])
        ui._on_phrase_transcribed.assert_not_called()
        ui._end_question(turn,"How does I2C work?")
        ui._on_phrase_transcribed.assert_called_once_with("How does I2C work?")
        ui.points_label.reset_mock()
        ui._preview_question("old question",turn)
        ui.points_label.configure.assert_not_called()

    def test_finish_without_waiting_for_slow_provider(self):
        ui = self.ui
        ui._begin_question(object())
        ui.config = {"gemini_api_key":"mock"}
        ui.recognizer = Mock()
        ui.recognizer.recognize_google.return_value = "Explain PWM"
        gate = threading.Event()
        with patch.object(app, "transcribe_with_gemini", side_effect=lambda *_: gate.wait(2) and "Explain PWM"):
            start = app.time.monotonic()
            try:
                ui._transcribe_and_query(app.np.zeros((32000,1)),16000,1,ui.active_turn)
                self.assertLess(app.time.monotonic()-start,1.5)
                ui._on_phrase_transcribed.assert_called_once_with("Explain PWM")
            finally:
                gate.set()

    def test_stream_final_has_no_duplicate_words(self):
        ui = self.ui
        rec = Mock()
        rec.record.return_value = app.np.zeros((1600,1))
        ws = MagicMock()
        events = iter([json.dumps({"type":"Results","is_final":True,"speech_final":end,
                         "channel":{"alternatives":[{"transcript":part}]}})
                       for part,end in [("Explain",False),("SPI",True)]])
        def receive(timeout):
            try:
                return next(events)
            except StopIteration:
                ui.is_listening = False
                raise TimeoutError
        ws.recv.side_effect = receive
        with patch("websockets.sync.client.connect") as connect:
            connect.return_value.__enter__.return_value = ws
            ui._stream_deepgram(rec,16000,1,"mock")
        ui._on_phrase_transcribed.assert_called_once_with("Explain SPI")

    def test_close(self):
        ui = self.ui
        ui.root = Mock()
        ui._close()
        self.assertFalse(ui.is_listening)
        ui.root.destroy.assert_called_once()
        ui._post_audio(1,ui._on_phrase_transcribed)
        ui._on_phrase_transcribed.assert_not_called()

    def test_gemini_sse_streaming_and_no_deprecated_temperature(self):
        sse_lines = [
            b'event: step.delta\n',
            b'data: {"event_type":"step.delta","delta":{"type":"text","text":"I2C uses "}}\n',
            b'event: step.delta\n',
            b'data: {"event_type":"step.delta","delta":{"type":"text","text":"SDA and SCL lines."}}\n',
            b'data: [DONE]\n',
            b'',
        ]
        line_iter = iter(sse_lines)
        fake_resp = Mock()
        fake_resp.status = 200
        fake_resp.will_close = True
        fake_resp.getheader.return_value = "text/event-stream; charset=utf-8"
        fake_resp.readline.side_effect = lambda: next(line_iter, b"")
        fake_conn = Mock()
        seen_payloads = []

        def fake_post(host, path, body_bytes, headers, timeout=6.5):
            seen_payloads.append(json.loads(body_bytes.decode("utf-8")))
            return fake_conn, fake_resp

        streamed = []
        with patch.object(app, "_https_post", side_effect=fake_post):
            ans = app.call_gemini("mock-key", "Explain I2C", "System", lang="English", on_chunk=streamed.append)

        self.assertEqual(ans, "I2C uses SDA and SCL lines.")
        self.assertEqual(streamed, ["I2C uses", "I2C uses SDA and SCL lines."])
        self.assertNotIn("temperature", seen_payloads[0]["generation_config"])
        self.assertTrue(seen_payloads[0]["stream"])

    def test_parallel_race_returns_fastest_provider(self):
        ui = self.ui
        ui.config = {"active_provider": "auto", "gemini_api_key": "g", "openrouter_api_key": "o", "answer_language": "Hinglish"}
        ui._update_phase_answer = Mock()
        ui._stream_phase_answer = Mock()
        ui._answer_cache = {}
        slow_gate = threading.Event()
        fast_reply = "I2C me SDA aur SCL do lines hoti hain jo pull-up resistors ke saath kaam karti hain."

        def slow_openrouter(*args, cancel_event=None, **kwargs):
            if cancel_event is not None:
                cancel_event.wait(2.0)
            else:
                slow_gate.wait(2.0)
            return None

        with patch.object(app, "call_gemini", return_value=fast_reply), \
             patch.object(app, "call_openrouter", side_effect=slow_openrouter):
            start = app.time.monotonic()
            ui._fetch_answer(1, "How does I2C work?", "Tailored Engineering")
            elapsed = app.time.monotonic() - start
            slow_gate.set()

        self.assertLess(elapsed, 0.5)
        self.assertEqual(ui._update_phase_answer.call_args.args[2], fast_reply)
        self.assertEqual(ui._answer_cache[("how does i2c work?", "Hinglish")], fast_reply)
