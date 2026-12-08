"""Unit tests for the Master Chef AI helpers (no network)."""

from unittest.mock import patch

from django.core.cache import cache
from django.test import SimpleTestCase, override_settings

from . import ai
from .scoring import normalize_name


def valid_round_payload(dish="Test Köftesi"):
    return {
        "dish": dish,
        "description": "Test için hazırlanmış bir köfte tarifi.",
        "cuisine": "Türk Mutfağı",
        "image_prompt": "Photorealistic Turkish meatballs on a plate, no text.",
        "true_ingredients": [
            {"name": "Kıyma", "aliases": ["Minced Meat"]},
            {"name": "Soğan"},
            {"name": "Ekmek"},
            {"name": "Yumurta"},
            {"name": "Tuz"},
            {"name": "Kimyon"},
        ],
        "decoy_ingredients": [
            "Çikolata",
            "Ananas",
            "Mantar",
            "Bezelye",
            "Tarçın",
            "Limon",
        ],
    }


@override_settings(NVIDIA_API_KEY="")
class FallbackRoundTests(SimpleTestCase):
    def setUp(self):
        cache.clear()

    def test_fallback_round_does_not_repeat_the_previous_dish(self):
        first = ai.fallback_round()
        second = ai.fallback_round()
        self.assertNotEqual(first["dish"], second["dish"])
        self.assertEqual(len(first["true_ingredients"]), ai.TRUE_COUNT)
        self.assertEqual(len(first["decoy_ingredients"]), ai.DECOY_COUNT)


class ContentParsingTests(SimpleTestCase):
    def test_reasoning_content_is_used_when_content_is_null(self):
        body = {
            "choices": [
                {
                    "message": {
                        "content": None,
                        "reasoning_content": '{"words": ["kedi"]}',
                    }
                }
            ]
        }
        self.assertEqual(ai._content(body), '{"words": ["kedi"]}')

    def test_empty_message_raises(self):
        with self.assertRaises(ai.AIError):
            ai._content({"choices": [{"message": {"content": None}}]})


@override_settings(NVIDIA_API_KEY="test-key", NVIDIA_MODEL="test-model")
class GenerateRoundTests(SimpleTestCase):
    def setUp(self):
        cache.clear()

    @patch("masterchef.ai._chat_json")
    def test_generate_round_accepts_a_valid_model_payload(self, chat_json):
        chat_json.return_value = valid_round_payload()
        result = ai.generate_round()
        self.assertEqual(result["dish"], "Test Köftesi")
        self.assertEqual(
            [normalize_name(item["name"]) for item in result["true_ingredients"]],
            [
                normalize_name(item["name"])
                for item in valid_round_payload()["true_ingredients"]
            ],
        )
        chat_json.assert_called_once()
        self.assertEqual(chat_json.call_args.args[1], "test-model")

    @patch("masterchef.ai._chat_json")
    def test_previous_dish_is_not_repeated(self, chat_json):
        cache.set(ai._LAST_DISH_CACHE_KEY, "Test Köftesi")
        chat_json.side_effect = [
            valid_round_payload("Test Köftesi"),
            valid_round_payload("Test Mantısı"),
        ]
        result = ai.generate_round()
        self.assertEqual(result["dish"], "Test Mantısı")
        self.assertEqual(chat_json.call_count, 2)

    @patch("masterchef.ai._chat_json")
    def test_invalid_payload_is_retried_then_falls_back(self, chat_json):
        chat_json.return_value = {"dish": "Eksik"}
        result = ai.generate_round()
        self.assertIn(result["dish"], {dish["dish"] for dish in ai._FALLBACK_DISHES})
        self.assertEqual(chat_json.call_count, ai._MAX_RETRIES + 1)
