import unittest

from format_label import format_label


class FormatLabelTests(unittest.TestCase):
    def test_prefix(self):
        self.assertTrue(format_label("apple").startswith("Label: "))

    def test_empty(self):
        self.assertEqual(format_label(""), "Label: ")
