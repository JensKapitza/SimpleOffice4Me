#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#export PYTHONIOENCODING=utf8
from simpleoffice_runtime_support import require_supported_runtime

if not getattr(__import__("sys"), "_simpleoffice_recovery_import", False):
    require_supported_runtime()
else:
    delattr(__import__("sys"), "_simpleoffice_recovery_import")

from pathlib import Path

import os
import json
import sys
import datetime
import re
import secrets
import time
import traceback

from .applogging import initlogging
from .secret_key import load_or_create_secret_key
from .security_controls import UNTRUSTED_PREVIEW_ENDPOINTS, csrf_token, protect_browser_mutation

from .bs4 import download_file, renderwithbs4

from flask import Flask, send_from_directory, \
    render_template_string, render_template, \
    request, session, redirect, abort, send_file, \
    current_app, g, url_for
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.exceptions import HTTPException
from flask.sessions import SecureCookieSessionInterface
from jinja2 import TemplateNotFound, UndefinedError


from .settings_limits import (
    DEFAULT_UPLOAD_LIMIT_MIB,
    MAX_UPLOAD_LIMIT_MIB,
    MIN_UPLOAD_LIMIT_MIB,
    MIB,
    DEFAULT_WEBDAV_QUARANTINE_MIB,
    MAX_WEBDAV_QUARANTINE_MIB,
)
from .optional_ocr_runtime import configure_document_root as _configure_ocr_document_root


def _jinja_error_context(error, extracted_frames):
    """Return non-sensitive template coordinates for actionable production logs."""
    if not isinstance(error, UndefinedError):
        return "", 0, ""
    template = ""
    line = 0
    for frame in reversed(extracted_frames):
        parts = Path(frame.filename).parts
        if "templates" not in parts:
            continue
        offset = parts.index("templates")
        template = "/".join(parts[offset + 1:])[:240]
        line = int(frame.lineno)
        break
    message = str(error)
    match = re.search(r"has no attribute ['\"]([A-Za-z0-9_.:-]+)['\"]", message)
    if not match:
        match = re.search(r"['\"]([A-Za-z0-9_.:-]+)['\"] is undefined", message)
    return template, line, match.group(1)[:120] if match else ""


def configured_session_cookie_secure() -> bool:
    """Return whether deployments require Secure session cookies on every request."""
    return os.environ.get("SIMPLEOFFICE_HTTPS", "").strip().casefold() in {
        "1", "true", "yes", "on",
    }


def configured_upload_limit_bytes(document_root: str | Path | None = None) -> int:
    """Return a bounded total request limit for file imports.

    The value comes from the media settings file; without a document root
    there is nothing to read, so the default applies (no environment).
    """
    if document_root is None:
        return DEFAULT_UPLOAD_LIMIT_MIB * MIB
    from .settings_store import SettingsStore
    limit_mib = SettingsStore(document_root).settings()["media"]["upload_limit_mib"]
    return (max(MIN_UPLOAD_LIMIT_MIB, min(limit_mib, MAX_UPLOAD_LIMIT_MIB)) or DEFAULT_UPLOAD_LIMIT_MIB) * MIB


def _s3_boot_settings(document_root) -> dict:
    """Read persisted S3 overlay settings; fail closed to defaults."""
    try:
        from .s3_settings import (
            DEFAULT_S3_CLOCK_SKEW_SECONDS,
            DEFAULT_S3_MAX_STAGING_MIB,
            DEFAULT_S3_MAX_UPLOAD_MIB,
            DEFAULT_S3_REGION,
        )
        from .settings_store import SettingsStore

        return SettingsStore(document_root).settings()["s3"]
    except (OSError, ValueError):
        return {
            "enabled": False,
            "region": DEFAULT_S3_REGION,
            "clock_skew_seconds": DEFAULT_S3_CLOCK_SKEW_SECONDS,
            "max_staging_mib": DEFAULT_S3_MAX_STAGING_MIB,
            "max_upload_mib": DEFAULT_S3_MAX_UPLOAD_MIB,
        }


def configured_s3_overlay_upload_limit_bytes(max_content_bytes: int, s3_max_upload_mib: int | None = None) -> int:
    """Return the S3 overlay cap bounded by the total request size."""
    if s3_max_upload_mib is None or isinstance(s3_max_upload_mib, bool):
        return max_content_bytes
    try:
        limit_mib = int(s3_max_upload_mib)
    except (ValueError, TypeError):
        return max_content_bytes
    return min(max(1, limit_mib), max_content_bytes // MIB) * MIB


def apply_upload_limit_settings(app_config: dict, upload_limit_mib: int, s3_max_upload_mib: int | None = None) -> None:
    """Apply the persisted global request cap and keep the S3 cap subordinate."""
    app_config['UPLOAD_LIMIT_MIB'] = upload_limit_mib
    app_config['MAX_CONTENT_LENGTH'] = (upload_limit_mib or DEFAULT_UPLOAD_LIMIT_MIB) * MIB
    app_config['S3_OVERLAY_MAX_UPLOAD_BYTES'] = configured_s3_overlay_upload_limit_bytes(
        app_config['MAX_CONTENT_LENGTH'], s3_max_upload_mib,
    )


def configured_webdav_quota_bytes(document_root: str | Path | None = None) -> int:
    """Return the optional managed-tree WebDAV quota in bytes.

    Zero keeps the historic unlimited behavior.  The value comes from the
    settings file; without a document root there is nothing to read, so the
    result is zero (no environment).
    """
    if document_root is None:
        return 0
    from .settings_store import SettingsStore
    quota_mib = SettingsStore(document_root).settings()["network"]["webdav_quota_mib"]
    return quota_mib * MIB


def configured_webdav_upload_scan(document_root: str | Path | None = None) -> bool:
    """Return whether WebDAV PUT bodies require a clean ClamAV verdict.

    The value comes from the settings file; without a document root there is
    nothing to read, so the result is False (no environment).
    """
    if document_root is None:
        return False
    from .settings_store import SettingsStore
    enabled = SettingsStore(document_root).settings()["network"]["webdav_clamav_enabled"]
    return bool(enabled)


def configured_webdav_quarantine_bytes(document_root: str | Path | None = None) -> int:
    """Return the bounded private capacity for failed WebDAV upload scans.

    The value comes from the settings file; without a document root there is
    nothing to read, so the default applies (no environment).
    """
    if document_root is None:
        return DEFAULT_WEBDAV_QUARANTINE_MIB * MIB
    from .settings_store import SettingsStore

    quota_mib = SettingsStore(document_root).settings()["network"]["webdav_quarantine_mib"]
    return max(1, min(quota_mib, MAX_WEBDAV_QUARANTINE_MIB)) * MIB


def google_oauth_web_config() -> dict[str, object]:
    """Return the ``web`` block from the stored Google OAuth JSON file (no environment)."""
    from . import marketplace_credentials as _marketplace

    return _marketplace.google_oauth_web_config()


def google_oauth_credentials() -> tuple[str, str]:
    """Read Google OAuth client credentials from the disk store or the stored OAuth file."""
    from . import marketplace_credentials as _marketplace

    return _marketplace.google_oauth_credentials()


def google_oauth_redirect_uris() -> tuple[str, ...]:
    """Return callback URIs declared in the Google OAuth JSON file."""
    from . import marketplace_credentials as _marketplace

    return _marketplace.google_oauth_redirect_uris()


class SchemeAwareSessionInterface(SecureCookieSessionInterface):
    """Require Secure cookies for HTTPS requests or explicitly HTTPS deployments."""

    def get_cookie_secure(self, app):
        return request.is_secure or app.config.get("SESSION_COOKIE_SECURE", False)

    def should_set_cookie(self, app, session):
        # Read-only assets and QR images can finish after a form submission.
        # Do not let an older session-refresh response replace a newer login,
        # CSRF token or POST/redirect flash. Real modifications and sliding
        # expiry on normal application pages continue to use Flask's rules.
        no_periodic_refresh = request.endpoint in {
            "static", "staticfile", "service_worker",
            "federation_peer_admin.qr_svg",
            "federation_peer_admin.lan_qr_svg",
            "datalogger.authorize_android_motion",
            "android_device_sources.import_review",  # Read-only import preview.
            "android_device_sources.calendar_import_targets",
            "android_device_sources.compare_import",
            "android_device_sources.device_update_review",
            "android_device_sources.device_contact_birthday_export",
            "android_device_sources.device_calendar_local_export",
            "android_device_sources.device_confirm_common",
        }
        # The bundled motion bridge snapshots the signed auth cookie. Late
        # assets or a read-only motion page may not roll it while capture is
        # active. A genuine session change (login, logout, CSRF, flashes) writes
        # the cookie as before, and native capture discards the old result.
        if os.environ.get("SIMPLEOFFICE_ANDROID") == "1" and request.method in {"GET", "HEAD"}:
            no_periodic_refresh |= request.endpoint == "datalogger.android_motion"
        if no_periodic_refresh and not session.modified:
            return False
        return super().should_set_cookie(app, session)

if sys.version_info < (3,):
    raise BaseException("Wrong Python Version")

script_dir = os.path.dirname(os.path.abspath(__file__))
app_dir = os.path.join(script_dir, "..")

database_dir = os.path.join(app_dir, "database")
filebase_dir = os.path.join(database_dir, "files")
template_dir = os.path.join(app_dir, "templates")
static_dir = os.path.join(app_dir, "static")

for p in [database_dir, filebase_dir]:
    x = Path(p)
    if not x.exists():
        x.mkdir()


def _load_parent_model_key() -> None:
    """Load MODEL_API_KEY from the parent .env into process memory.

    The file lives NEXT TO the checkout (``../.env`` relative to the
    repo root), never inside it. Only the allowlisted key is loaded,
    only when unset in the environment, and nothing is ever printed
    or logged, so the secret cannot leak into console output, logs,
    or commits. Mirrors ``tools/local_env.py`` without importing it,
    so every entrypoint (launcher, tests, direct import) behaves the
    same: the app fetches the key from ``os.environ`` per request.
    """
    if os.environ.get("MODEL_API_KEY"):
        return
    try:
        env_path = Path(app_dir).resolve().parent / ".env"
        if not env_path.is_file() or env_path.stat().st_size > 64 * 1024:
            return
        text = env_path.read_text(encoding="utf-8")
    except OSError:
        return
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        key = key.strip()
        value = value.strip()
        if key != "MODEL_API_KEY":
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        if not value or "MODEL_API_KEY" in os.environ:
            continue
        os.environ["MODEL_API_KEY"] = value


_load_parent_model_key()
initlogging()
app = Flask(__name__,template_folder=template_dir,static_folder=static_dir)
app.jinja_env.globals["now"] = datetime.datetime.now
app.session_interface = SchemeAwareSessionInterface()
app.config['DATABASE_FILEDIR'] = filebase_dir
app.config['DATABASE'] = os.path.join(database_dir, "my.sqlite")
app.config['DATABASE_TRANSLATION'] = os.path.join(database_dir, "translation.sqlite")
app.config['DOCUMENT_ROOT'] = os.environ.get('SIMPLEOFFICE_DOCUMENT_ROOT', os.path.join(database_dir, "documents"))
_configure_ocr_document_root(app.config['DOCUMENT_ROOT'])
app.config['MAX_CONTENT_LENGTH'] = configured_upload_limit_bytes(app.config['DOCUMENT_ROOT'])
_s3_boot = _s3_boot_settings(app.config['DOCUMENT_ROOT'])
app.config['S3_OVERLAY_ENABLED'] = bool(_s3_boot["enabled"])
app.config['S3_OVERLAY_REGION'] = _s3_boot["region"]
app.config['S3_OVERLAY_CLOCK_SKEW_SECONDS'] = min(max(0, _s3_boot["clock_skew_seconds"]), 3600)
app.config['S3_OVERLAY_MAX_UPLOAD_BYTES'] = configured_s3_overlay_upload_limit_bytes(
    app.config['MAX_CONTENT_LENGTH'], _s3_boot["max_upload_mib"],
)
app.config['S3_OVERLAY_MAX_STAGING_BYTES'] = min(max(64, _s3_boot["max_staging_mib"]), 65536) * MIB
app.config['WEBDAV_QUOTA_BYTES'] = configured_webdav_quota_bytes(app.config['DOCUMENT_ROOT'])
app.config['WEBDAV_UPLOAD_SCAN'] = configured_webdav_upload_scan(app.config['DOCUMENT_ROOT'])
app.config['WEBDAV_QUARANTINE_BYTES'] = configured_webdav_quarantine_bytes(app.config['DOCUMENT_ROOT'])
app.config['TEMPLATES_AUTO_RELOAD'] = True
app.config['SECRET_KEY'] = load_or_create_secret_key(Path(app.instance_path) / "session-secret")
# NOTE: Google OAuth client ID/secret are intentionally NOT cached in
# app.config: they come from the disk store at request time
# (marketplace_credentials), so admin saves apply without restart.
app.config['GOOGLE_OAUTH_REDIRECT_URI'] = os.environ.get('SIMPLEOFFICE_GOOGLE_REDIRECT_URI', '')
app.config['GOOGLE_OAUTH_REDIRECT_URIS'] = google_oauth_redirect_uris()
app.config['SESSION_COOKIE_SECURE'] = configured_session_cookie_secure()
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['PERMANENT_SESSION_LIFETIME'] = datetime.timedelta(hours=12)
app.config['GOOGLE_OAUTH_AUTO_PROVISION'] = os.environ.get(
    'SIMPLEOFFICE_GOOGLE_AUTO_PROVISION', '0'
).strip().casefold() in {'1', 'true', 'yes', 'on'}
app.config['ALLOW_PUBLIC_REGISTRATION'] = os.environ.get(
    'SIMPLEOFFICE_ALLOW_PUBLIC_REGISTRATION', '0'
).strip().casefold() in {'1', 'true', 'yes', 'on'}
from . import mcp_config as _mcp_config
# MCP on/off is configured on the MCP settings page (admins only) and
# persisted; the former SIMPLEOFFICE_MCP variable is no longer read.
app.config['MCP_ENABLED'] = _mcp_config.is_enabled()


@app.errorhandler(RequestEntityTooLarge)
def request_too_large(_error):
    if request.endpoint in {"library.book_scan", "library.book_scan_publications"}:
        return library.book_scan_routes.upload_too_large()
    return upload_too_large_response()


from simpleoffice_server_config import effective_server_settings as _effective_server_settings
_trusted_proxy_hops = 0
if app.config.get("DOCUMENT_ROOT"):
    _trusted_proxy_hops = int(_effective_server_settings(
        app.config["DOCUMENT_ROOT"],
    )["trusted_proxy_hops"])
if _trusted_proxy_hops > 0:
    trusted_proxy_hops = _trusted_proxy_hops
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=trusted_proxy_hops, x_proto=trusted_proxy_hops, x_host=trusted_proxy_hops, x_prefix=trusted_proxy_hops)
from .lan_proxy import LanProxyHeadersMiddleware
app.wsgi_app = LanProxyHeadersMiddleware(app, app.wsgi_app)


from . import auth
app.register_blueprint(auth.bp)
from . import account_requests
app.register_blueprint(account_requests.bp)
from . import repository_workspace
app.register_blueprint(repository_workspace.bp)

from . import db
db.init_app(app)
with app.app_context():
    db.ensure_auth_database()

from . import translationdb as tdb
tdb.init_app(app)

from . import filedb as fdb
fdb.init_app(app)

from . import document_store as document_store
document_store.init_app(app)
from .settings_store import SettingsStore
_startup_settings = SettingsStore(app.config['DOCUMENT_ROOT']).settings()
apply_upload_limit_settings(
    app.config,
    int(_startup_settings['media']['upload_limit_mib']),
    _startup_settings['s3']['max_upload_mib'],
)

from . import replication_store as replication_store
replication_store.init_app(app)

from . import documents
app.register_blueprint(documents.bp)
from . import feature_index
app.register_blueprint(feature_index.bp)
from .google_calendar_worker import google_calendar_worker_command
app.cli.add_command(google_calendar_worker_command)

from . import quick_share
app.register_blueprint(quick_share.bp)

from . import browser_bookmarks
app.register_blueprint(browser_bookmarks.bp)

from . import kids_coloring
app.register_blueprint(kids_coloring.bp)
from . import kids_learning
app.register_blueprint(kids_learning.bp)
from . import kids_matching
app.register_blueprint(kids_matching.bp)
from . import kids_numbers
app.register_blueprint(kids_numbers.bp)
from . import kids_kitchen
app.register_blueprint(kids_kitchen.bp)

from . import kids_reaction
app.register_blueprint(kids_reaction.bp)
from . import electrical_learning
app.register_blueprint(electrical_learning.bp)

from . import photo_upload
app.register_blueprint(photo_upload.bp)

from . import task_management
app.register_blueprint(task_management.bp)

from . import shopping_web
app.register_blueprint(shopping_web.bp)

from . import vault_web
app.register_blueprint(vault_web.bp)

from . import personnel
app.register_blueprint(personnel.bp)

from . import personnel_time_clock
app.register_blueprint(personnel_time_clock.bp)
personnel_time_clock.init_app(app)

from .contextflow import web as contextflow_web
from .contextflow import peer_check_web  # noqa: F401 (registers extra routes before the blueprint below)
from .contextflow import position_web  # noqa: F401 (registers extra routes before the blueprint below)
from .contextflow import ot_travel_web  # noqa: F401 (registers extra routes before the blueprint below)
app.register_blueprint(contextflow_web.bp)

from . import eur
app.register_blueprint(eur.bp)

from . import carddav
app.register_blueprint(carddav.bp)

from . import caldav
app.register_blueprint(caldav.bp)

from . import webdav
app.register_blueprint(webdav.bp)

from . import contact_audit
app.register_blueprint(contact_audit.bp)

from . import mail_routes, sms_archive_routes
app.register_blueprint(mail_routes.bp)
app.register_blueprint(sms_archive_routes.bp)

from . import mail_reader_routes
app.register_blueprint(mail_reader_routes.bp)

from . import mail_handover_routes
app.register_blueprint(mail_handover_routes.bp)

from . import mail_keyword_routes
app.register_blueprint(mail_keyword_routes.bp)

from . import mail_reader_case_routes
app.register_blueprint(mail_reader_case_routes.bp)

from . import mail_smtp_admin
app.register_blueprint(mail_smtp_admin.bp)

from . import marketplace_admin
app.register_blueprint(marketplace_admin.bp)

from . import admin
app.register_blueprint(admin.bp)
from . import fakturama_admin
app.register_blueprint(fakturama_admin.bp)

from . import admin_osm_settings
app.register_blueprint(admin_osm_settings.bp)

from . import admin_server_settings
app.register_blueprint(admin_server_settings.bp)

from . import admin_error_reporting_settings
app.register_blueprint(admin_error_reporting_settings.bp)

from . import admin_error_relay_settings
app.register_blueprint(admin_error_relay_settings.bp)

from . import wireguard_profiles_admin
app.register_blueprint(wireguard_profiles_admin.bp)

from . import v3_finance_routes
app.register_blueprint(v3_finance_routes.bp)

from . import v3_extensions_admin
app.register_blueprint(v3_extensions_admin.bp)

from . import v3_crm_routes
app.register_blueprint(v3_crm_routes.bp)

from . import v3_health_routes
app.register_blueprint(v3_health_routes.bp)

from . import federation_remote_clock, v3_federation_routes, workflow_peer_notices
app.register_blueprint(v3_federation_routes.bp)
app.register_blueprint(workflow_peer_notices.bp)
app.register_blueprint(federation_remote_clock.bp)
app.cli.add_command(workflow_peer_notices.send_command)
app.cli.add_command(workflow_peer_notices.list_command)

from . import v3_jobs_admin
app.register_blueprint(v3_jobs_admin.bp)

from . import v3_search_routes
app.register_blueprint(v3_search_routes.bp)

from . import v3_inbox_routes
app.register_blueprint(v3_inbox_routes.bp)

from . import v3_automation_routes
app.register_blueprint(v3_automation_routes.bp)

from . import v3_workboard_routes
app.register_blueprint(v3_workboard_routes.bp)

from . import v3_android_offline_routes
app.register_blueprint(v3_android_offline_routes.bp)

from . import android_device_sources
app.register_blueprint(android_device_sources.bp)

from . import reader_routes
app.register_blueprint(reader_routes.bp)

from . import reader_runtime_check
app.register_blueprint(reader_runtime_check.bp)

from . import optional_setup_routes
app.register_blueprint(optional_setup_routes.bp)

from . import v3_entity_routes
app.register_blueprint(v3_entity_routes.bp)

from . import mcp
app.register_blueprint(mcp.bp)
from . import web_export
app.register_blueprint(web_export.bp)
from . import error_relay
app.register_blueprint(error_relay.bp)
from . import datalogger
app.register_blueprint(datalogger.bp)
from . import inventory
app.register_blueprint(inventory.bp)
from . import inventory_marketplace
app.register_blueprint(inventory_marketplace.bp)
from . import library
app.register_blueprint(library.bp)
app.register_blueprint(library.book_scan_federation_bp)
from . import gamification_routes
app.register_blueprint(gamification_routes.bp)
from . import screen_share
app.register_blueprint(screen_share.bp)
from . import site_visits
app.register_blueprint(site_visits.bp)

from .s3_overlay import bp as s3_overlay_bp
app.register_blueprint(s3_overlay_bp)

from .settings_store import SettingsStore, translate, ui_literal_translations
from .interface_language import account_language, language_options, supported_language

# Persisted admin settings override the legacy environment default on startup.
app.config["WEBDAV_QUOTA_BYTES"] = (
    configured_webdav_quota_bytes(app.config["DOCUMENT_ROOT"])
)


@app.before_request
def assign_request_id():
    g.request_id = secrets.token_hex(8)
    g.request_started_at = time.perf_counter()


@app.before_request
def restrict_error_relay_role():
    """Expose only the relay API when this image is run as the dedicated relay role."""
    from simpleoffice_server_config import effective_server_settings
    role = effective_server_settings(current_app.config["DOCUMENT_ROOT"])["container_role"]
    if role != "error-relay":
        return None
    if request.path.startswith("/api/error-reports/v1/"):
        return None
    abort(404)


from .upload_ingress import limit_resource_streaming_upload, release_resource_streaming_upload, upload_too_large_response

app.teardown_request(release_resource_streaming_upload)


@app.before_request
def bound_document_upload_form_parts():
    """Apply resource-backed local upload policy and bounded multipart metadata."""
    limit_resource_streaming_upload()
    if request.endpoint in {"documents.upload", "documents.upload_preview"} and request.method == "POST":
        # 1000 file parts + one path manifest + folder flag + CSRF field, with
        # a small bounded margin for future upload form fields.
        request.max_form_parts = 1010


PRIVATE_READ_ALOUD_ENDPOINTS = frozenset({
    "reader.read_aloud", "reader.read_aloud_ocr", "reader.pdf_ocr_text", "mail_reader.live_read_aloud", "mail_reader.archive_read_aloud",
    "mail_reader.case_read_aloud", "contact_audit.eml_read_aloud", "documents.photo_ocr_read_aloud",
})


@app.before_request
def verify_browser_request():
    from .finance_amazon_staging_web import limit_staged_request
    from .finance_paypal_preview import limit_paypal_preview_request
    from .documents_routes_staged_upload import limit_document_staging_request
    limit_staged_request()
    limit_paypal_preview_request()
    limit_document_staging_request()
    wireguard_profiles_admin.limit_request()
    if request.method == "POST" and request.endpoint == "reader.open_book":
        if request.mimetype != "application/x-www-form-urlencoded":
            abort(415)
        if not request.content_length or request.content_length > 4096:
            abort(413)
        prior = request.max_content_length
        request.max_content_length = min(prior, 4096) if prior is not None else 4096
    if request.method == "POST" and request.endpoint == "contact_audit.euer.finance.source_profiles_view":
        if request.mimetype != "application/x-www-form-urlencoded":
            abort(415)
        if request.content_length is None or request.content_length > 4096:
            abort(413)
        prior = request.max_content_length
        request.max_content_length = min(prior, 4096) if prior is not None else 4096
    if request.method == "POST" and request.endpoint in {"contact_audit.euer.finance.amazon_purchase_preview", "contact_audit.euer.finance.amazon_archive_preview"}:
        from .finance_amazon_preview import limit_amazon_preview_request

        limit_amazon_preview_request()
    if request.method == "POST" and request.endpoint == "contact_audit.euer.finance.statement_scan_sample":
        from .finance_scan_sample import limit_scan_sample_request

        limit_scan_sample_request()
    if request.method == "POST" and request.endpoint in {
        "contact_audit.euer.finance.statement_scan_profile", "contact_audit.euer.finance.statement_scan_archived",
    }:
        limit = 4096 if request.endpoint.endswith(".statement_scan_archived") else 128 * 1024
        existing = request.max_content_length
        request.max_content_length = min(existing, limit) if existing is not None else limit
    if request.method == "POST" and request.endpoint == "contact_audit.euer.finance.statement_scan_batch":
        limit = 8192
        if request.headers.get("Transfer-Encoding") or (request.content_length or 0) > limit:
            abort(413)
        existing = request.max_content_length
        request.max_content_length = min(existing, limit) if existing is not None else limit
    if request.method == "POST" and request.endpoint in {
        "datalogger.android_motion", "datalogger.create_android_motion_channel",
    }:
        if request.headers.get("Transfer-Encoding") or (request.content_length or 0) > 1024:
            abort(413)
    sms_archive_routes.limit_request()
    library.book_scan_routes.limit_upload()
    fakturama_admin.limit_preview_upload()
    reader_runtime_check.limit_request()
    optional_setup_routes.limit_request()
    limited_kids = kids_learning.limit_speech_request()
    if limited_kids is not None:
        return limited_kids
    if request.endpoint in PRIVATE_READ_ALOUD_ENDPOINTS and request.method == "POST":
        from .private_read_aloud import limit_read_aloud_request

        limited = limit_read_aloud_request()
        if limited is not None:
            return limited
    protect_browser_mutation()


@app.after_request
def publish_request_id(response):
    response.headers["X-Request-ID"] = getattr(g, "request_id", "")
    started = getattr(g, "request_started_at", None)
    if started is not None:
        duration_ms = round((time.perf_counter() - started) * 1000, 1)
        response.headers["Server-Timing"] = f"app;dur={duration_ms:.1f}"
        log = app.logger.warning if duration_ms > 500 else app.logger.debug
        log(
            "request_performance request_id=%s endpoint=%s method=%s status=%s duration_ms=%.1f",
            getattr(g, "request_id", ""), request.endpoint or "-", request.method,
            response.status_code, duration_ms,
        )
    return response


@app.errorhandler(403)
def forbidden(error):
    return render_template("errors/403.html", message=getattr(error, "description", "Zugriff verweigert.")), 403


@app.errorhandler(Exception)
def unhandled_application_error(error):
    if isinstance(error, HTTPException):
        return error
    if request.blueprint == "repository_workspace":
        # Public read-only monitoring must never create a GitHub error issue.
        return repository_workspace.workspace_error(error)
    if app.testing and app.config.get("PROPAGATE_EXCEPTIONS", True):
        raise error
    request_id = getattr(g, "request_id", secrets.token_hex(8))
    exception_type = type(error).__name__[:120]
    endpoint = (request.endpoint or "")[:160]
    path = request.path[:500]
    method = request.method[:12]
    extracted_frames = traceback.extract_tb(error.__traceback__)[-12:]
    template, template_line, undefined_variable = _jinja_error_context(error, extracted_frames)
    frames = [
        {"file": Path(frame.filename).name[:160], "line": frame.lineno, "function": frame.name[:160]}
        for frame in extracted_frames
    ]
    if template:
        frames.append({"template": template, "line": template_line, "variable": undefined_variable})

    fingerprint = ""
    actor = getattr(g, "user", None)
    try:
        from .access_control import error_fingerprint, utc_now
        from .db import get_db
        fingerprint = error_fingerprint(exception_type, endpoint, method, path)
        dbh = get_db()
        dbh.execute(
            """INSERT OR IGNORE INTO application_error(
                   occurred_at, request_id, actor_id, exception_type, endpoint,
                   method, path, fingerprint, frames
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (utc_now(), request_id, actor["id"] if actor else None, exception_type,
             endpoint, method, path, fingerprint,
             json.dumps(frames, ensure_ascii=False)),
        )
        dbh.commit()
    except Exception:
        pass

    issue_number = None
    issue_href = ""
    manual_issue_href = ""
    sanitized_message = ""
    try:
        from .github_error_reporter import (
            issue_url,
            load_config,
            manual_issue_url,
            report_error,
            sanitize_text,
        )
        sanitized_message = sanitize_text(error, 500)
        app_version = os.environ.get("SIMPLEOFFICE_VERSION", "")
        manual_issue_href = manual_issue_url(
            request_id,
            exception_type=exception_type,
            endpoint=endpoint,
            method=method,
            fingerprint=fingerprint,
            frames=frames,
            app_version=app_version,
        )
        if fingerprint:
            from .settings_store import SettingsStore

            reporting_enabled = SettingsStore(
                app.config["DOCUMENT_ROOT"],
            ).settings()["integrations"]["error_reporting_enabled"]
            reporter_config = load_config(reporting_enabled=reporting_enabled)
            issue_number = report_error(
                exception_type=exception_type,
                exception_message=sanitized_message,
                endpoint=endpoint,
                method=method,
                request_id=request_id,
                fingerprint=fingerprint,
                frames=frames,
                app_version=app_version,
                config=reporter_config,
            )
            if issue_number is not None:
                issue_href = issue_url(reporter_config, issue_number)
    except Exception as reporter_error:
        app.logger.warning(
            "GitHub error reporter failed request_id=%s type=%s",
            request_id, type(reporter_error).__name__,
        )

    admin_error = None
    try:
        from .access_control import is_admin
        if actor is not None and is_admin(actor):
            admin_error = {
                "exception_type": exception_type,
                "message": sanitized_message or exception_type,
                "endpoint": endpoint or "-",
                "method": method,
                "template": template,
                "template_line": template_line,
                "undefined_variable": undefined_variable,
                "frames": frames,
                "issue_number": issue_number,
                "issue_url": issue_href,
            }
    except Exception:
        pass

    app.logger.error(
        "Unhandled application error request_id=%s type=%s endpoint=%s template=%s line=%s variable=%s",
        request_id, exception_type, endpoint, template or "-", template_line or "-", undefined_variable or "-",
    )
    return render_template(
        "errors/500.html",
        request_id=request_id,
        error_details=admin_error,
        manual_issue_url=manual_issue_href,
        automatic_issue_url=issue_href,
    ), 500


@app.before_request
def load_interface_preferences():
    settings = SettingsStore(app.config["DOCUMENT_ROOT"]).settings()
    g.language = (account_language(getattr(g, "user", None)) or supported_language(session.get("simpleoffice_language"))
                  or supported_language(settings["interface"]["default_language"]) or "en")
    user_theme = str(g.user["theme"] or "system") if getattr(g, "user", None) is not None else "system"
    g.theme_preference = user_theme if user_theme in {"light", "dark", "system"} else "system"
    g.app_settings = settings


@app.context_processor
def template_preferences():
    language = getattr(g, "language", "en")
    return {
        "tr": lambda key: translate(language, key),
        "interface_languages": language_options(language),
        "ui_literal_translations": ui_literal_translations(language),
        "csrf_token": csrf_token,
    }


@app.template_filter('datetime')
def format_datetime(value, format='%Y-%m-%d'):
    return value.strftime(format)


@app.template_filter("calendar_is_date")
def calendar_is_date(value):
    from .calendar_event_dates import is_calendar_date
    return is_calendar_date(value)


@app.template_filter("calendar_input_datetime")
def calendar_input_datetime(value):
    """Format an ISO instant for datetime-local without changing wall time."""
    if not value:
        return ""
    try:
        return datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00")).strftime("%Y-%m-%dT%H:%M")
    except ValueError:
        return ""


@app.template_filter("calendar_display_datetime")
def calendar_display_datetime(value):
    if not value:
        return ""
    try:
        if calendar_is_date(value):
            return datetime.date.fromisoformat(value).strftime("%d.%m.%Y")
        parsed = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        suffix = parsed.strftime(" %Z") if parsed.tzname() else ""
        return parsed.strftime("%d.%m.%Y, %H:%M") + suffix
    except ValueError:
        return str(value)


@app.template_filter("safe_calendar_html")
def safe_calendar_html(value):
    from .calendar_description import sanitize_calendar_html
    return sanitize_calendar_html(str(value or ""))


# Only routes that render a live camera feature receive camera permission.
# File-photo inputs and manual entry do not require a camera grant.
CAMERA_SCANNER_ENDPOINTS = frozenset({
    "inventory.index",
    "library.index",
    "kids_learning.hand_game",
    "federation_peer_admin.dashboard",
    "shopping.index",
    "site_visits.detail",
})


@app.after_request
def add_header(response):
    """Add caching headers for static assets when not in debug mode."""
    app.logger.debug(f"debugging ist {app.debug}")
    if request.endpoint == "service_worker":
        response.headers["Cache-Control"] = "no-cache"
        response.headers.pop("Expires", None)
    elif not app.debug and request.endpoint in {"static", "staticfile"} and (
        "text/css" in str(response.content_type)
        or "application/javascript" in str(response.content_type)
    ):
        then = datetime.datetime.now() + datetime.timedelta(minutes=5)
        response.headers["Cache-Control"] = "public,max-age=1000"
        response.headers["Expires"] = then.strftime("%a, %d %b %Y %H:%M:%S GMT")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    if request.endpoint in PRIVATE_READ_ALOUD_ENDPOINTS:
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
    hand_nav_camera = (
        request.endpoint == "documents.access_navigation_proof"
        and getattr(g, "hand_nav_camera_ready", False) is True
    )
    finance_scan_camera = (
        request.endpoint == "contact_audit.euer.finance.statement_scan_sample"
        and response.status_code == 200 and getattr(g, "finance_scan_camera_ready", False) is True
    )
    camera_policy = (
        "camera=(self)" if request.endpoint in CAMERA_SCANNER_ENDPOINTS or hand_nav_camera or finance_scan_camera
        else "camera=()"
    )
    display_policy = "display-capture=(self)" if request.blueprint == "screen" else "display-capture=()"
    syllable_mic = request.endpoint == "kids_learning.syllables" and response.status_code == 200
    microphone_policy = "microphone=(self)" if syllable_mic or request.endpoint in {
        "quick_share.index", "quick_share.create", "documents.transfer",
    } else "microphone=()"
    response.headers.setdefault("Permissions-Policy", f"{camera_policy}, {microphone_policy}, geolocation=(), {display_policy}")
    response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    response.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
    if request.is_secure:
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    untrusted_file = (
        request.endpoint in {"webdav.file_tree", "webdav.endpoint"}
        or request.endpoint in UNTRUSTED_PREVIEW_ENDPOINTS
    )
    if untrusted_file and request.method in {"GET", "HEAD"}:
        response.headers["Content-Security-Policy"] = "sandbox"
    else:
        policy = "default-src 'self'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'; object-src 'none'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; connect-src 'self'"
        if request.endpoint == "kids_learning.hand_game" or hand_nav_camera:
            # Local, pinned WASM only; no eval, cross-origin inference or iframe camera.
            policy = policy.replace("script-src 'self' 'unsafe-inline'", "script-src 'self' 'unsafe-inline' 'wasm-unsafe-eval'")
            policy = policy.replace("frame-ancestors 'self'", "frame-ancestors 'none'")
            policy += "; media-src 'self' blob:"
        # Private read-aloud uses only same-origin audio responses and transient object URLs.
        if request.endpoint in {
            "reader.open_book", "reader.open_text", "mail_reader.index", "contact_audit.eml_preview",
            "optional_setup.index", "kids_learning.index", "kids_learning.mini_games", "kids_learning.syllables",
            "kids_matching.matching", "kids_numbers.index",
        }:
            policy += "; media-src 'self' blob:"
        response.headers.setdefault("Content-Security-Policy", policy)
    return response


@app.route('/favicon.ico')
@app.route('/static/<path:dirname>/<path:filename>')
def staticfile(dirname="", filename=""):
    return download_file(static_dir,dirname,filename)


@app.get('/service-worker.js')
def service_worker():
    """Serve the worker at the origin root so it can control every app view."""
    response = send_from_directory(static_dir, "service-worker.js", mimetype="application/javascript")
    response.headers["Cache-Control"] = "no-cache"
    response.headers["Service-Worker-Allowed"] = "/"
    return response


@app.route('/<myFile>', methods=['GET', 'POST'])
@app.route('/<lang>/<myFile>', methods=['GET', 'POST'])
def index(myFile="index.html",lang=None):
    if lang is not None:
        g.current_lang = lang
    try:
        return renderwithbs4(myFile)
    except TemplateNotFound:
        abort(404)


@app.get('/')
def home():
    """Use the application dashboard as the entrypoint after authentication."""
    if getattr(g, "user", None) is None:
        return redirect(url_for("auth.login"))
    return redirect(url_for("documents.dashboard"))


if __name__ == '__main__':
    print("startup using flask internal or gunicorn3 -b :80 app ")
