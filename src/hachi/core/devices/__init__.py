"""Backends that act on the user's machine: the browser, audio, and notifications.

Code outside this package imports only the names below. The modules inside are
private: ``_browser`` drives a headless browser through Playwright, ``_voice``
transcribes, speaks, and plays audio, and ``_notifier`` sends desktop
notifications and email digests.
"""

from typing import TYPE_CHECKING

from hachi.core._lazy_exports import lazy_exports

if TYPE_CHECKING:
    from hachi.core.devices._browser import BrowserController, BrowserUnavailable
    from hachi.core.devices._notifier import DesktopNotifier, DigestBuffer, EmailNotifier
    from hachi.core.devices._voice import (
        AudioPlayer,
        SpeechToText,
        TextToSpeech,
        VoiceError,
        probe_audio_info,
        summarize_transcript,
    )

_EXPORTS = {
    "BrowserController": "_browser",
    "BrowserUnavailable": "_browser",
    "DesktopNotifier": "_notifier",
    "DigestBuffer": "_notifier",
    "EmailNotifier": "_notifier",
    "AudioPlayer": "_voice",
    "SpeechToText": "_voice",
    "TextToSpeech": "_voice",
    "VoiceError": "_voice",
    "probe_audio_info": "_voice",
    "summarize_transcript": "_voice",
}

__all__ = [
    "AudioPlayer",
    "BrowserController",
    "BrowserUnavailable",
    "DesktopNotifier",
    "DigestBuffer",
    "EmailNotifier",
    "SpeechToText",
    "TextToSpeech",
    "VoiceError",
    "probe_audio_info",
    "summarize_transcript",
]

if not TYPE_CHECKING:
    __getattr__, __dir__ = lazy_exports(__name__, globals(), _EXPORTS)
