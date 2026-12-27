"""Owner-bound, bounded upload transport to the ordinary Amazon ZIP preview."""
from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path
import re
import sqlite3

from flask import abort, current_app, g, jsonify, request, session

from .db import get_db
from .finance_amazon_preview import _SLOT, check_zip_access, preview_zip_response
from .finance_source_profiles import lookup_source_profile
from .finance_web_response import finance_session_is_current, private_finance_response
from .upload_staging import ChunkStaging, MAX_CHUNK, StagingError

_PURPOSE = 'amazon-zip'
_PREFIX = 'contact_audit.euer.finance.amazon_zip_staging_'
_DIGEST = re.compile(r'[0-9a-f]{64}', re.ASCII)
_DECIMAL = re.compile(r'0|[1-9][0-9]{0,15}', re.ASCII)
_MIB = 1024 * 1024
_ERROR_STATUS = {'not_found': 404, 'invalid': 400, 'length': 400, 'hash': 400,
                 'offset': 409, 'incomplete': 409, 'busy': 503, 'space': 507,
                 'integrity': 503, 'storage': 503}


def _error(code, status=None):
    response = jsonify(error=code)
    response.status_code = status or _ERROR_STATUS.get(code, 503)
    return private_finance_response(response)


def _configured_cap():
    return int(current_app.config['UPLOAD_LIMIT_MIB']) * _MIB


def _chunk_cap():
    return min(MAX_CHUNK, _configured_cap() or MAX_CHUNK)


def limit_staged_request():
    """Run before the generic form/CSRF parser, even for malformed requests."""
    endpoint = request.endpoint or ''
    if not endpoint.startswith(_PREFIX) or request.method not in {'POST', 'PUT', 'DELETE'}:
        return
    if not current_app.config.get('UPLOAD_STAGING_AVAILABLE', False):
        abort(404)
    supplied, expected = request.headers.get('X-CSRF-Token', ''), session.get('_csrf_token')
    if (g.get('user') is None or not isinstance(expected, str) or not expected or not expected.isascii()
            or not supplied.isascii() or not hmac.compare_digest(supplied, expected)):
        abort(403)
    if request.headers.get('Transfer-Encoding') or request.headers.get('Content-Encoding'):
        abort(415)
    length = request.content_length
    if endpoint.endswith('initialize'):
        maximum, mimetype = 4096, 'application/json'
    elif request.method == 'PUT':
        maximum, mimetype = _chunk_cap(), 'application/octet-stream'
    else:
        if length not in {None, 0}:
            abort(400)
        return
    if request.mimetype != mimetype:
        abort(415)
    if length is None or length <= 0:
        abort(411)
    if length > maximum:
        abort(413)
    previous = request.max_content_length
    request.max_content_length = min(previous, maximum) if previous is not None else maximum


def _keyed(parts):
    material = json.dumps(parts, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return hmac.new(str(current_app.secret_key).encode('utf-8'), material, hashlib.sha256).hexdigest()


def _context(source):
    if (not current_app.config.get('UPLOAD_STAGING_AVAILABLE', False)
            or g.get('user') is None or not finance_session_is_current()):
        raise StagingError('not_found')
    profile = lookup_source_profile(get_db(), g.user['id'], source, 'amazon')
    csrf = session.get('_csrf_token')
    if profile is None or not isinstance(csrf, str) or len(csrf) < 32:
        raise StagingError('not_found')
    account = _keyed(['amazon-staging-account-v1', str(Path(current_app.config['DATABASE']).resolve()), str(Path(current_app.config['DOCUMENT_ROOT']).resolve()), g.user['id']])
    owner = _keyed(['amazon-staging-session-v1', account, session.get('auth_version'), csrf])
    binding = _keyed(['amazon-staging-profile-v1', account, profile['id'], profile['provider'], profile['usage'], profile['label']])
    return profile, (account, owner, _PURPOSE, binding)


def _store(*, create=False):
    return ChunkStaging(current_app.config['DOCUMENT_ROOT'], current_app.instance_path, create=create)


class _AuthorizedStream:
    def __init__(self, stream, profile, declared_length):
        self.stream, self.profile = stream, profile
        self.remaining = declared_length

    def read(self, length):
        # Content-Length was checked before body access; the WSGI HTTP parser
        # frames the request. Waitress marks its input as terminated, so an
        # extra read exactly at Werkzeug's max-content-length raises 413 rather
        # than EOF. Never read beyond the declared chunk, including the staging
        # backend's final EOF probe. Short or invalid bodies still fail closed.
        if length < 0 or self.remaining < 0:
            raise StagingError('length')
        block = self.stream.read(min(length, self.remaining)) if self.remaining else b''
        if not isinstance(block, bytes) or len(block) > self.remaining:
            raise StagingError('length')
        self.remaining -= len(block)
        # Revalidate after every bounded read, including the synthetic EOF.
        if check_zip_access(self.profile) is not None:
            raise StagingError('not_found')
        return block


def _status_response(status, code=200):
    response = jsonify(status)
    response.status_code = code
    return private_finance_response(response)


def amazon_zip_staging_initialize():
    data = request.get_json(silent=True)
    if (not isinstance(data, dict) or set(data) != {'purpose', 'total_bytes', 'sha256', 'source_profile_id'}
            or data['purpose'] != _PURPOSE or type(data['total_bytes']) is not int
            or not isinstance(data['sha256'], str) or not _DIGEST.fullmatch(data['sha256'])
            or not 0 < data['total_bytes'] <= 2**53 - 1):
        return _error('invalid')
    cap = _configured_cap()
    if cap and data['total_bytes'] > cap:
        return _error('limit', 413)
    try:
        _profile, context = _context(data['source_profile_id'])
        result = _store(create=True).start(*context, data['total_bytes'], data['sha256'], chunk_bytes=_chunk_cap())
    except StagingError as exc:
        return _error(exc.code)
    except (OSError, sqlite3.Error):
        return _error('storage')
    return _status_response(result, 201)


def amazon_zip_staging_item(upload_token):
    try:
        profile, context = _context(request.headers.get('Upload-Source-Profile'))
        store = _store()
        if request.method == 'DELETE':
            store.cancel(upload_token, *context)
            return private_finance_response(current_app.response_class(status=204))
        status = store.status(upload_token, *context)
        if request.method in {'GET', 'HEAD'}:
            return _status_response(status)
        if request.method != 'PUT':
            return _error('invalid', 405)
        cap = _configured_cap()
        if cap and status['total_bytes'] > cap:
            return _error('limit', 413)
        offset, digest = request.headers.get('Upload-Offset', ''), request.headers.get('Upload-Chunk-SHA256', '')
        if not _DECIMAL.fullmatch(offset) or not _DIGEST.fullmatch(digest):
            return _error('invalid')
        result = store.put(upload_token, *context, int(offset), request.content_length, digest, _AuthorizedStream(request.stream, profile, request.content_length))
        if check_zip_access(profile) is not None:
            return _error('not_found')
    except StagingError as exc:
        return _error(exc.code)
    except (OSError, sqlite3.Error):
        return _error('storage')
    return _status_response(result)


def amazon_zip_staging_finalize(upload_token):
    if not _SLOT.acquire(blocking=False):
        return _error('busy')
    try:
        profile, context = _context(request.headers.get('Upload-Source-Profile'))
        store = _store()
        status = store.status(upload_token, *context)
        cap = _configured_cap()
        if cap and status['total_bytes'] > cap:
            return _error('limit', 413)
        with store.open_verified(upload_token, *context) as stream:
            response = preview_zip_response(stream, profile)
        if response.status_code not in {200, 400}:
            return response
        if check_zip_access(profile) is not None:
            return _error('not_found')
        store.cancel(upload_token, *context)
        if check_zip_access(profile) is not None:
            return _error('not_found')
        response.headers['X-Upload-Consumed'] = '1'
        return response
    except StagingError as exc:
        return _error(exc.code)
    except (OSError, sqlite3.Error):
        return _error('storage')
    finally:
        _SLOT.release()


def register_amazon_zip_staging(bp):
    bp.add_url_rule('/amazon-preview/staging', view_func=amazon_zip_staging_initialize, methods=('POST',))
    bp.add_url_rule('/amazon-preview/staging/<upload_token>', view_func=amazon_zip_staging_item, methods=('GET', 'PUT', 'DELETE'))
    bp.add_url_rule('/amazon-preview/staging/<upload_token>/finalize', view_func=amazon_zip_staging_finalize, methods=('POST',))
