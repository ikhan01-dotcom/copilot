import unittest
from answer_layout import numbered_answer
from practice_bank import ROWS


class LayoutTests(unittest.TestCase):
    def test_bank_preserves_content(self):
        for row in ROWS:
            for key in ('answer','answer_hinglish'):
                original = row[key]
                lines = numbered_answer(original).splitlines()
                self.assertEqual(' '.join(line.split('. ',1)[1] for line in lines), original)
                self.assertGreaterEqual(len(lines), 2, row['title'])

    def test_languages_and_decimals(self):
        self.assertEqual(numbered_answer('English: Check 3.3 V. Check SDA.\n\nHinglish: Rail dekho. SDA dekho.'),
                         'English:\n1. Check 3.3 V.\n2. Check SDA.\n\nHinglish:\n1. Rail dekho.\n2. SDA dekho.')

    def test_stream_and_lists(self):
        self.assertEqual(numbered_answer('Check power. Verify the'), '1. Check power.\n2. Verify the')
        self.assertEqual(numbered_answer('1. Check power.\n- Verify SDA.'),'1. Check power.\n2. Verify SDA.')
        self.assertEqual(numbered_answer('⏳ Generating...'),'⏳ Generating...')
