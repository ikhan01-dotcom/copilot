import unittest
from unittest.mock import patch
import copilot_overlay as app

class DesktopTest(unittest.TestCase):
    def test_desktop(self):
        with patch.object(app, "APP_TITLE", "Interview Assistant UI Test"), patch.object(app, "load_config", return_value={"active_provider":"auto"}):
            root = app.tk.Tk()
            self.addCleanup(root.destroy)
            ui = app.FriendCopilotOverlay(root)
            root.update()
            hwnd = app.win32gui.FindWindow("TkTopLevel", app.APP_TITLE)
            style = app.win32gui.GetWindowLong(hwnd, app.win32con.GWL_EXSTYLE)
            self.assertTrue(style & app.win32con.WS_EX_TOOLWINDOW)
            self.assertFalse(style & app.win32con.WS_EX_APPWINDOW)
            self.assertFalse(ui.is_listening)
            with patch.object(app.threading, "Thread"):
                ui._toggle_mic()
            stale = []
            ui._post_audio(ui.session, lambda: stale.append(True))
            ui._toggle_hide()
            root.update()
            self.assertFalse(ui.is_listening)
            self.assertEqual(root.state(), "iconic")
            self.assertTrue(app.restore_existing())
            root.update()
            self.assertEqual(root.state(), "normal")
            with patch.object(app.sc, "default_speaker", side_effect=RuntimeError), patch.object(app.sc, "default_microphone") as mic:
                ui.is_listening = True
                ui._audio_loop("Device Audio", ui.session)
                ui._drain_ui_queue()
                mic.assert_not_called()
                self.assertFalse(ui.is_listening)
                self.assertFalse(stale)
            for topic in ui.profile["master_topics"]:
                ui._load_direct_topic(topic)
            self.assertTrue(ui.conversation_phases)
            ui._set_answer_language("Hinglish", persist=False)
            self.assertEqual(ui._get_answer_language(), "Hinglish")
            self.assertEqual(ui.conversation_phases[-1]["answer"], ui.profile["master_topics"][-1]["answer_hinglish"])
            ui._set_answer_language("Both", persist=False)
            self.assertIn("Hinglish:", ui.conversation_phases[-1]["answer"])
            ui._set_answer_language("English", persist=False)
            self.assertEqual(ui.conversation_phases[-1]["answer"], ui.profile["master_topics"][-1]["answer"])

if __name__ == "__main__":
    unittest.main()
