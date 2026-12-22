import unittest
from unittest.mock import Mock, patch

import copilot_overlay as app
from recall import CARDS, POINTS, card_key, recall_points


class RecallTests(unittest.TestCase):
    def setUp(self):
        self.ui = ui = object.__new__(app.FriendCopilotOverlay)
        ui.config = {"active_provider": "auto", "answer_language": "English"}
        ui.profile = app.load_profile()
        ui._next_phase_id = 1
        ui.conversation_phases = []
        ui._answer_cache = {}
        ui._render_phases = Mock()
        ui._set_status = Mock()
        ui.points_label = Mock()
        ui.q_label = Mock()
        ui._post_ui = lambda f: f()
        ui.active_turn = None

    def test_technical_questions(self):
        for lang in app.ANSWER_LANGUAGES:
            self.ui.config['answer_language'] = lang
            for key, (points, english, hinglish) in CARDS.items():
                self.ui._on_phrase_transcribed('What is ' + key + '?')
                self.assertEqual(self.ui.last_answer, app._format_topic_answer(
                    {'answer': english, 'answer_hinglish': hinglish}, lang))
                self.assertFalse(app._needs_language_retry(self.ui.last_answer, lang))
                self.assertEqual(recall_points(self.ui.last_answer, []), points.split('|'))

    def test_profile_cues(self):
        topics = self.ui.profile['master_topics']
        for topic in topics:
            for lang in app.ANSWER_LANGUAGES:
                answer = app._format_topic_answer(topic, lang)
                self.assertEqual(recall_points(answer, topics), POINTS[topic['id']].split('|'))

    def test_detail_not_card(self):
        self.assertEqual(card_key('What is a watchdog timer used for?'), 'watchdog')
        self.assertEqual(card_key('Why does I2C need pull-up resistors?'), 'i2c pull-ups')
        self.assertEqual(self.ui._match_intent('Explain watchdog timer configuration'), (None, None))
        for q in ('What is volatile memory?', 'How does I2C arbitration work?',
                  'What is I2C used for?', 'What is voltage?', 'SPI vs UART'):
            self.assertIsNone(card_key(q))
            self.assertTrue(self.ui._instant_voice_question(q))
            self.assertEqual(self.ui._match_intent(q)[0], app.bank_lookup(q)["title"])

    def test_technical_speech(self):
        for phrase, key in [('i two see','i2c'), ('a d c','adc'), ('d m a','dma'), ('p w m','pwm')]:
            self.assertEqual(card_key(app._normalize_tech_transcript('what is '+phrase)), key)

    def test_short_points(self):
        points = recall_points('I first check the power supply and measure the voltage. Then I inspect the I2C lines. I verify the ACK with a logic analyzer.', [])
        self.assertTrue(2 <= len(points) <= 4)
        self.assertTrue(all(len(cue.split()) <= 4 for cue in points))
        self.assertIn('I2C', ' '.join(points))

    def test_context_cache(self):
        ui = self.ui
        ui._on_phrase_transcribed('Explain PWM')
        ui._answer_cache[('what is hysteresis?', 'English')] = 'Two thresholds prevent chatter.'
        ui._on_phrase_transcribed('What is hysteresis?')
        self.assertEqual(ui.last_answer, 'Two thresholds prevent chatter.')
        ui._answer_cache[('how does it work?', 'English')] = 'Stale answer'
        with patch.object(app.threading, 'Thread') as worker:
            ui._on_phrase_transcribed('How does it work?')
            worker.assert_called_once()
            self.assertNotEqual(ui.last_answer, 'Stale answer')

    def test_local_fallback(self):
        ui = self.ui
        ui.local = Mock(ready=True)
        ui.local.answer.return_value = 'I use a pull-up resistor to set the idle level high.'
        ui._update_phase_answer = Mock()
        ui._fetch_answer(1, 'Why use a pull-up?', 'ECE')
        self.assertEqual(ui._update_phase_answer.call_args.args[2], ui.local.answer.return_value)


if __name__ == '__main__':
    unittest.main()
