import logging
import re
from urllib.parse import quote

import requests
from django.core.cache import cache
from django.utils.translation import get_language_info
from xblockutils.resources import ResourceLoader

from .brightcove_player import get_brightcove_video_detail

loader = ResourceLoader(__name__)

TRANSCRIPTS_API = "https://api.3playmedia.com/files/{video_id}/transcripts"
TRANSCRIPT_CONTENT_API = "https://api.3playmedia.com/files/{video_id}/transcript.html"
LANGUAGE_API = "https://api.3playmedia.com/caption_imports/available_languages"

MINUTE = (60 * 1)
HOUR = (60 * MINUTE)

TRANSCRIPTS_CACHE_EXPIRY = 1 * HOUR
LANGUAGE_LIST_CACHE_EXPIRY = 24 * HOUR

RTL_LANGUAGES = ['Arabic']

# Video and transcript ids sent by the browser to load_transcript must match this before they reach 3Play.
THREEPLAY_ID_RE = re.compile(r'^[A-Za-z0-9_-]+$')
THREEPLAY_TIMEOUT = (3, 5)  # (connect, read) seconds, for every 3Play request

# Enable transcript download
TRANSCRIPT_DOWNLOAD_OPTION = False

logger = logging.getLogger(__name__)


class Transcript:
    """
    Represents 3play transcript which appears below video
    """
    download_transcript_button = TRANSCRIPT_DOWNLOAD_OPTION

    def __init__(
        self, threeplay_api_key, content_id, user_lang,
        bcove_policy, bcove_account, video_type
    ):
        self.video_id = content_id
        self.bcove_account_id = bcove_account
        self.bcove_policy_key = bcove_policy
        self.threeplay_api_key = threeplay_api_key

        self.transcripts = self._get_transcripts(self.video_id, video_type)

        for transcript in self.transcripts:
            lang_details = self.get_language_details(transcript.get('language_id'))
            lang_name = lang_details.get('name', 'English')
            lang_code = lang_details.get('code', 'en')
            localized_name = self.get_localized_name(lang_name, lang_code)

            transcript.update({
                'language': lang_name,
                'lang_code': lang_code,
                'localized_name': localized_name,
                'selected': user_lang in (lang_code, lang_name),
                'dir': 'rtl' if lang_name in RTL_LANGUAGES else 'ltr',
            })

    def _get_transcripts(self, video_id, video_type):
        from .ooyala_player import VideoType

        api_endpoint = TRANSCRIPTS_API.format(video_id=quote(str(self.video_id), safe=''))
        params = {'apikey': self.threeplay_api_key, 'usevideoid': 1}
        cache_key = '{}_3play_transcripts'.format(video_id)
        transcripts = cache.get(cache_key)

        if transcripts is None:
            try:
                transcripts = requests.get(api_endpoint, params=params, timeout=THREEPLAY_TIMEOUT).json()
            except Exception as e:
                # Only the type: requests' error messages contain the URL, query string (apikey) included.
                logger.error('Failed to load 3Play transcripts for video {}. Error {}'.format(
                    video_id, type(e).__name__
                ))
                transcripts = []
            else:
                if type(transcripts) == dict and 'iserror' in transcripts:
                    transcripts = []
                    if video_type == VideoType.BRIGHTCOVE:
                        # this might be a migrated video with 3play link detached
                        # get corresponding reference id and try re-fetching
                        video_data = get_brightcove_video_detail(
                            self.video_id, self.bcove_policy_key, self.bcove_account_id
                        )
                        if isinstance(video_data, dict) and video_data.get('reference_id'):
                            return self._get_transcripts(
                                video_id=video_data.get('reference_id'),
                                video_type=VideoType.OOYALA,
                            )
                else:
                    cache.set(cache_key, transcripts, TRANSCRIPTS_CACHE_EXPIRY)

        return transcripts

    def listed_transcript_ids(self):
        """
        Return the ids (as strings) of the transcripts in this video's 3Play listing, the ones the player offers.
        """
        if not isinstance(self.transcripts, list):
            return set()
        return {str(t.get('id')) for t in self.transcripts if isinstance(t, dict) and t.get('id') is not None}

    def get_language_details(self, lang_id=None):
        """
        Fetch the language details against language id from available languages
        """
        cache_key = '3play_lang_details'
        lang_details = cache.get(cache_key)

        if lang_details is None:
            try:
                response = requests.get(
                    LANGUAGE_API, params={'apikey': self.threeplay_api_key}, timeout=THREEPLAY_TIMEOUT
                ).json()
            except Exception as e:
                logger.error('Failed to load 3Play languages list. Error {}'.format(type(e).__name__))
                lang_details = {}
            else:
                lang_details = {
                    d.get('language_id'): {'name': d.get('full_name'), 'code': d.get('brightcove_code')}
                    for d in response
                }
                cache.set(cache_key, lang_details, LANGUAGE_LIST_CACHE_EXPIRY)

        if lang_id:
            return lang_details.get(lang_id, {})
        else:
            return lang_details

    @staticmethod
    def get_localized_name(lang_name, lang_code):
        try:
            lang_info = get_language_info(lang_code)
            localized_name = lang_info.get('name_local')
        except KeyError:
            localized_name = lang_name
        return localized_name

    @staticmethod
    def get_transcript_by_threeplay_id(api_key, threeplay_id, video_id):
        """
        Return the HTML of 3Play transcript ``threeplay_id`` of ``video_id``, or '' if it can't be loaded.

        Never raises: ids that don't match THREEPLAY_ID_RE are not sent, and a network error, timeout or
        non-2xx response is logged (transcript id and error type only, never the URL with the API key).
        """
        threeplay_id = clean_threeplay_id(threeplay_id)
        video_id = clean_threeplay_id(video_id)
        if threeplay_id is None or video_id is None:
            logger.warning('Not loading 3Play transcript: invalid transcript or video id')
            return ''

        api_endpoint = TRANSCRIPT_CONTENT_API.format(video_id=quote(video_id, safe=''))
        params = {'apikey': api_key, 'usevideoid': 1, 'threeplay_transcript_id': threeplay_id}

        try:
            response = requests.get(api_endpoint, params=params, timeout=THREEPLAY_TIMEOUT)
            response.raise_for_status()
            return response.content.decode("utf-8")
        except (requests.RequestException, UnicodeDecodeError) as e:
            logger.error('Failed to load transcript content for transcript {}. Error {}'.format(
                threeplay_id, type(e).__name__
            ))
        return ''

    def render(self, i18n_service=None):
        """
        Render in interactive transcript
        """
        return loader.render_django_template(
            'templates/html/3play_transcript.html', {
                'self': self
            },
            i18n_service=i18n_service
        )


def clean_threeplay_id(value):
    """
    Return ``value`` as a string if it is a valid 3Play/video id (ints allowed, the JS may send numbers), else None.
    """
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    value = str(value)
    return value if THREEPLAY_ID_RE.fullmatch(value) else None
