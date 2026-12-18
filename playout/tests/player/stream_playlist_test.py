from unittest import mock

import pytest
import requests

from libretime_playout.player.stream_playlist import clear_cache, resolve_stream_url

BASE = "http://pcast.example"


@pytest.fixture(autouse=True)
def _fresh_cache():
    clear_cache()


def _mock(requests_mock, url, body, content_type="audio/x-mpegurl"):
    kwargs = {"body": body} if isinstance(body, bytes) else {"text": body}
    return requests_mock.get(url, headers={"Content-Type": content_type}, **kwargs)


def test_plain_m3u_resolves_first_entry(requests_mock):
    _mock(requests_mock, f"{BASE}/x.m3u", "#EXTM3U\nhttp://cdn.example/live.mp3\n")
    assert resolve_stream_url(f"{BASE}/x.m3u") == "http://cdn.example/live.mp3"


def test_m3u_skips_comments_and_blanks(requests_mock):
    _mock(requests_mock, f"{BASE}/x.m3u", "#EXTM3U\n# a note\n\nhttp://cdn/live.ogg\n")
    assert resolve_stream_url(f"{BASE}/x.m3u") == "http://cdn/live.ogg"


def test_relative_entries_join_playlist_url(requests_mock):
    _mock(requests_mock, f"{BASE}/lists/x.m3u", "/live.mp3\n")
    assert resolve_stream_url(f"{BASE}/lists/x.m3u") == f"{BASE}/live.mp3"


def test_pls_takes_file1(requests_mock):
    _mock(
        requests_mock,
        f"{BASE}/x.pls",
        "[playlist]\nNumberOfEntries=2\nFile2=http://b.example/2.mp3\n"
        "File1=http://a.example/1.mp3\n",
        content_type="audio/x-scpls",
    )
    assert resolve_stream_url(f"{BASE}/x.pls") == "http://a.example/1.mp3"


def test_xspf_first_location(requests_mock):
    _mock(
        requests_mock,
        f"{BASE}/x.xspf",
        '<?xml version="1.0"?><playlist version="1" xmlns="http://xspf.org/ns/0/">'
        "<trackList><track><location>http://s.example/aac</location></track>"
        "</trackList></playlist>",
        content_type="application/xspf+xml",
    )
    assert resolve_stream_url(f"{BASE}/x.xspf") == "http://s.example/aac"


def test_variant_m3u8_resolves_first_variant(requests_mock):
    _mock(
        requests_mock,
        f"{BASE}/v.m3u8",
        "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=64000\nhttp://cdn/low.m3u8\n",
    )
    assert resolve_stream_url(f"{BASE}/v.m3u8") == "http://cdn/low.m3u8"


def test_media_m3u8_passes_through(requests_mock):
    # segment playlists cannot be relayed as live; keep today's behavior
    _mock(requests_mock, f"{BASE}/seg.m3u8", "#EXTM3U\n#EXTINF:4,\nseg1.ts\n")
    assert resolve_stream_url(f"{BASE}/seg.m3u8") == f"{BASE}/seg.m3u8"


def test_audio_body_at_playlist_url_passes_through(requests_mock):
    # the #2938 "it worked before" case: server streams audio on the .m3u
    # path - never break a working station
    _mock(
        requests_mock,
        f"{BASE}/ok.m3u",
        b"\xff\xf3\x18\xc4garbage-not-text",
        content_type="audio/mpeg",
    )
    assert resolve_stream_url(f"{BASE}/ok.m3u") == f"{BASE}/ok.m3u"


def test_direct_urls_are_not_fetched(requests_mock):
    m = requests_mock.get(f"{BASE}/live.mp3", status_code=500)
    assert resolve_stream_url(f"{BASE}/live.mp3") == f"{BASE}/live.mp3"
    assert m.call_count == 0


def test_network_failure_passes_through(requests_mock):
    requests_mock.get(f"{BASE}/x.m3u", exc=requests.ConnectionError)
    assert resolve_stream_url(f"{BASE}/x.m3u") == f"{BASE}/x.m3u"


def test_nested_playlist_resolves_once(requests_mock):
    _mock(requests_mock, f"{BASE}/a.m3u", f"{BASE}/b.m3u\n")
    _mock(requests_mock, f"{BASE}/b.m3u", "http://cdn/final.mp3\n")
    assert resolve_stream_url(f"{BASE}/a.m3u") == "http://cdn/final.mp3"


def test_result_is_cached_within_ttl(requests_mock):
    m = _mock(requests_mock, f"{BASE}/x.m3u", "http://cdn/live.mp3\n")
    assert resolve_stream_url(f"{BASE}/x.m3u") == "http://cdn/live.mp3"
    assert resolve_stream_url(f"{BASE}/x.m3u") == "http://cdn/live.mp3"
    assert m.call_count == 1


def test_failure_falls_back_to_last_good(requests_mock):
    _mock(requests_mock, f"{BASE}/x.m3u", "http://cdn/live.mp3\n")
    assert resolve_stream_url(f"{BASE}/x.m3u") == "http://cdn/live.mp3"
    clear_cache(keep_last_good=True)
    requests_mock.get(f"{BASE}/x.m3u", exc=requests.ConnectionError)
    assert resolve_stream_url(f"{BASE}/x.m3u") == "http://cdn/live.mp3"
