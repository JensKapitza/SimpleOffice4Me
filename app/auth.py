import functools
import http.client
import json
import re
import secrets
import ssl
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from flask import Blueprint, abort, flash, g, redirect, render_template, request, session, url_for, current_app

from .login_qr import login_qr_targets
from . import marketplace_credentials as _marketplace
from .db import get_db
from .google_sync import sync_google_account
from .access_control import audit, has_feature
from .password_security import hash_password, password_needs_rehash, verify_password
from .settings_store import translate
from .security_controls import (
    clear_login_failures,
    login_retry_after,
    protect_value,
    record_login_failure,
    rotate_csrf_token,
    unprotect_value,
)

bp = Blueprint('auth', __name__, url_prefix='/auth')

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
GOOGLE_HTTP_URLS = frozenset({GOOGLE_TOKEN_URL, GOOGLE_USERINFO_URL})
MAX_GOOGLE_OAUTH_RESPONSE_BYTES = 2 * 1024 * 1024
DUMMY_PASSWORD_HASH = hash_password(secrets.token_urlsafe(32))


class _NoGoogleRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_GOOGLE_OPENER = build_opener(_NoGoogleRedirectHandler())


def _google_json_request(url: str, *, data: bytes | None = None, headers: dict[str, str] | None = None) -> dict:
    parsed = urlsplit(str(url or ""))
    if (
        url not in GOOGLE_HTTP_URLS
        or parsed.scheme != "https"
        or parsed.hostname not in {"oauth2.googleapis.com", "openidconnect.googleapis.com"}
        or parsed.port not in {None, 443}
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Google OAuth endpoint is not allowed")
    google_request = Request(url, data=data, headers={"Accept": "application/json", **(headers or {})})
    with _GOOGLE_OPENER.open(google_request, timeout=15) as response:
        declared = response.headers.get("Content-Length")
        if declared:
            try:
                length = int(declared)
            except (TypeError, ValueError) as exc:
                raise ValueError("Google OAuth returned invalid Content-Length") from exc
            if length < 0 or length > MAX_GOOGLE_OAUTH_RESPONSE_BYTES:
                raise ValueError("Google OAuth response is too large")
        raw = response.read(MAX_GOOGLE_OAUTH_RESPONSE_BYTES + 1)
    if len(raw) > MAX_GOOGLE_OAUTH_RESPONSE_BYTES:
        raise ValueError("Google OAuth response is too large")
    payload = json.loads(raw.decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("Google OAuth returned invalid JSON")
    return payload


def _registration_enabled() -> bool:
    """Allow registration until an administrator disables it persistently."""
    db = get_db()
    row = db.execute("SELECT enabled FROM registration_settings WHERE id=1").fetchone()
    return bool(row and row["enabled"])


def _google_config() -> dict[str, str] | None:
    client_id, client_secret = _marketplace.google_oauth_credentials()
    if not client_id or not client_secret:
        return None
    generated_redirect_uri = url_for("auth.google_callback", _external=True)
    explicit_redirect_uri = current_app.config.get("GOOGLE_OAUTH_REDIRECT_URI", "").strip()
    allowed_redirect_uris = current_app.config.get("GOOGLE_OAUTH_REDIRECT_URIS", ())
    redirect_uri = explicit_redirect_uri or generated_redirect_uri
    if not explicit_redirect_uri and generated_redirect_uri not in allowed_redirect_uris:
        callback_uris = [value for value in allowed_redirect_uris if value.rstrip("/").endswith("/auth/google/callback")]
        if len(callback_uris) == 1:
            redirect_uri = callback_uris[0]
    return {
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": redirect_uri,
    }


def _login_user(user) -> None:
    from .interface_language import login_language

    language = login_language(user, session)
    session.clear()
    if language:
        session["simpleoffice_language"] = language
    session['user_id'] = user['id']
    session['auth_version'] = user['auth_version']
    session.permanent = True
    rotate_csrf_token()


def _google_username(db, email: str) -> str:
    base = re.sub(r"[^a-z0-9_.-]+", "-", email.split("@", 1)[0].casefold()).strip("-._") or "google-user"
    candidate = base
    number = 2
    while db.execute("SELECT 1 FROM user WHERE username = ?", (candidate,)).fetchone() is not None:
        candidate = f"{base}-{number}"
        number += 1
    return candidate


@bp.route('/register', methods=('GET', 'POST'))
def register():
    db = get_db()
    account_count = db.execute("SELECT COUNT(*) FROM user").fetchone()[0]
    public_registration = _registration_enabled()
    current_admin = getattr(g, "user", None) is not None and bool(g.user["is_admin"])
    if account_count and not public_registration and not current_admin:
        abort(403, description=translate(_session_language(), "auth.error.registration_closed"))
    if account_count and not current_admin:
        return redirect(url_for('account_requests.new'))
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '')
        error = None

        if not username:
            error = translate(_session_language(), "auth.error.missing_username")
        elif not password:
            error = translate(_session_language(), "auth.error.missing_password")
        elif len(password) < 12:
            error = translate(_session_language(), "auth.error.pw_short")
        elif len(password) > 128:
            error = translate(_session_language(), "auth.error.pw_long")
        elif db.execute(
            'SELECT id FROM user WHERE username = ?', (username,)
        ).fetchone() is not None:
            error = translate(_session_language(), "auth.error.name_taken")

        if error is None:
            # Hash before taking the write lock. Admission and bootstrap role
            # selection must see the same serialized account state as INSERT.
            password_hash = hash_password(password)
            db.execute("BEGIN IMMEDIATE")
            try:
                # Do not call _registration_enabled() here: its commit would release
                # the BEGIN IMMEDIATE lock before the bootstrap role is assigned.
                enabled = db.execute("SELECT enabled FROM registration_settings WHERE id=1").fetchone()
                if not current_admin and enabled is not None and not bool(enabled[0]):
                    abort(403, description=translate(_session_language(), "auth.error.registration_closed"))
                # The pre-lock account count is advisory only. Concurrent bootstrap
                # requests must not create a second active user without approval.
                first_user = db.execute("SELECT COUNT(*) FROM user").fetchone()[0] == 0
                if not first_user and not current_admin:
                    return redirect(url_for('account_requests.new'), code=303)
                if db.execute('SELECT id FROM user WHERE username = ?', (username,)).fetchone() is not None:
                    error = translate(_session_language(), "auth.error.name_taken")
                else:
                    db.execute(
                        'INSERT INTO user (username, password, is_admin, created_at, updated_at) VALUES (?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)',
                        (username, password_hash, int(first_user)),
                    )
                    db.commit()
                    return redirect(url_for('auth.login'))
            finally:
                if db.in_transaction:
                    db.rollback()

        flash(error)

    return render_template('auth/register.html', google_enabled=_google_config() is not None)


def _session_language() -> str:
    """Interface language for anonymous and logged-in sessions (validated)."""
    from .interface_language import supported_language

    return supported_language(getattr(g, "language", None)) or supported_language(session.get("simpleoffice_language")) or "en"


def _login_view():
    view = request.args.get("view")
    return view if view in ("clock", "project-clock") else None


@bp.post('/language')
def set_session_language():
    """Public session-language switch for the login page (no login needed)."""
    from .interface_language import save_account_language, supported_language

    language = supported_language(request.form.get("language"))
    if language:
        save_account_language(getattr(g, "user", None), language)
        session.pop("simpleoffice_language_logout_hint", None)
        session["simpleoffice_language"] = language
    return redirect(url_for('auth.login', view=_login_view()))


@bp.route('/login', methods=('GET', 'POST'))
def login():
    login_view = _login_view()
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '')
        db = get_db()
        error = None
        client_ip = request.remote_addr or "unknown"
        retry_after = login_retry_after(db, username, client_ip)
        if retry_after:
            audit("login", "session", outcome="throttled")
            flash(translate(_session_language(), "auth.error.throttled"))
            return render_template(
                'auth/login.html', google_enabled=_google_config() is not None, login_view=login_view,
                registration_enabled=_registration_enabled(),
                login_qr_targets=login_qr_targets(),
                bootstrap_registration=get_db().execute("SELECT COUNT(*) FROM user").fetchone()[0] == 0,
            ), 429, {"Retry-After": str(retry_after)}
        user = db.execute(
            'SELECT * FROM user WHERE username = ?', (username,)
        ).fetchone()
        stored_hash = user['password'] if user is not None else DUMMY_PASSWORD_HASH
        password_valid = verify_password(stored_hash, password)

        if user is None or not password_valid:
            error = translate(_session_language(), "auth.error.invalid")
        elif user['is_disabled']:
            error = translate(_session_language(), "auth.error.disabled")

        if error is None:
            if password_needs_rehash(user['password']):
                db.execute(
                    'UPDATE user SET password = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?',
                    (hash_password(password), user['id']),
                )
                db.commit()
                user = db.execute('SELECT * FROM user WHERE id = ?', (user['id'],)).fetchone()
            clear_login_failures(db, username, client_ip)
            _login_user(user)
            audit("login", "session", outcome="success", actor=user)
            if login_view == "clock":
                return redirect(url_for("personnel.index", pwa="clock"))
            if login_view == "project-clock":
                return redirect(url_for("documents.personal_project_clock"))
            return redirect(url_for('home'))

        record_login_failure(db, username, client_ip)
        audit("login", "session", outcome="denied")
        flash(error)

    return render_template(
        'auth/login.html', google_enabled=_google_config() is not None, login_view=login_view,
        registration_enabled=_registration_enabled(),
        login_qr_targets=login_qr_targets(),
        bootstrap_registration=get_db().execute("SELECT COUNT(*) FROM user").fetchone()[0] == 0,
    )


@bp.get('/google')
def google_login():
    # Keep a local destination option with the one-time OAuth state.
    clock_return = request.args.get("view") == "clock"
    session.pop("google_oauth_clock_return", None)
    config = _google_config()
    if config is None:
        flash(translate(_session_language(), "auth.error.google_missing"))
        return redirect(url_for('auth.login'))
    state = secrets.token_urlsafe(32)
    session['google_oauth_state'] = state
    if clock_return:
        session["google_oauth_clock_return"] = True
    parameters = {
        'client_id': config['client_id'], 'redirect_uri': config['redirect_uri'], 'response_type': 'code',
        'scope': 'openid email profile https://www.googleapis.com/auth/contacts.readonly https://www.googleapis.com/auth/calendar.readonly',
        'state': state, 'prompt': 'select_account', 'access_type': 'offline', 'include_granted_scopes': 'true',
    }
    return redirect(f"{GOOGLE_AUTH_URL}?{urlencode(parameters)}")


@bp.get('/google/callback')
def google_callback():
    expected_state = session.pop('google_oauth_state', '')
    clock_return = session.pop("google_oauth_clock_return", False) is True
    received_state = request.args.get('state', '')
    verified_state = bool(expected_state and secrets.compare_digest(expected_state, received_state))
    if request.args.get('error'):
        flash('Google-Anmeldung wurde abgebrochen.')
        if verified_state and clock_return:
            return redirect(url_for("auth.login", view="clock"))
        return redirect(url_for('auth.login'))
    code = request.args.get('code', '')
    config = _google_config()
    if not config or not code or not verified_state:
        flash('Google-Anmeldung konnte nicht sicher geprüft werden.')
        return redirect(url_for('auth.login'))
    try:
        body = urlencode({
            'code': code, 'client_id': config['client_id'], 'client_secret': config['client_secret'],
            'redirect_uri': config['redirect_uri'], 'grant_type': 'authorization_code',
        }).encode('utf-8')
        token = _google_json_request(
            GOOGLE_TOKEN_URL,
            data=body,
            headers={'Content-Type': 'application/x-www-form-urlencoded'},
        )
        access_token = str(token.get('access_token', ''))
        if not access_token:
            raise ValueError('Google did not return an access token')
        profile = _google_json_request(
            GOOGLE_USERINFO_URL,
            headers={'Authorization': f'Bearer {access_token}'},
        )
        subject = str(profile.get('sub', '')).strip()
        email = str(profile.get('email', '')).strip().casefold()
        if not subject or not email or profile.get('email_verified') is not True:
            raise ValueError('Google account has no verified email address')
    except Exception:
        current_app.logger.exception('Google OAuth callback failed')
        flash('Google-Anmeldung ist fehlgeschlagen. Bitte erneut versuchen.')
        return redirect(url_for('auth.login'))

    db = get_db()
    identity = db.execute('SELECT user.* FROM oauth_identity JOIN user ON user.id = oauth_identity.user_id WHERE provider = ? AND subject = ?', ('google', subject)).fetchone()
    created = False
    if identity is None:
        password_hash = hash_password(secrets.token_urlsafe(32))
        db.execute("BEGIN IMMEDIATE")
        # Another callback may have provisioned this subject while hashing or
        # waiting for the lock; reuse it rather than granting another identity.
        identity = db.execute('SELECT user.* FROM oauth_identity JOIN user ON user.id = oauth_identity.user_id WHERE provider = ? AND subject = ?', ('google', subject)).fetchone()
    if identity is None:
        account_count = db.execute("SELECT COUNT(*) FROM user").fetchone()[0]
        if account_count and not current_app.config.get("GOOGLE_OAUTH_AUTO_PROVISION") and not current_app.testing:
            db.rollback()
            audit("google_login", "session", outcome="denied")
            flash("Dieses Google-Konto ist noch nicht freigegeben. Bitte einen Administrator kontaktieren.")
            return redirect(url_for('auth.login'))
        username = _google_username(db, email)
        first_user = account_count == 0
        db.execute('INSERT INTO user (username, password, display_name, email, avatar_url, profile_source, profile_updated_at, is_admin, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)', (username, password_hash, str(profile.get('name', '')).strip(), email, str(profile.get('picture', '')).strip(), 'google', int(first_user)))
        identity = db.execute('SELECT * FROM user WHERE username = ?', (username,)).fetchone()
        created = True
        db.execute('INSERT INTO oauth_identity (provider, subject, user_id, email) VALUES (?, ?, ?, ?)', ('google', subject, identity['id'], email))
    db.execute('UPDATE user SET display_name = ?, email = ?, avatar_url = ?, profile_source = ?, profile_updated_at = CURRENT_TIMESTAMP WHERE id = ?', (str(profile.get('name', '')).strip(), email, str(profile.get('picture', '')).strip(), 'google', identity['id']))
    identity = db.execute('SELECT * FROM user WHERE id = ?', (identity['id'],)).fetchone()
    if identity['is_disabled']:
        db.rollback()
        audit("google_login", "session", outcome="denied")
        flash('Dieses Konto ist gesperrt. Bitte einen Administrator kontaktieren.')
        return redirect(url_for('auth.login'))
    expires_at = (datetime.now(timezone.utc) + timedelta(seconds=int(token.get('expires_in', 0) or 0))).isoformat()
    previous = db.execute('SELECT refresh_token FROM oauth_token WHERE provider = ? AND user_id = ?', ('google', identity['id'])).fetchone()
    previous_refresh = unprotect_value(str(previous['refresh_token'] or ''), "google-oauth") if previous else ''
    refresh_token = str(token.get('refresh_token', '')).strip() or previous_refresh
    db.execute('INSERT INTO oauth_token (provider, user_id, access_token, refresh_token, expires_at, scopes, updated_at) VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP) ON CONFLICT(provider, user_id) DO UPDATE SET access_token = excluded.access_token, refresh_token = excluded.refresh_token, expires_at = excluded.expires_at, scopes = excluded.scopes, updated_at = CURRENT_TIMESTAMP', ('google', identity['id'], protect_value(access_token, "google-oauth"), protect_value(refresh_token, "google-oauth"), expires_at, str(token.get('scope', ''))))
    db.commit()
    try:
        synced = sync_google_account(access_token, identity['username'], subject)
        flash(f"Google-Daten abgeglichen: {synced['contacts']} Kontakte, {synced['events']} Termine aus {synced['calendars']} Kalendern.")
    except Exception:
        current_app.logger.exception('Google data sync failed')
        flash('Google-Anmeldung erfolgreich; Kontakt- und Kalenderimport wird beim nächsten Google-Login erneut versucht.')
    _login_user(identity)
    audit("google_login", "session", outcome="success", actor=identity)
    flash('Konto mit Google erstellt und angemeldet.' if created else 'Mit Google angemeldet.')
    if clock_return:
        return redirect(url_for("personnel.index", pwa="clock"))
    return redirect(url_for('home'))

@bp.before_app_request
def load_logged_in_user():
    user_id = session.get('user_id')

    if user_id is None:
        g.user = None
    else:
        user = get_db().execute(
            'SELECT * FROM user WHERE id = ?', (user_id,)
        ).fetchone()
        if user is not None and session.get('auth_version') is None:
            session['auth_version'] = user['auth_version']
        if user is None or user['is_disabled'] or session.get('auth_version') != user['auth_version']:
            session.clear()
            g.user = None
        else:
            g.user = user


FEATURE_BLUEPRINTS = {
    "documents": "documents", "calendar": "documents", "contacts": "documents",
    "fritzbox_contacts": "contacts",
    "mail_routes": "mail", "mail_client": "mail", "contact_audit": "contacts", "webdav": "webdav",
    "tasks": "projects", "datalogger": "datalogger",
    "library": "documents", "inventory": "documents", "shopping": "documents",
    "mail_reader": "mail", "mail_index": "mail",
    "mail_reader_cases": "mail", "sms_archive": "mail",
    "mail_keywords": "mail", "mail_handover": "mail",
}


@bp.app_context_processor
def feature_permission_context():
    from .capture_inbox_store import photo_role_label

    return {
        "feature_enabled": lambda feature: has_feature(g.get("user"), feature),
        "photo_role_label": photo_role_label,
    }


def feature_for_endpoint(endpoint: str) -> str | None:
    """Return the existing server-side feature gate for a route."""
    blueprint = endpoint.split(".", 1)[0]
    feature = FEATURE_BLUEPRINTS.get(blueprint)
    if blueprint == "documents":
        leaf = endpoint.split(".", 1)[-1]
        if leaf.startswith(("calendar", "caldav", "itip", "google_calendar")):
            feature = "calendar"
        elif leaf.startswith(("contact", "carddav")):
            feature = "contacts"
        elif leaf.startswith(("project", "time_")):
            feature = "projects"
        elif leaf.startswith(("replication", "sync")):
            feature = "sync"
        elif leaf.startswith(("webdav", "dav_")):
            feature = "webdav"
    return feature


@bp.before_app_request
def enforce_feature_permission():
    if g.get("user") is None:
        return None
    feature = feature_for_endpoint(request.endpoint or "")
    if feature and not has_feature(g.user, feature):
        abort(403, description="Diese Funktion wurde für Ihr Konto gesperrt.")
    return None


@bp.route('/logout', methods=('GET', 'POST'))
def logout():
    if request.method == 'GET' and not current_app.testing:
        abort(405)
    from .interface_language import account_language, supported_language
    language = account_language(getattr(g, "user", None)) or supported_language(session.get("simpleoffice_language"))
    session.clear()
    if language:
        session["simpleoffice_language"] = language
        session["simpleoffice_language_logout_hint"] = True
    return redirect(url_for('home'))


def login_required(view):
    @functools.wraps(view)
    def wrapped_view(**kwargs):
        if g.user is None:
            if request.method == "GET" and request.endpoint == "documents.personal_project_clock":
                return redirect(url_for("auth.login", view="project-clock"))
            if request.endpoint == "personnel.index" and request.args.get("pwa") == "clock":
                return redirect(url_for("auth.login", view="clock"))
            return redirect(url_for('auth.login'))

        return view(**kwargs)

    return wrapped_view


@bp.route('/profile', methods=('GET', 'POST'))
@login_required
def profile():
    return redirect(url_for('documents.settings'))


@bp.after_request
def prevent_login_cache(response):
    if request.endpoint == "auth.login":
        response.cache_control.no_store = True
    return response
