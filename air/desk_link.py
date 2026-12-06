"""Best-effort HTTP notifications from the radio to the credit desk.

The two services keep independent databases and talk over loopback HTTP.
The only reverse call the radio makes is announcing that a delivery has
claimed a registered pilot frame's broadcast qualification.  It is purely
advisory: the credit desk reconciles the authoritative radio state when a
correction is submitted, and every failure here is swallowed so the radio
business flow is never affected by desk availability.
"""

import json
import os
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlsplit

NOTIFY_TIMEOUT = 0.5


def resolve_desk_base_url(directory=None):
    explicit = (os.environ.get('DESK_BASE_URL') or os.environ.get('CREDIT_DESK_URL'))
    if explicit:
        return explicit.rstrip('/')
    if directory is not None:
        url_file = Path(directory) / 'desk.url'
        try:
            text = url_file.read_text(encoding='utf-8').strip()
        except OSError:
            text = ''
        if text:
            return text.rstrip('/')
    return 'http://127.0.0.1:8081'


def default_desk_base_url():
    return resolve_desk_base_url(None)


def _post_json(base_url, path, payload, timeout=NOTIFY_TIMEOUT):
    target = urlsplit(base_url)
    host = target.hostname or '127.0.0.1'
    port = target.port or (443 if target.scheme == 'https' else 80)
    prefix = target.path.rstrip('/')
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    connection = HTTPConnection(host, port, timeout=timeout)
    try:
        connection.request('POST', prefix + path, body=body,
                          headers={'Content-Type': 'application/json'})
        response = connection.getresponse()
        response.read()
    finally:
        connection.close()


def notify_qualification(base_url, delivery):
    if not base_url or delivery.queued_source is None:
        return
    try:
        _post_json(base_url, '/internal/qualification', {
            'program_id': delivery.program_id,
            'source_sequence': delivery.queued_source,
            'delivery_id': delivery.delivery_id,
            'planned_tick': delivery.planned_tick,
        })
    except Exception:
        # Advisory only: the desk verifies state itself on every change.
        pass
