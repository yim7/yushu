from __future__ import annotations

import unittest

from yushu.term_matching import contains_source_term


class TermMatchingTests(unittest.TestCase):
    def test_pure_acronym_matches_an_english_plural_suffix(self) -> None:
        self.assertTrue(contains_source_term("Several RAIDs are available.", "RAID"))
        self.assertFalse(contains_source_term("A RAIDER process runs.", "RAID"))

    def test_regular_term_still_requires_the_same_word_form(self) -> None:
        self.assertFalse(contains_source_term("Complexities differ.", "complexity"))


if __name__ == "__main__":
    unittest.main()
