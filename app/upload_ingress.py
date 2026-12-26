"""Storage-bounded upload ingress for explicitly opted-in local streaming."""
from __future__ import annotations

import os
import re
import secrets
import shutil
import tempfile
from threading import BoundedSemaphore

from flask import abort, current_app, g, request, session

from .access_control import has_feature
from .settings_limits import MIB

AMAZON_ENDPOINT = 'contact_audit.euer.finance.amazon_purchase_preview'
RESERVE_BYTES = 256 * MIB
_SLOT = BoundedSemaphore(1)
_LOCAL_HOSTS = frozenset({'127.0.0.1:8765', 'localhost:8765'})


def _native_loopback() -> bool:
    original = request.environ.get('werkzeug.proxy_fix.orig') or {}
    peer = original.get('REMOTE_ADDR', request.remote_addr)
    host = original.get('HTTP_HOST', request.host)
    scheme = original.get('wsgi.url_scheme', request.scheme)
    return (peer == '127.0.0.1' and isinstance(host, str) and host.lower() in _LOCAL_HOSTS
            and scheme == 'http' and request.host.lower() in _LOCAL_HOSTS and request.scheme == 'http'
            and not any(request.environ.get(name) for name in (
                'HTTP_FORWARDED', 'HTTP_X_FORWARDED_FOR', 'HTTP_X_FORWARDED_HOST',
                'HTTP_X_FORWARDED_PROTO', 'HTTP_X_FORWARDED_PORT', 'HTTP_X_FORWARDED_PREFIX',
                'HTTP_X_SIMPLEOFFICE_LAN_PROXY',
            ))
            and re.search(r'(?:^|\s)SimpleOffice4Me-Android/[^\s]+(?:\s|$)',
                          request.user_agent.string or '') is not None)


def available_upload_bytes(document_root) -> int:
    temp = tempfile.gettempdir()
    free = shutil.disk_usage(temp).free
    if os.stat(temp).st_dev == os.stat(document_root).st_dev:
        free = min(free, shutil.disk_usage(document_root).free)
    # Maintain a disk reserve and room for a second temporary copy on the same volume.
    return max(0, free - RESERVE_BYTES) // 2


def limit_resource_streaming_upload() -> None:
    if (current_app.config.get('UPLOAD_LIMIT_MIB') != 0
            or not current_app.config.get('UPLOAD_RESOURCE_STREAMING_ENABLED')
            or request.method != 'POST' or request.endpoint != AMAZON_ENDPOINT
            or request.mimetype != 'multipart/form-data' or not _native_loopback()):
        return
    user = g.get('user')
    expected = session.get('_csrf_token')
    supplied = request.headers.get('X-CSRF-Token', '')
    if (user is None or not has_feature(user, 'contacts')
            or not isinstance(expected, str) or not expected or not expected.isascii()
            or not supplied.isascii() or not secrets.compare_digest(expected, supplied)):
        return  # ordinary bounded request, existing auth/CSRF still applies
    length = request.content_length
    if request.headers.get('Transfer-Encoding') or length is None or length <= 0:
        abort(411, description='Für diesen Upload ist die Dateigröße erforderlich.')
    if not _SLOT.acquire(blocking=False):
        abort(503, description='Ein großer Upload läuft bereits. Bitte erneut versuchen.')
    g.upload_ingress_slot = True
    try:
        budget = available_upload_bytes(current_app.config['DOCUMENT_ROOT'])
    except (OSError, ValueError):
        abort(503, description='Freier temporärer Speicher konnte nicht geprüft werden.')
    if length > budget:
        g.upload_ingress_disk_low = True
        abort(413)
    request.max_content_length = budget


def release_resource_streaming_upload(_error=None) -> None:
    if g.pop('upload_ingress_slot', False):
        _SLOT.release()


def upload_too_large_response():
    """Distinguish ingress and endpoint resource failures without leaking paths."""
    configured = current_app.config['MAX_CONTENT_LENGTH']
    limit = request.max_content_length
    if g.get('upload_ingress_disk_low'):
        message = 'Nicht genügend freier temporärer Speicher für den Upload. Die Speicherreserve bleibt geschützt.'
    elif (limit is not None and limit == configured and (request.content_length or 0) > limit
          and current_app.config.get('UPLOAD_LIMIT_MIB') != 0):
        message = f'Anfrage zu groß. Das konfigurierte Upload-Limit beträgt {limit / MIB:g} MiB.'
    elif limit is not None and (request.content_length or 0) > limit:
        message = f'Anfrage zu groß. Für diese Funktion gilt eine Ressourcengrenze von {limit / MIB:g} MiB.'
    else:
        message = 'Anfrage überschreitet eine Formular- oder Ressourcengrenze.'
    return (
        message + '\n',
        413,
        {"Content-Type": "text/plain; charset=utf-8"},
    )
