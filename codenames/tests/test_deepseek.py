import json
import urllib.error
from unittest import mock

from django.test import SimpleTestCase, override_settings

from codenames import deepseek
from codenames.words import ENGLISH_WORDS


def response_with_words(words):
    return {
        'choices': [{
            'message': {'content': json.dumps({'words': words})},
        }],
    }


EN_WORDS = ENGLISH_WORDS[:25]


class FakeResponse:
    def __init__(self, body):
        self._body = body

    def read(self, _size=-1):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


@override_settings(
    CODENAMES_AI_PROVIDER='deepseek',
    DEEPSEEK_API_KEY='test-key',
    DEEPSEEK_MAX_RETRIES=2,
    DEEPSEEK_TIMEOUT=1,
    NVIDIA_API_KEY='',
)
class DeepSeekGenerationTests(SimpleTestCase):
    @mock.patch('codenames.deepseek.time.sleep')
    @mock.patch('codenames.deepseek._post_json')
    def test_successful_generation(self, post_json, sleep):
        post_json.return_value = response_with_words(EN_WORDS)
        words, source = deepseek.generate_words('en')
        self.assertEqual(words, EN_WORDS)
        self.assertEqual(source, 'deepseek')
        post_json.assert_called_once()
        payload = post_json.call_args.args[1]
        self.assertEqual(payload['thinking'], {'type': 'disabled'})
        self.assertGreaterEqual(payload['max_tokens'], 1000)
        self.assertEqual(
            post_json.call_args.args[0],
            'https://api.deepseek.com/chat/completions',
        )
        self.assertEqual(post_json.call_args.args[3], 'test-key')

    @mock.patch('codenames.deepseek.time.sleep')
    @mock.patch('codenames.deepseek._post_json')
    def test_malformed_response_is_retried(self, post_json, sleep):
        post_json.side_effect = [
            {'choices': [{'message': {'content': '{"words": ["only one"]}'}}]},
            response_with_words(EN_WORDS),
        ]
        words, source = deepseek.generate_words('en')
        self.assertEqual(len(words), 25)
        self.assertEqual(source, 'deepseek')
        self.assertEqual(post_json.call_count, 2)

    @mock.patch('codenames.deepseek.time.sleep')
    @mock.patch('codenames.deepseek._post_json')
    def test_timeout_uses_fallback_after_bounded_retries(self, post_json, sleep):
        post_json.side_effect = TimeoutError('slow')
        words, source = deepseek.generate_words('en')
        self.assertEqual(source, 'fallback')
        self.assertEqual(len(words), 25)
        self.assertEqual(post_json.call_count, 3)

    @mock.patch('codenames.deepseek.time.sleep')
    @mock.patch('codenames.deepseek._post_json')
    def test_truncated_response_is_retried_then_falls_back(self, post_json, sleep):
        post_json.return_value = {
            'choices': [{
                'message': {'content': ''},
                'finish_reason': 'length',
            }],
        }
        words, source = deepseek.generate_words('en')
        self.assertEqual(source, 'fallback')
        self.assertEqual(len(words), 25)
        self.assertEqual(post_json.call_count, 3)

    @mock.patch('codenames.deepseek.time.sleep')
    @mock.patch('codenames.deepseek._post_json')
    def test_auth_error_does_not_retry(self, post_json, sleep):
        post_json.side_effect = urllib.error.HTTPError(
            'https://api.deepseek.com/chat/completions',
            401, 'Unauthorized', None, None,
        )
        words, source = deepseek.generate_words('tr')
        self.assertEqual(source, 'fallback')
        self.assertEqual(len(words), 25)
        post_json.assert_called_once()

    @override_settings(
        CODENAMES_AI_PROVIDER='auto',
        DEEPSEEK_API_KEY='',
        NVIDIA_API_KEY='',
    )
    def test_missing_key_skips_network(self):
        words, source = deepseek.generate_words('tr')
        self.assertEqual(source, 'fallback')
        self.assertEqual(len(words), 25)

    @override_settings(
        CODENAMES_AI_PROVIDER='auto',
        DEEPSEEK_API_KEY='test-key',
        NVIDIA_API_KEY='nv-key',
        NVIDIA_MODEL='nv-test-model',
        NVIDIA_BASE_URL='https://integrate.api.nvidia.com/v1',
    )
    @mock.patch('codenames.deepseek.time.sleep')
    @mock.patch('codenames.deepseek._post_json')
    def test_auto_prefers_nvidia_when_key_is_configured(self, post_json, sleep):
        post_json.return_value = response_with_words(EN_WORDS)
        words, source = deepseek.generate_words('en')
        self.assertEqual(source, 'nvidia')
        payload = post_json.call_args.args[1]
        self.assertEqual(payload['model'], 'nv-test-model')


@override_settings(
    CODENAMES_AI_PROVIDER='nvidia',
    NVIDIA_API_KEY='nv-test',
    NVIDIA_BASE_URL='https://integrate.api.nvidia.com/v1',
    NVIDIA_MODEL='nvidia/nemotron-3.5-super-vl-120b-a12b',
    NVIDIA_TIMEOUT=1,
    DEEPSEEK_API_KEY='',
    DEEPSEEK_TIMEOUT=1,
    DEEPSEEK_MAX_RETRIES=2,
)
class NvidiaGenerationTests(SimpleTestCase):
    @mock.patch('codenames.deepseek.time.sleep')
    @mock.patch('codenames.deepseek._post_json')
    def test_successful_generation_uses_nvidia_endpoint(self, post_json, sleep):
        post_json.return_value = response_with_words(EN_WORDS)
        words, source = deepseek.generate_words('en')
        self.assertEqual(words, EN_WORDS)
        self.assertEqual(source, 'nvidia')
        post_json.assert_called_once()

        url = post_json.call_args.args[0]
        payload = post_json.call_args.args[1]
        self.assertIn('integrate.api.nvidia.com', url)
        self.assertTrue(url.endswith('/chat/completions'))
        self.assertEqual(
            payload['model'], 'nvidia/nemotron-3.5-super-vl-120b-a12b'
        )
        self.assertEqual(payload['response_format'], {'type': 'json_object'})
        self.assertEqual(payload['thinking'], {'type': 'disabled'})
        self.assertFalse(payload['stream'])
        self.assertGreaterEqual(payload['max_tokens'], 1200)
        self.assertEqual(post_json.call_args.args[3], 'nv-test')

    @mock.patch('codenames.deepseek.urllib.request.urlopen')
    def test_authorization_header_uses_nvidia_key(self, urlopen):
        urlopen.return_value = FakeResponse(
            json.dumps(response_with_words(EN_WORDS)).encode('utf-8')
        )
        words = deepseek._request_once('en')
        self.assertEqual(words, EN_WORDS)
        request = urlopen.call_args.args[0]
        self.assertIn('integrate.api.nvidia.com', request.full_url)
        self.assertEqual(request.get_header('Authorization'), 'Bearer nv-test')

    @mock.patch('codenames.deepseek.time.sleep')
    @mock.patch('codenames.deepseek._post_json')
    def test_reasoning_content_is_used_when_content_is_null(self, post_json, sleep):
        post_json.return_value = {
            'choices': [{
                'message': {
                    'content': None,
                    'reasoning_content': json.dumps({'words': EN_WORDS}),
                },
            }],
        }
        words, source = deepseek.generate_words('en')
        self.assertEqual(words, EN_WORDS)
        self.assertEqual(source, 'nvidia')

    @override_settings(NVIDIA_API_KEY='')
    def test_missing_nvidia_key_skips_network(self):
        with mock.patch('codenames.deepseek._post_json') as post_json:
            words, source = deepseek.generate_words('tr')
        post_json.assert_not_called()
        self.assertEqual(source, 'fallback')
        self.assertEqual(len(words), 25)

    @override_settings(NVIDIA_TIMEOUT=999)
    def test_nvidia_timeout_is_capped_for_start_room(self):
        config = deepseek._config_for('nvidia')
        self.assertEqual(config['timeout'], 20.0)
