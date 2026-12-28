"""Regression tests for the 3Play and Brightcove fetches: ids, timeouts and no API key in logs."""
import json
import unittest

import mock
import requests
from webob import Request
from xblock.field_data import DictFieldData
from xblock.fields import ScopeIds

from ooyala_player.brightcove_player import BRIGHTCOVE_TIMEOUT, get_brightcove_video_detail
from ooyala_player.ooyala_player import OoyalaPlayerBlock
from ooyala_player.transcript import THREEPLAY_TIMEOUT, Transcript

from .utils import MockRuntime

TRANSCRIPT_URL = 'https://api.3playmedia.com/files/{}/transcript.html'


def threeplay_response(status_code=200, content=b'<p>Hello</p>'):
    response = requests.Response()
    response.status_code = status_code
    response._content = content  # pylint: disable=protected-access
    return response


@mock.patch('ooyala_player.transcript.requests.get')
class GetTranscriptByThreeplayIdTest(unittest.TestCase):

    def test_ids_go_in_encoded_params_over_https_with_timeout(self, get):
        get.return_value = threeplay_response()

        content = Transcript.get_transcript_by_threeplay_id('the-key', 12345, 'ref_Video-1')

        self.assertEqual(content, '<p>Hello</p>')
        get.assert_called_once_with(
            TRANSCRIPT_URL.format('ref_Video-1'),
            params={'apikey': 'the-key', 'usevideoid': 1, 'threeplay_transcript_id': '12345'},
            timeout=THREEPLAY_TIMEOUT,
        )

    def test_invalid_ids_are_never_sent(self, get):
        bad_ids = [
            None, '', True, 1.5, {'a': 1}, '1&apikey=other', '../../files', '1?x=1', '1/2', '1 2', '1#x',
            '1\n', 'http://169.254.169.254',
        ]
        for bad_id in bad_ids:
            with self.subTest(bad_id=bad_id):
                self.assertEqual(Transcript.get_transcript_by_threeplay_id('key', bad_id, 'video1'), '')
                self.assertEqual(Transcript.get_transcript_by_threeplay_id('key', '123', bad_id), '')
        get.assert_not_called()

    def test_request_errors_return_empty_and_log_no_url(self, get):
        get.side_effect = requests.ConnectionError('failed for url: https://api.3playmedia.com/?apikey=the-key')

        with mock.patch('ooyala_player.transcript.logger') as logger:
            self.assertEqual(Transcript.get_transcript_by_threeplay_id('the-key', '123', 'video1'), '')

        logged = str(logger.error.call_args)
        self.assertIn('ConnectionError', logged)
        self.assertNotIn('the-key', logged)

    def test_error_status_returns_empty(self, get):
        get.return_value = threeplay_response(status_code=404, content=b'{"iserror": true}')
        self.assertEqual(Transcript.get_transcript_by_threeplay_id('key', '123', 'video1'), '')

    def test_undecodable_body_returns_empty(self, get):
        get.return_value = threeplay_response(content=b'\xff\xfe\xfa')
        self.assertEqual(Transcript.get_transcript_by_threeplay_id('key', '123', 'video1'), '')


@mock.patch('ooyala_player.transcript.cache')
@mock.patch('ooyala_player.transcript.requests.get')
class RenderPathFetchTest(unittest.TestCase):
    """The transcript list and language fetches run on every student_view render."""

    def make_transcript(self):
        return Transcript('the-key', 'video1', 'en', 'policy', 'account', 'ooyala')

    def test_key_goes_in_params_with_timeout(self, get, cache):
        cache.get.return_value = None
        languages = [{'language_id': 1, 'full_name': 'English', 'brightcove_code': 'en'}]
        get.return_value.json.side_effect = [[{'language_id': 1}], languages]

        self.make_transcript()

        self.assertEqual(get.call_args_list, [
            mock.call(
                'https://api.3playmedia.com/files/video1/transcripts',
                params={'apikey': 'the-key', 'usevideoid': 1}, timeout=THREEPLAY_TIMEOUT,
            ),
            mock.call(
                'https://api.3playmedia.com/caption_imports/available_languages',
                params={'apikey': 'the-key'}, timeout=THREEPLAY_TIMEOUT,
            ),
        ])

    def test_request_errors_log_no_key(self, get, cache):
        cache.get.side_effect = [None, None]
        get.side_effect = requests.ConnectionError('failed for url: /files/video1/transcripts?apikey=the-key')

        with mock.patch('ooyala_player.transcript.logger') as logger:
            transcript = self.make_transcript()
            self.assertEqual(transcript.transcripts, [])
            transcript.get_language_details()

        self.assertEqual(logger.error.call_count, 2)
        logged = str(logger.error.call_args_list)
        self.assertIn('ConnectionError', logged)
        self.assertNotIn('the-key', logged)


@mock.patch('ooyala_player.brightcove_player.urllib.request.urlopen')
class BrightcoveDetailTest(unittest.TestCase):

    def test_urlopen_has_timeout(self, urlopen):
        urlopen.return_value.read.return_value = b'{"reference_id": "ref1"}'

        self.assertEqual(get_brightcove_video_detail('123', 'policy', 'account'), {'reference_id': 'ref1'})
        self.assertEqual(urlopen.call_args[1]['timeout'], BRIGHTCOVE_TIMEOUT)


class LoadTranscriptHandlerTest(unittest.TestCase):

    def setUp(self):
        self.block = OoyalaPlayerBlock(
            MockRuntime(), DictFieldData({'api_key_3play': 'the-key'}),
            ScopeIds('user', 'ooyala-player', 'def_id', 'usage_id'),
        )

    def call_handler(self, payload):
        request = Request.blank('/', method='POST', body=json.dumps(payload).encode('utf-8'))
        response = self.block.handle('load_transcript', request)
        return json.loads(response.body.decode('utf-8'))

    @mock.patch('ooyala_player.transcript.requests.get')
    def test_injected_video_id_is_refused(self, get):
        result = self.call_handler({'threeplay_id': 1, 'video_id': '1/transcripts?apikey=x&'})

        self.assertEqual(result, {'content': ''})
        get.assert_not_called()

    @mock.patch('ooyala_player.transcript.requests.get')
    def test_valid_ids_return_content(self, get):
        get.return_value = threeplay_response()

        result = self.call_handler({'threeplay_id': 1, 'video_id': 'video1'})

        self.assertEqual(result, {'content': '<p>Hello</p>'})
        self.assertEqual(get.call_args[1]['timeout'], THREEPLAY_TIMEOUT)
