import unittest
from unittest.mock import Mock, patch
import copilot_overlay as app


class LanguageTest(unittest.TestCase):
    def test_answer_language(self):
        ui = object.__new__(app.FriendCopilotOverlay)
        ui.profile = app.load_profile()
        ui._post_ui = lambda fn: fn()
        ui._update_phase_answer = Mock()
        english = "I chose electronics because I enjoy working with sensors."
        hindi = "\u092e\u0948\u0902\u0928\u0947 ECE \u091a\u0941\u0928\u093e"
        for provider, question, original in [
            ("gemini", "\u0906\u092a\u0928\u0947 ECE \u0915\u094d\u092f\u094b\u0902 \u091a\u0941\u0928\u093e?", hindi),
            ("openrouter", "Aapne ECE kyun choose kiya?", "Maine ECE choose kiya kyunki mujhe sensors pasand hain."),
        ]:
            ui.config = {"active_provider":provider, provider+"_api_key":"mock"}
            with patch.object(app, "call_"+provider, side_effect=[original, english]) as api:
                ui._fetch_answer(1,question,"ECE")
                self.assertEqual(api.call_count,2)
                self.assertIn(app.ANSWER_LANGUAGE,api.call_args.args[2])
                self.assertIn(question,app._build_question_prompt(question))
                self.assertEqual(ui._update_phase_answer.call_args.args[2],english)
            with patch.object(app, "call_"+provider, return_value=original):
                ui._fetch_answer(2,question,"ECE")
                self.assertIn("English answer unavailable",ui._update_phase_answer.call_args.args[2])

    def test_saved_topics(self):
        ui = object.__new__(app.FriendCopilotOverlay)
        ui.conversation_phases = []
        ui._display_phase = Mock()
        ui._set_status = Mock()
        for topic in app.load_profile()["master_topics"]:
            ui._load_direct_topic(topic)
            self.assertEqual(ui._display_phase.call_args.args[2],topic["answer"])
            self.assertFalse(app._needs_english_retry(topic["answer"]))

    def test_hinglish_live_answers(self):
        ui = object.__new__(app.FriendCopilotOverlay)
        ui.profile = app.load_profile()
        ui._post_ui = lambda fn: fn()
        ui._update_phase_answer = Mock()
        hinglish = "Maine ECE choose kiya kyunki mujhe embedded systems aur sensors par kaam karna pasand hai."
        devanagari = "\u092e\u0948\u0902\u0928\u0947 ECE \u091a\u0941\u0928\u093e \u0915\u094d\u092f\u094b\u0902\u0915\u093f \u092e\u0941\u091d\u0947 \u0938\u0947\u0902\u0938\u0930 \u092a\u0938\u0902\u0926 \u0939\u0948\u0902\u0964"
        pure_english = "I chose electronics engineering because I enjoy working with microcontrollers and sensor interfaces in projects."
        for provider, bad_reply in [("gemini", devanagari), ("openrouter", pure_english)]:
            ui.config = {"active_provider": provider, provider + "_api_key": "mock", "answer_language": "Hinglish"}
            with patch.object(app, "call_" + provider, side_effect=[bad_reply, hinglish]) as api:
                ui._fetch_answer(1, "Why did you choose ECE?", "ECE")
                self.assertEqual(api.call_count, 2)
                self.assertIn(app.ANSWER_LANGUAGE_HINGLISH, api.call_args.args[2])
                self.assertIn(app.ANSWER_LANGUAGE_HINGLISH, app._build_question_prompt("Why ECE?", lang="Hinglish"))
                self.assertEqual(ui._update_phase_answer.call_args.args[2], hinglish)
            with patch.object(app, "call_" + provider, return_value=bad_reply):
                ui._fetch_answer(2, "Why did you choose ECE?", "ECE")
                self.assertIn("Hinglish answer unavailable", ui._update_phase_answer.call_args.args[2])

    def test_saved_topics_hinglish_and_both(self):
        ui = object.__new__(app.FriendCopilotOverlay)
        ui.profile = app.load_profile()
        ui.conversation_phases = []
        ui._display_phase = Mock()
        ui._set_status = Mock()

        ui.config = {"answer_language": "Hinglish"}
        for topic in ui.profile["master_topics"]:
            ui._load_direct_topic(topic)
            self.assertEqual(ui._display_phase.call_args.args[2], topic["answer_hinglish"])
            self.assertFalse(app._needs_hinglish_retry(topic["answer_hinglish"]), msg=topic["id"])

        title, matched = ui._match_intent("Apne baare mein batao")
        self.assertIsNotNone(title)
        self.assertEqual(matched, ui.profile["master_topics"][0]["answer_hinglish"])

        ui.config = {"answer_language": "Both"}
        topic0 = ui.profile["master_topics"][0]
        ui._load_direct_topic(topic0)
        both_ans = ui._display_phase.call_args.args[2]
        self.assertIn("English:", both_ans)
        self.assertIn("Hinglish:", both_ans)
        self.assertIn(topic0["answer"], both_ans)
        self.assertIn(topic0["answer_hinglish"], both_ans)
        self.assertFalse(app._needs_language_retry(both_ans, "Both"))
