"""Tests for the deterministic Masterchef scoring helpers (no network, no DB)."""

from __future__ import annotations

import unittest

from masterchef.scoring import decide, normalize_name, score_selection


TRUE_INGREDIENTS = [
    {"name": "Patlıcan", "aliases": ["patlican", "aubergine", "eggplant"]},
    {"name": "Kıyma", "aliases": ["kiyma", "minced meat"]},
    {"name": "Soğan"},
    {"name": "Domates"},
    {"name": "Biber"},
    {"name": "Sarımsak"},
]


class NormalizeNameTests(unittest.TestCase):
    def test_turkish_case_and_diacritics(self):
        self.assertEqual(normalize_name("Patlıcan"), "patlican")
        self.assertEqual(normalize_name("PATLICAN"), "patlican")
        self.assertEqual(normalize_name("İSTANBUL"), "istanbul")
        self.assertEqual(normalize_name("Şiş Kebap"), "sis kebap")
        self.assertEqual(normalize_name("Çiğ Köfte"), "cig kofte")
        self.assertEqual(normalize_name("Kırmızı Biber"), "kirmizi biber")
        self.assertEqual(normalize_name("Üzüm"), "uzum")
        self.assertEqual(normalize_name("Ölçü"), "olcu")

    def test_punctuation_and_whitespace(self):
        self.assertEqual(normalize_name("  Patlıcan,  "), "patlican")
        self.assertEqual(normalize_name("Şiş!  Kebap?"), "sis kebap")
        self.assertEqual(normalize_name("Çiğ   Köfte"), "cig kofte")
        self.assertEqual(normalize_name("zeytinyağı - limon"), "zeytinyagi limon")
        self.assertEqual(normalize_name(""), "")
        self.assertEqual(normalize_name("   "), "")
        self.assertEqual(normalize_name(None), "")


class ScoreSelectionTests(unittest.TestCase):
    def test_all_correct(self):
        selected = ["Patlıcan", "Kıyma", "Soğan", "Domates", "Biber", "Sarımsak"]
        result = score_selection(TRUE_INGREDIENTS, selected)
        self.assertEqual(result["correct_count"], 6)
        self.assertEqual(result["wrong_count"], 0)
        self.assertEqual(result["missed_count"], 0)
        self.assertEqual(result["score"], 100)
        self.assertEqual(result["wrong"], [])
        self.assertEqual(result["missed"], [])
        self.assertCountEqual(result["correct"], selected)

    def test_wrong_picks_are_penalised(self):
        selected = ["Patlıcan", "Kıyma", "Soğan", "Domates", "Kabak", "Havuç"]
        result = score_selection(TRUE_INGREDIENTS, selected)
        self.assertEqual(result["correct_count"], 4)
        self.assertEqual(result["wrong_count"], 2)
        self.assertEqual(result["missed_count"], 2)
        self.assertEqual(result["score"], 57)  # round(400/6) - 10
        self.assertCountEqual(result["wrong"], ["Kabak", "Havuç"])
        self.assertCountEqual(result["missed"], ["Biber", "Sarımsak"])

    def test_aliases_match(self):
        selected = ["aubergine", "KİYMA", "sogan", "DOMATES", "biber", "sarimsak"]
        result = score_selection(TRUE_INGREDIENTS, selected)
        self.assertEqual(result["correct_count"], 6)
        self.assertEqual(result["wrong_count"], 0)
        self.assertEqual(result["score"], 100)
        self.assertCountEqual(
            result["correct"],
            ["Patlıcan", "Kıyma", "Soğan", "Domates", "Biber", "Sarımsak"],
        )

    def test_empty_truth_scores_zero(self):
        result = score_selection([], ["Patlıcan"])
        self.assertEqual(result["score"], 0)
        self.assertEqual(result["correct_count"], 0)
        self.assertEqual(result["missed_count"], 0)
        self.assertEqual(result["wrong_count"], 1)

    def test_score_is_clamped_to_zero(self):
        result = score_selection(TRUE_INGREDIENTS, ["Kabak", "Havuç", "Bezelye"])
        self.assertEqual(result["score"], 0)
        self.assertEqual(result["wrong_count"], 3)

    def test_missed_when_nothing_selected(self):
        result = score_selection(TRUE_INGREDIENTS, [])
        self.assertEqual(result["correct_count"], 0)
        self.assertEqual(result["missed_count"], 6)
        self.assertEqual(result["score"], 0)


class DecideTests(unittest.TestCase):
    def _scores(self, **kwargs):
        base = {
            "A": {"correct_count": 4, "wrong_count": 1, "submitted_ms": 1000},
            "B": {"correct_count": 4, "wrong_count": 1, "submitted_ms": 1000},
        }
        for key, values in kwargs.items():
            base[key].update(values)
        return base

    def test_more_correct_wins(self):
        result = decide(
            {
                "A": {"correct_count": 5, "wrong_count": 3, "submitted_ms": 500},
                "B": {"correct_count": 4, "wrong_count": 0, "submitted_ms": 100},
            }
        )
        self.assertEqual(result["winner"], "A")
        self.assertEqual(result["correct_counts"], {"A": 5, "B": 4})
        self.assertTrue(result["reason"])

    def test_fewer_wrong_breaks_correct_tie(self):
        result = decide(
            {
                "A": {"correct_count": 5, "wrong_count": 1, "submitted_ms": 900},
                "B": {"correct_count": 5, "wrong_count": 2, "submitted_ms": 100},
            }
        )
        self.assertEqual(result["winner"], "A")
        self.assertEqual(result["wrong_counts"], {"A": 1, "B": 2})

    def test_speed_breaks_full_tie(self):
        result = decide(
            {
                "A": {"correct_count": 5, "wrong_count": 1, "submitted_ms": 1200},
                "B": {"correct_count": 5, "wrong_count": 1, "submitted_ms": 300},
            }
        )
        self.assertEqual(result["winner"], "B")

    def test_none_submission_sorts_last(self):
        result = decide(
            {
                "A": {"correct_count": 5, "wrong_count": 1, "submitted_ms": None},
                "B": {"correct_count": 5, "wrong_count": 1, "submitted_ms": 5000},
            }
        )
        self.assertEqual(result["winner"], "B")

    def test_complete_tie(self):
        result = decide(self._scores())
        self.assertEqual(result["winner"], "TIE")

    def test_both_unsubmitted_is_a_tie(self):
        result = decide(
            {
                "A": {"correct_count": 3, "wrong_count": 1, "submitted_ms": None},
                "B": {"correct_count": 3, "wrong_count": 1, "submitted_ms": None},
            }
        )
        self.assertEqual(result["winner"], "TIE")

    def test_missing_keys_default_to_zero(self):
        result = decide({"A": {}, "B": {}})
        self.assertEqual(result["winner"], "TIE")
        self.assertEqual(result["correct_counts"], {"A": 0, "B": 0})

    def test_combined_score_decides_before_raw_counts(self):
        # Grabbing every option gets all 6 truths but also all 6 decoys, so the
        # penalised score must lose to a cleaner five-truth selection.
        result = decide(
            {
                "A": {"correct_count": 6, "wrong_count": 6, "score": 70},
                "B": {"correct_count": 5, "wrong_count": 0, "score": 83},
            }
        )
        self.assertEqual(result["winner"], "B")
        self.assertTrue(result["reason"])

    def test_equal_scores_fall_back_to_counts(self):
        result = decide(
            {
                "A": {"correct_count": 6, "wrong_count": 1, "score": 80},
                "B": {"correct_count": 4, "wrong_count": 0, "score": 80},
            }
        )
        self.assertEqual(result["winner"], "A")

    def test_more_than_two_players_highest_score_wins(self):
        result = decide(
            {
                "A": {"correct_count": 6, "wrong_count": 0, "score": 83, "submitted_ms": 900},
                "B": {"correct_count": 6, "wrong_count": 0, "score": 100, "submitted_ms": 500},
                "C": {"correct_count": 2, "wrong_count": 4, "score": 10, "submitted_ms": 100},
            }
        )
        self.assertEqual(result["winner"], "B")
        self.assertEqual(
            result["correct_counts"], {"A": 6, "B": 6, "C": 2}
        )

    def test_more_than_two_players_tie_breaks_among_leaders(self):
        # A and B tie on score; the correct-count stage decides between them.
        result = decide(
            {
                "A": {"correct_count": 5, "wrong_count": 1, "score": 80, "submitted_ms": 100},
                "B": {"correct_count": 6, "wrong_count": 0, "score": 80, "submitted_ms": 900},
                "C": {"correct_count": 6, "wrong_count": 0, "score": 40, "submitted_ms": 50},
            }
        )
        self.assertEqual(result["winner"], "B")

    def test_more_than_two_players_full_tie(self):
        entry = {"correct_count": 3, "wrong_count": 1, "submitted_ms": 1000}
        result = decide({"A": dict(entry), "B": dict(entry), "C": dict(entry)})
        self.assertEqual(result["winner"], "TIE")


if __name__ == "__main__":
    unittest.main()
