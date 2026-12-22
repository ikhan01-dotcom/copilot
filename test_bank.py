import unittest
from unittest.mock import Mock, patch
import copilot_overlay as app
from practice_bank import ROWS, lookup, DIRECT, PATTERNS


class BankTests(unittest.TestCase):
    def setUp(self):
        ui = self.ui = object.__new__(app.FriendCopilotOverlay)
        ui.profile = app.load_profile()
        ui.config = {'answer_language':'English'}
        ui._next_phase_id = 1
        ui.conversation_phases = []
        ui._answer_cache = {}
        ui._set_status = ui._render_phases = Mock()
        ui.q_label = Mock()
        ui.points_label = Mock()

    def test_bank_routes(self):
        self.assertGreaterEqual(len(ROWS),100)
        self.assertGreaterEqual(len(DIRECT),400)
        self.assertTrue(all(len(v)==1 for v in PATTERNS.values()))
        for entry in ROWS:
            for alias in entry['aliases']:
                self.assertIs(lookup(alias),entry)
                self.assertTrue(self.ui._instant_voice_question(alias))
                self.assertIs(lookup(app._normalize_tech_transcript(alias)),entry,alias)
            for lang in app.ANSWER_LANGUAGES:
                self.ui.config['answer_language'] = lang
                title,answer = self.ui._match_intent(entry['title'])
                self.assertEqual(title,entry['title'])
                self.assertEqual(answer,app._format_topic_answer(entry,lang))
                self.assertEqual(app.recall_points(answer,[]),entry['cues'])
                self.assertEqual(len(entry['cues']),3)

    def test_no_generation_for_full_question(self):
        with patch.object(app.threading,'Thread') as worker:
            for entry in ROWS:
                self.ui._on_phrase_transcribed(entry['title'])
                self.assertEqual(self.ui.last_answer,entry['answer'])
            worker.assert_not_called()

    def test_unseen_paraphrases(self):
        for prompt,alias in [
            ('Could you please explain the difference between SPI and I²C in simple words?', 'spi vs i2c'),
            ('Can you briefly explain priority inversion?', 'priority inversion'),
            ('Please describe the function of an OBC in a satellite.', 'obc'),
            ('Could you compare a mutex with a semaphore?', 'mutex vs semaphore'),
            ('What do you mean by clock stretching?', 'clock stretching'),
            ('Please explain how does CAN arbitration work?', 'can bus arbitration'),
            ('Priority inversion kya hota hai?', 'priority inversion'),
            ('I2C aur SPI mein kya antar hai?', 'i2c vs spi'),
            ('How can I troubleshoot a boot loop?', 'boot loop'),
        ]:
            self.assertIsNotNone(lookup(prompt),prompt)
            self.assertIs(lookup(prompt),lookup(alias),prompt)

    def test_related_reference_only(self):
        question = "How would you debug an I2C sensor that is not responding after sleep?"
        self.assertIsNone(lookup(question))
        self.assertIn("seven-bit address", app.related_context(question))
        self.assertFalse(app.related_context("What is your favorite book?"))

    def test_unknown_details(self):
        for prompt in ['Calculate the resolution of a 10 bit ADC at 5 V',
                       'What if SCL and SDA are both stuck low?',
                       'How would you test SPI and debug I2C?',
                       'How do you handle two simultaneous faults in the OBC?',
                       'What is the difference between I2C and SPI under radiation?',
                       'Why is the I2C bus stuck after a power cycle?',
                       'How to size an eclipse battery for 80 watts for 90 minutes?',
                       'How would you calibrate an optical sensor for a new pollutant?']:
            self.assertFalse(self.ui._instant_voice_question(prompt))
            self.assertEqual(self.ui._match_intent(prompt),(None,None),prompt)

if __name__=='__main__':
    unittest.main()
