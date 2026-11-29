"""
TRUST_X_FORWARDED_PROTO: behind a proxy that terminates TLS, the URLs Django builds are https.

The demo in the cloud (docker-compose.cloud.yml) puts Caddy with TLS in front of the demo's
nginx, and Django sees plain http. Without the flag the /media/ URLs of the API come out
http:// on an https page and the browser blocks them (mixed content). The flag is opt-in:
off, a client that sends X-Forwarded-Proto changes nothing.
"""
import os
import subprocess
import sys
from pathlib import Path

BACK = Path(__file__).resolve().parents[3]

SCRIPT = (
    "import django; django.setup(); "
    "from django.conf import settings; from django.test import RequestFactory; "
    "from apps.videos.services.storage_service import absolute_media_url; "
    "factory = RequestFactory(); "
    "behind_tls = factory.get('/api/v1/projects/', HTTP_HOST='localhost', HTTP_X_FORWARDED_PROTO='https'); "
    "plain = factory.get('/api/v1/projects/', HTTP_HOST='localhost'); "
    "print(settings.SECURE_PROXY_SSL_HEADER); "
    "print(absolute_media_url('/media/clips/a.mp4', behind_tls)); "
    "print(absolute_media_url('/media/clips/a.mp4', plain))"
)


def _run(**variables):
    env = {key: value for key, value in os.environ.items() if key != "TRUST_X_FORWARDED_PROTO"}
    env.update({"DJANGO_SETTINGS_MODULE": "backend.settings.ci", **variables})
    result = subprocess.run([sys.executable, "-c", SCRIPT], env=env, cwd=BACK, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()


def test_off_by_default_the_header_changes_nothing():
    header, behind_tls, plain = _run()

    assert header == "None"
    assert behind_tls == "http://localhost/media/clips/a.mp4"
    assert plain == "http://localhost/media/clips/a.mp4"


def test_false_is_off():
    header, behind_tls, _ = _run(TRUST_X_FORWARDED_PROTO="False")

    assert header == "None"
    assert behind_tls == "http://localhost/media/clips/a.mp4"


def test_on_the_proxy_header_makes_the_urls_https():
    header, behind_tls, plain = _run(TRUST_X_FORWARDED_PROTO="True")

    assert header == "('HTTP_X_FORWARDED_PROTO', 'https')"
    assert behind_tls == "https://localhost/media/clips/a.mp4"
    # Without the header (a request that did not come through the TLS proxy) it stays http.
    assert plain == "http://localhost/media/clips/a.mp4"
