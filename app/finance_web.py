"""Web UI for finance accounts and safe bank statement import."""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import time
from pathlib import Path
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from datetime import date, datetime
from urllib.parse import urlsplit
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flask import Blueprint, abort, current_app, flash, g, make_response, redirect, render_template, request, url_for

from .access_control import has_feature
from .auth import login_required
from .access_control import audit, is_admin
from .db import get_db
from .document_store import CONTROL_DIR
from .settings_store import (
    DEFAULT_BANK_BROWSER_TIMEOUT_SECONDS,
    DEFAULT_FINANCE_IMPORT_LIMIT_BYTES,
    DEFAULT_FINANCE_STAGING_TTL_SECONDS,
    MAX_FINANCE_IMPORT_LIMIT_BYTES,
    MAX_FINANCE_STAGING_TTL_SECONDS,
    MAX_BANK_BROWSER_TIMEOUT_SECONDS,
    MIN_FINANCE_IMPORT_LIMIT_BYTES,
    MIN_FINANCE_STAGING_TTL_SECONDS,
    MIN_BANK_BROWSER_TIMEOUT_SECONDS,
    SettingsStore,
)
from .finance_statements import FinanceStatementImporter
from .finance_store import FinanceStore
from .finance_fints import (
    FinTSAuthenticationRequired,
    FinTSFeatureUnavailable,
    FinTSUnavailable,
    discover_accounts_with_capabilities,
)
from .finance_fints_balances import fetch_balance
from .finance_fints_sync import FinTSSyncService
from .finance_browser_download import capture_santander_statement
from .finance_match_adapters import proposals_for_transaction
from .safe_paths import safe_filename
from .translations import translate

bp = Blueprint("finance", __name__, url_prefix="/finances")


def _root() -> Path:
    return Path(current_app.config["DOCUMENT_ROOT"]).expanduser().resolve()


def _actor() -> str:
    return str(g.user["username"])


def _local_today_iso() -> str:
    timezone_name = SettingsStore(_root()).settings().get("interface", {}).get("timezone", "Europe/Berlin")
    try:
        zone = ZoneInfo(str(timezone_name or "Europe/Berlin"))
    except (ZoneInfoNotFoundError, ValueError):
        zone = ZoneInfo("Europe/Berlin")
    return datetime.now(zone).date().isoformat()


def _store() -> FinanceStore:
    return FinanceStore(_root())


def _stage_dir(actor: str) -> Path:
    owner = hashlib.sha256(actor.encode("utf-8")).hexdigest()
    path = _root() / CONTROL_DIR / "finance-import-staging" / owner
    path.mkdir(parents=True, exist_ok=True)
    return path


def _cleanup_staging(actor: str, ttl_seconds: int | None = None) -> None:
    ttl = ttl_seconds if ttl_seconds is not None else _finance_controls()[1]
    cutoff = time.time() - ttl
    for path in _stage_dir(actor).glob("*.bin"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
        except OSError:
            continue


def _stage_upload(data: bytes, actor: str) -> str:
    if not data:
        raise ValueError("Kontoauszug ist leer")
    max_bytes = _finance_controls()[0]
    if len(data) > max_bytes:
        raise ValueError(f"Kontoauszug ist größer als {max_bytes // (1024 * 1024)} MiB")
    digest = hashlib.sha256(data).hexdigest()
    directory = _stage_dir(actor)
    target = directory / f"{digest}.bin"
    if not target.exists():
        temp = directory / f".{digest}.{os.getpid()}.tmp"
        with temp.open("wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, target)
    return digest


def _read_stage(token: str, actor: str) -> bytes:
    if len(token) != 64 or any(char not in "0123456789abcdef" for char in token):
        raise ValueError("Import-Token ist ungültig")
    path = _stage_dir(actor) / f"{token}.bin"
    try:
        info = path.stat()
        max_bytes, ttl_seconds = _finance_controls()
        if info.st_mtime < time.time() - ttl_seconds:
            path.unlink(missing_ok=True)
            raise ValueError("Importvorschau ist abgelaufen; Datei bitte erneut auswählen")
        if info.st_size > max_bytes:
            raise ValueError("Zwischengespeicherter Kontoauszug überschreitet das Importlimit")
        with path.open("rb") as handle:
            data = handle.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise ValueError("Zwischengespeicherter Kontoauszug überschreitet das Importlimit")
    except ValueError:
        raise
    except OSError as exc:
        raise ValueError("Importvorschau ist abgelaufen; Datei bitte erneut auswählen") from exc
    if hashlib.sha256(data).hexdigest() != token:
        raise ValueError("Zwischengespeicherter Kontoauszug ist beschädigt")
    return data


def _bank_booking_view(store, actor, selected):
    start, end = (request.args.get(field, "").strip() for field in ("booking_from", "booking_to"))
    raw_page = request.args.get("booking_page", "1")
    view = {"start": start[:10], "end": end[:10], "page": 1, "more": False, "invalid": False}
    if not selected:
        return [], view
    try:
        if any(value and (len(value) != 10 or date.fromisoformat(value).isoformat() != value) for value in (start, end)):
            raise ValueError
        if start and end and start > end:
            raise ValueError
        if not raw_page.isascii() or not raw_page.isdecimal() or not 1 <= len(raw_page) <= 5:
            raise ValueError
        page = int(raw_page)
        if page < 1:
            raise ValueError
    except ValueError:
        view["invalid"] = True
        return [], view
    size = 100
    rows = store.bank_transactions(selected, actor, limit=size + 1, offset=(page - 1) * size,
                                   booking_from=start, booking_to=end)
    view.update(page=page, more=len(rows) > size)
    return rows[:size], view


@bp.get("")
@login_required
def index():
    from .finance_mapping_hints import suggest_unmapped_connections

    actor = _actor()
    import_limit, staging_ttl = _finance_controls()
    _cleanup_staging(actor, staging_ttl)
    store = _store()
    accounts = store.accounts(actor)
    obligations = store.obligations(actor, active_only=False)
    connections = store.bank_connections(actor)
    bank_account_mappings = {
        connection["connection_id"]: store.bank_account_mappings(connection["connection_id"], actor)
        for connection in connections
    }
    selected = request.args.get("account_id", "").strip()
    if selected and selected not in {row["account_id"] for row in accounts}:
        selected = ""
    transactions, booking_view = _bank_booking_view(store, actor, selected)
    return render_template(
        "finance/index.html",
        accounts=accounts,
        obligations=obligations,
        today_iso=_local_today_iso(),
        bank_connections=connections,
        bank_account_mappings=bank_account_mappings,
        selected_account_id=selected,
        transactions=transactions,
        booking_view=booking_view,
        mapping_hints=suggest_unmapped_connections(connections, bank_account_mappings),
        bank_browser_enabled=_bank_browser_setting(),
        bank_browser_timeout_seconds=_bank_browser_timeout_seconds(),
        statement_import_limit_mib=import_limit // (1024 * 1024),
        statement_staging_ttl_hours=staging_ttl // (60 * 60),
        local_bank_browser_enabled=_local_bank_browser_enabled(),
        bank_browser_admin=is_admin(g.user),
    )


@bp.post("/accounts")
@login_required
def create_account():
    try:
        account = _store().create_account(request.form.to_dict(), _actor())
    except ValueError as exc:
        flash(translate(g.language, "finweb.account.create.failed").format(exc=exc))
        return redirect(url_for(".index"))
    flash(translate(g.language, "finweb.account.created").format(name=account['name']))
    return redirect(url_for(".index", account_id=account["account_id"]))


def _obligation_form_values() -> dict[str, Any]:
    values = request.form.to_dict()
    try:
        amount = Decimal(str(values.pop("amount", "")).strip().replace(" ", "").replace(",", "."))
        cents = int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("Betrag muss eine gültige Zahl sein") from exc
    values["amount_cents"] = cents
    return values


@bp.post("/obligations")
@login_required
def create_obligation():
    try:
        obligation = _store().create_obligation(_obligation_form_values(), _actor())
    except ValueError as exc:
        flash(f"Regelmäßigen Posten nicht gespeichert: {exc}")
        return redirect(url_for(".index") + "#obligations")
    flash(f"Regelmäßiger Posten „{obligation['name']}“ wurde gespeichert.")
    return redirect(url_for(".index") + "#obligations")


@bp.post("/obligations/<obligation_id>")
@login_required
def update_obligation(obligation_id: str):
    try:
        obligation = _store().update_obligation(obligation_id, _obligation_form_values(), _actor())
    except ValueError as exc:
        flash(f"Regelmäßigen Posten nicht geändert: {exc}")
        return redirect(url_for(".index") + "#obligations")
    flash(f"Änderungen für „{obligation['name']}“ gespeichert.")
    return redirect(url_for(".index") + "#obligations")


@bp.post("/obligations/<obligation_id>/active")
@login_required
def set_obligation_active(obligation_id: str):
    active = request.form.get("active") == "1"
    try:
        _store().set_obligation_active(obligation_id, active, _actor())
    except ValueError as exc:
        flash(f"Status nicht geändert: {exc}")
    else:
        flash("Regelmäßiger Posten aktiviert." if active else "Regelmäßiger Posten pausiert.")
    return redirect(url_for(".index") + "#obligations")


def _bank_browser_setting() -> bool:
    """Read the persistent setting and migrate the earlier draft table once."""
    settings = SettingsStore(_root())
    values = settings.settings()
    enabled = values["finance"].get("bank_browser_enabled", True)
    if _has_persisted_bank_browser_setting(settings):
        return enabled is True

    db = get_db()
    legacy_table = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        ("finance_ui_settings",),
    ).fetchone()
    if legacy_table:
        row = db.execute(
            "SELECT value FROM finance_ui_settings WHERE name=?",
            ("bank_browser_enabled",),
        ).fetchone()
        if row and row["value"] in {"0", "1"}:
            enabled = row["value"] == "1"
            settings.save({"finance": {"bank_browser_enabled": enabled}}, "system-migration")
            audit(
                "finance_bank_browser_setting_migrated",
                "settings",
                "finance.bank_browser_enabled",
                detail={"enabled": enabled, "source": "legacy_finance_ui_settings"},
            )
            return enabled
    return enabled is True


def _bank_browser_timeout_seconds() -> int:
    value = SettingsStore(_root()).settings()["finance"].get(
        "bank_browser_timeout_seconds", DEFAULT_BANK_BROWSER_TIMEOUT_SECONDS,
    )
    if (
        isinstance(value, int)
        and not isinstance(value, bool)
        and MIN_BANK_BROWSER_TIMEOUT_SECONDS <= value <= MAX_BANK_BROWSER_TIMEOUT_SECONDS
    ):
        return value
    current_app.logger.warning("Invalid persisted bank browser timeout; using default")
    return DEFAULT_BANK_BROWSER_TIMEOUT_SECONDS


def _finance_controls() -> tuple[int, int]:
    finance = SettingsStore(_root()).settings()["finance"]
    import_limit = finance.get("statement_import_limit_bytes", DEFAULT_FINANCE_IMPORT_LIMIT_BYTES)
    staging_ttl = finance.get("statement_staging_ttl_seconds", DEFAULT_FINANCE_STAGING_TTL_SECONDS)
    if (
        isinstance(import_limit, bool)
        or not isinstance(import_limit, int)
        or not MIN_FINANCE_IMPORT_LIMIT_BYTES <= import_limit <= MAX_FINANCE_IMPORT_LIMIT_BYTES
    ):
        current_app.logger.warning("Invalid persisted finance import limit; using default")
        import_limit = DEFAULT_FINANCE_IMPORT_LIMIT_BYTES
    if (
        isinstance(staging_ttl, bool)
        or not isinstance(staging_ttl, int)
        or not MIN_FINANCE_STAGING_TTL_SECONDS <= staging_ttl <= MAX_FINANCE_STAGING_TTL_SECONDS
    ):
        current_app.logger.warning("Invalid persisted finance staging TTL; using default")
        staging_ttl = DEFAULT_FINANCE_STAGING_TTL_SECONDS
    return import_limit, staging_ttl


def _has_persisted_bank_browser_setting(settings: SettingsStore) -> bool:
    try:
        stored = json.loads(settings.path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    finance = stored.get("finance") if isinstance(stored, dict) else None
    return isinstance(finance, dict) and "bank_browser_enabled" in finance


def _local_bank_browser_enabled() -> bool:
    address = request.remote_addr
    try:
        remote_is_loopback = bool(address and ipaddress.ip_address(address).is_loopback)
        hostname = urlsplit(f"//{request.host}").hostname or ""
        try:
            host_is_loopback = ipaddress.ip_address(hostname).is_loopback
        except ValueError:
            host_is_loopback = hostname.rstrip(".").casefold() == "localhost"
    except (TypeError, ValueError):
        return False
    # A local reverse proxy may make a remote request appear to come from
    # loopback while preserving its public host.
    return _bank_browser_setting() and remote_is_loopback and host_is_loopback


@bp.post("/settings/bank-browser")
@login_required
def update_bank_browser_setting():
    if not is_admin(g.user):
        abort(403)
    reset_defaults = request.form.get("reset") == "1"
    value = "1" if reset_defaults else request.form.get("enabled", "")
    if value not in {"0", "1"}:
        abort(400)
    enabled = value == "1"
    settings = SettingsStore(_root())
    current = settings.settings()
    timeout_raw = (
        str(DEFAULT_BANK_BROWSER_TIMEOUT_SECONDS)
        if reset_defaults else request.form.get("timeout_seconds")
    )
    if timeout_raw is None:
        timeout_seconds = _bank_browser_timeout_seconds()
    else:
        if len(timeout_raw) > 4 or not timeout_raw.isascii() or not timeout_raw.isdigit():
            abort(400)
        timeout_seconds = int(timeout_raw)
        if not MIN_BANK_BROWSER_TIMEOUT_SECONDS <= timeout_seconds <= MAX_BANK_BROWSER_TIMEOUT_SECONDS:
            abort(400)
    current_import_limit, current_staging_ttl = _finance_controls()
    import_limit_raw = (
        str(DEFAULT_FINANCE_IMPORT_LIMIT_BYTES // (1024 * 1024))
        if reset_defaults else request.form.get("import_limit_mib")
    )
    if import_limit_raw is None:
        import_limit = current_import_limit
    else:
        if len(import_limit_raw) > 2 or not import_limit_raw.isascii() or not import_limit_raw.isdigit():
            abort(400)
        import_limit = int(import_limit_raw) * 1024 * 1024
        if not MIN_FINANCE_IMPORT_LIMIT_BYTES <= import_limit <= MAX_FINANCE_IMPORT_LIMIT_BYTES:
            abort(400)
    staging_ttl_raw = (
        str(DEFAULT_FINANCE_STAGING_TTL_SECONDS // 3600)
        if reset_defaults else request.form.get("staging_ttl_hours")
    )
    if staging_ttl_raw is None:
        staging_ttl = current_staging_ttl
    else:
        if len(staging_ttl_raw) > 3 or not staging_ttl_raw.isascii() or not staging_ttl_raw.isdigit():
            abort(400)
        staging_ttl = int(staging_ttl_raw) * 60 * 60
        if not MIN_FINANCE_STAGING_TTL_SECONDS <= staging_ttl <= MAX_FINANCE_STAGING_TTL_SECONDS:
            abort(400)
    finance_settings = dict(current["finance"])
    changed = (
        finance_settings.get("bank_browser_enabled") is not enabled
        or finance_settings.get("bank_browser_timeout_seconds") != timeout_seconds
        or finance_settings.get("statement_import_limit_bytes") != import_limit
        or finance_settings.get("statement_staging_ttl_seconds") != staging_ttl
    )
    if changed:
        finance_settings["bank_browser_enabled"] = enabled
        finance_settings["bank_browser_timeout_seconds"] = timeout_seconds
        finance_settings["statement_import_limit_bytes"] = import_limit
        finance_settings["statement_staging_ttl_seconds"] = staging_ttl
        settings.save({"finance": finance_settings}, _actor())
        audit(
            "finance_bank_browser_setting_updated",
            "settings",
            "finance",
            detail={
                "enabled": enabled,
                "timeout_seconds": timeout_seconds,
                "import_limit_bytes": import_limit,
                "staging_ttl_seconds": staging_ttl,
                "reset_to_defaults": reset_defaults,
            },
        )
    flash(
        "Finanz- und Banking-Einstellungen auf Standardwerte zurückgesetzt."
        if reset_defaults else "Finanz- und Banking-Einstellungen gespeichert."
    )
    return redirect(url_for(".index"))


@bp.post("/bank-browser/santander")
@login_required
def santander_browser_download():
    if not is_admin(g.user) or not _local_bank_browser_enabled():
        abort(403)
    actor = _actor()
    try:
        timeout = _bank_browser_timeout_seconds()
        result = capture_santander_statement(timeout_seconds=timeout)
        preview = FinanceStatementImporter(_store()).preview(
            result.content,
            result.filename,
            actor,
            account_id=request.form.get("account_id", "").strip(),
        )
        token = _stage_upload(result.content, actor)
        return render_template(
            "finance/statement_preview.html",
            preview=preview,
            stage_token=token,
            filename=result.filename,
            accounts=_store().accounts(actor),
        )
    except (ValueError, RuntimeError, TimeoutError, OSError) as exc:
        # Do not show provider exception bodies that might contain sensitive data.
        current_app.logger.warning("Local bank browser export failed: %s", type(exc).__name__)
        flash("Santander-Export fehlgeschlagen oder abgebrochen. Bitte Browser, Freigabe und Export prüfen.")
        return redirect(url_for(".index"))


@bp.post("/statements/preview")
@login_required
def statement_preview():
    upload = request.files.get("statement")
    if upload is None or not upload.filename:
        flash(translate(g.language, "finweb.statement.select"))
        return redirect(url_for(".index"))
    max_upload_bytes = _finance_controls()[0]
    data = upload.stream.read(max_upload_bytes + 1)
    if len(data) > max_upload_bytes:
        flash(translate(g.language, "finweb.statement.too.large").format(
            limit_mib=max_upload_bytes // (1024 * 1024)))
        return redirect(url_for(".index"))
    actor = _actor()
    filename = safe_filename(upload.filename, fallback="kontoauszug", max_length=240)
    try:
        token = _stage_upload(data, actor)
        preview = FinanceStatementImporter(_store()).preview(
            data,
            filename,
            actor,
            account_id=request.form.get("account_id", "").strip(),
        )
    except ValueError as exc:
        flash(translate(g.language, "finweb.statement.read.failed").format(exc=exc))
        return redirect(url_for(".index"))
    return render_template(
        "finance/statement_preview.html",
        preview=preview,
        stage_token=token,
        filename=filename,
        accounts=_store().accounts(actor),
    )


@bp.route("/statements/scan-sample", methods=("GET", "POST"))
@login_required
def statement_scan_sample():
    from .finance_scan_group_rules import apply_group_examples
    from .finance_scan_profiles import FolderScanProfiles
    from .finance_scan_sample import render_scan_sample, SCAN_SAMPLE_LIMIT_BYTES
    from .finance_scan_sample import SCAN_SAMPLE_SLOT
    from .private_read_aloud import ReadAloudError

    profiles = FolderScanProfiles(_root())
    owner = _scan_profile_owner()

    def show(*, result=None, error="", status=200, applied=None):
        folders = []
        try:
            targets = profiles.targets(owner)
        except (OSError, ValueError):
            targets = ()
            error = error or "profiles"
        for item in targets:
            try:
                current = profiles.read(owner, item.folder_id, item.folder_id)
            except (OSError, ValueError):
                error = error or "profiles"
            else:
                folders.append((item, current.version if current else 0))
        return _private_finance_response(make_response(
            render_template("finance/scan_sample.html", result=result, error=error, folders=folders, applied=applied), status,
        ))

    if request.method == "GET":
        return show()
    files = request.files.getlist("sample")
    pages = request.form.getlist("page")
    if len(files) != 1 or len(pages) > 1 or set(request.files) != {"sample"}:
        return show(error="invalid", status=400)
    selections = request.form.getlist("compare_folder")
    if len(selections) > 1:
        return show(error="invalid", status=400)
    selection = selections[0] if selections else ""
    comparison = None
    if selection:
        if len(selection) != 32 or any(ch not in "0123456789abcdef" for ch in selection):
            return show(error="unknown_profile", status=404)
        try:
            target = next((item for item in profiles.targets(owner) if item.folder_id == selection), None)
            revision = profiles.read(owner, selection, selection) if target else None
        except (OSError, ValueError):
            return show(error="profiles", status=503)
        if revision is None:
            return show(error="unknown_profile", status=404)
        comparison = (target, revision)
    upload = files[0]
    page_value = pages[0] if pages else "1"
    if upload is None or not upload.filename or not (
        page_value.isascii() and page_value.isdecimal() and len(page_value) <= 3
        and 1 <= int(page_value) <= 100
    ):
        return show(error="invalid", status=400)
    limit = min(_finance_controls()[0], SCAN_SAMPLE_LIMIT_BYTES)
    payload = upload.stream.read(limit + 1)
    if len(payload) > limit:
        return show(error="large", status=413)
    if not payload.startswith(b"%PDF-"):
        return show(error="invalid", status=400)
    if not SCAN_SAMPLE_SLOT.acquire(blocking=False):
        return show(error="busy", status=503)
    try:
        sample = render_scan_sample(payload, int(page_value), language=g.language)
    except ReadAloudError as exc:
        return show(error="busy" if exc.status == 503 else "unreadable", status=exc.status)
    except (OSError, ValueError):
        return show(error="unreadable", status=422)
    finally:
        SCAN_SAMPLE_SLOT.release()
    applied = None
    if comparison:
        target, revision = comparison
        groups = apply_group_examples(revision.layout, sample.regions)
        applied = (target.label, revision.version, groups)
    return show(result=sample, applied=applied)


def _scan_profile_owner() -> str:
    return f"user:{int(g.user['id'])}"


@bp.post("/statements/scan-profile")
@login_required
def statement_scan_profile():
    from .finance_scan_profiles import FolderScanProfileConflict, FolderScanProfiles, parse_scan_profile_json

    owner = _scan_profile_owner()
    profiles = FolderScanProfiles(_root())
    new_label = request.form.get("new_folder", "").strip()
    folder_id = request.form.get("folder_id", "").strip()
    expected = request.form.get("expected_version", "0").strip()
    raw = request.form.get("layout", "")
    if (bool(new_label) == bool(folder_id) or not raw or len(raw.encode("utf-8")) > 64 * 1024
            or not expected.isascii() or not expected.isdecimal() or len(expected) > 2
            or (new_label and expected != "0")):
        abort(400)
    try:
        if folder_id and folder_id not in {item.folder_id for item in profiles.targets(owner)}:
            abort(404)
        # Validate layout before creating a destination.
        layout = parse_scan_profile_json(raw)
        if new_label:
            folder_id = profiles.create_target(owner, new_label).folder_id
        revision = profiles.save(owner, folder_id, folder_id, layout, expected_version=int(expected))
    except FolderScanProfileConflict:
        message = ("The folder template changed. Reopen the sample before saving again." if g.language == "en"
                   else "Die Ordnervorlage wurde geändert. Öffne das Muster erneut, bevor du speicherst.")
        return _private_finance_response(make_response(message, 409))
    except (ValueError, RecursionError):
        abort(400)
    except OSError:
        abort(503)
    flash(f"Template revision {revision.version} saved." if g.language == "en"
          else f"Ordnervorlage Version {revision.version} gespeichert.")
    return redirect(url_for(".statement_scan_sample"), code=303)


@bp.post("/statements/commit")
@login_required
def statement_commit():
    actor = _actor()
    token = request.form.get("stage_token", "").strip().casefold()
    filename = safe_filename(request.form.get("filename", "kontoauszug"), fallback="kontoauszug", max_length=240)
    try:
        data = _read_stage(token, actor)
        result = FinanceStatementImporter(_store()).commit(
            data,
            filename,
            actor,
            account_id=request.form.get("account_id", "").strip(),
            statement_index=int(request.form.get("statement_index", "0")),
        )
    except (ValueError, TypeError) as exc:
        flash(translate(g.language, "finweb.statement.import.failed").format(exc=exc))
        return redirect(url_for(".index"))
    account = result.get("account") or {}
    if result["status"] == "already_imported":
        flash(translate(g.language, "finweb.statement.already.imported"))
    else:
        flash(
            translate(g.language, "finweb.statement.imported").format(
                created=result['created'], existing=result['existing'],
                dups=result['possible_duplicates'])
        )
    return redirect(url_for(".index", account_id=account.get("account_id", request.form.get("account_id", ""))))


@bp.post("/bank-connections")
@login_required
def create_bank_connection():
    values = request.form.to_dict()
    for key in ("pin", "tan", "password", "secret"):
        values.pop(key, None)
    try:
        connection = _store().save_bank_connection(values, _actor())
        flash(translate(g.language, "finweb.bank.saved"))
        return redirect(url_for(".index", connection_id=connection["connection_id"]))
    except ValueError as exc:
        flash(translate(g.language, "finweb.bank.save.failed").format(exc=exc))
        return redirect(url_for(".index"))


@bp.post("/bank-connections/<connection_id>/discover")
@login_required
def discover_bank_accounts(connection_id: str):
    actor = _actor()
    pin = request.form.get("pin", "")
    try:
        store = _store()
        connection = store.bank_connection(connection_id, actor)
        remote_accounts, bank_capabilities = discover_accounts_with_capabilities(connection, pin)
        local_accounts = store.accounts(actor)
        suggestions = []
        for remote in remote_accounts:
            local = store.account_by_iban(remote.get("iban", ""), actor) if remote.get("iban") else None
            account_capabilities = bank_capabilities["accounts"].get(remote["remote_account_id"], {})
            account_capabilities = {
                feature: account_capabilities.get(feature)
                if account_capabilities.get(feature) is not None
                else bank_capabilities["read"][feature]
                for feature in ("balance", "transactions")
            }
            suggestions.append({"remote": remote, "local": local, "capabilities": account_capabilities})
        response = make_response(render_template(
            "finance/bank_discovery.html", connection=connection, suggestions=suggestions,
            accounts=local_accounts, bank_capabilities=bank_capabilities,
        ))
        response.headers["Cache-Control"] = "no-store"
        response.headers["Pragma"] = "no-cache"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response
    except FinTSAuthenticationRequired:
        flash(translate(g.language, "finweb.tan.discovery.required"))
        return redirect(url_for(".index"))
    except (ValueError, FinTSUnavailable) as exc:
        flash(translate(g.language, "finweb.accounts.fetch.failed").format(exc=exc))
        return redirect(url_for(".index"))
    finally:
        pin = ""


@bp.post("/bank-connections/<connection_id>/map-account")
@login_required
def map_bank_account(connection_id: str):
    actor = _actor()
    try:
        mapping = _store().map_remote_account(connection_id, request.form.get("remote_account_id", ""), request.form.get("account_id", ""), request.form.get("remote_iban", ""), actor)
        flash(translate(g.language, "finweb.account.mapped"))
        return redirect(url_for(".index", account_id=mapping["account_id"]))
    except ValueError as exc:
        flash(translate(g.language, "finweb.mapping.save.failed").format(exc=exc))
        return redirect(url_for(".index"))


@bp.post("/bank-connections/<connection_id>/balance")
@login_required
def read_bank_connection_balance(connection_id: str):
    actor = _actor()
    store = _store()
    try:
        connection = store.bank_connection(connection_id, actor)
        if str(connection.get("status", "")).casefold() == "disabled":
            abort(404)
        remote_account_id = str(request.form.get("remote_account_id", "")).strip()
        if not remote_account_id or len(remote_account_id) > 200:
            abort(404)
        mapping = next((
            item for item in store.bank_account_mappings(connection_id, actor)
            if item["remote_account_id"] == remote_account_id
        ), None)
        if mapping is None:
            abort(404)
    except ValueError:
        abort(404)

    pin = request.form.get("pin", "")
    try:
        balance = fetch_balance(connection, remote_account_id, pin)
    except FinTSAuthenticationRequired as exc:
        if exc.challenge_state:
            try:
                token = store.create_fints_challenge(connection_id, exc.challenge_state, actor)
            except ValueError:
                flash(translate(g.language, "finweb.tan.prepare.balance.failed"))
                return redirect(url_for(".index", account_id=mapping["account_id"]))
            return _balance_challenge_response(mapping, connection_id, token, exc.challenge_state)
        flash(translate(g.language, "finweb.tan.unsupported.statement"))
        return redirect(url_for(".index", account_id=mapping["account_id"]))
    except FinTSUnavailable as exc:
        flash(str(exc))
        return redirect(url_for(".index", account_id=mapping["account_id"]))
    except FinTSFeatureUnavailable as exc:
        flash(str(exc))
        return redirect(url_for(".index", account_id=mapping["account_id"]))
    except ValueError:
        flash(translate(g.language, "finweb.balance.fetch.failed"))
        return redirect(url_for(".index", account_id=mapping["account_id"]))
    except Exception as exc:
        current_app.logger.warning("FinTS balance read failed: %s", type(exc).__name__)
        flash(translate(g.language, "finweb.balance.fetch.insecure"))
        return redirect(url_for(".index", account_id=mapping["account_id"]))
    finally:
        pin = ""

    response = make_response(render_template(
        "finance/balance_report.html",
        account=mapping,
        balance=balance,
    ))
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@bp.post("/bank-connections/<connection_id>/balance/challenge")
@login_required
def continue_bank_connection_balance(connection_id: str):
    actor = _actor()
    store = _store()
    pin = request.form.get("pin", "")
    tan = request.form.get("tan", "")
    token = request.form.get("challenge_token", "")
    try:
        connection = store.bank_connection(connection_id, actor)
        challenge_state = store.consume_fints_challenge(token, connection_id, actor)
        mapping = next((
            item for item in store.bank_account_mappings(connection_id, actor)
            if item["remote_account_id"] == challenge_state["remote_account_id"]
        ), None)
        if mapping is None:
            raise ValueError("FinTS-SCA-Kontozuordnung ist nicht mehr verfügbar")
        balance = fetch_balance(
            connection,
            challenge_state["remote_account_id"],
            pin,
            challenge_state=challenge_state,
            tan=tan,
        )
    except FinTSAuthenticationRequired as exc:
        if exc.challenge_state and "mapping" in locals():
            try:
                next_token = store.create_fints_challenge(connection_id, exc.challenge_state, actor)
            except ValueError:
                flash(translate(g.language, "finweb.tan.expired.balance"))
                return redirect(url_for(".index"))
            return _balance_challenge_response(mapping, connection_id, next_token, exc.challenge_state)
        flash(translate(g.language, "finweb.tan.unsupported.retry"))
        return redirect(url_for(".index"))
    except FinTSFeatureUnavailable as exc:
        flash(str(exc))
        return redirect(url_for(".index"))
    except (ValueError, FinTSUnavailable):
        flash(translate(g.language, "finweb.tan.balance.retry"))
        return redirect(url_for(".index"))
    except Exception as exc:
        current_app.logger.warning("FinTS SCA continuation failed: %s", type(exc).__name__)
        flash(translate(g.language, "finweb.tan.resume.balance.failed"))
        return redirect(url_for(".index"))
    finally:
        pin = ""
        tan = ""
    response = make_response(render_template(
        "finance/balance_report.html", account=mapping, balance=balance,
    ))
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def _balance_challenge_response(mapping, connection_id: str, token: str, challenge_state: dict):
    response = make_response(render_template(
        "finance/balance_challenge.html",
        account=mapping,
        connection_id=connection_id,
        challenge_token=token,
        challenge_text=challenge_state["challenge_text"],
        decoupled=challenge_state["decoupled"],
    ))
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@bp.post("/bank-connections/<connection_id>/sync")
@login_required
def sync_bank_connection(connection_id: str):
    actor = _actor()
    store = _store()
    pin = request.form.get("pin", "")
    try:
        result = FinTSSyncService(store).sync_connection(connection_id, pin, actor)
        return _sync_report_response(result)
    except FinTSAuthenticationRequired as exc:
        store.update_bank_connection_status(connection_id, actor, "authentication_required", error=str(exc))
        if exc.challenge_state:
            try:
                token = store.create_fints_challenge(connection_id, exc.challenge_state, actor)
            except ValueError:
                flash(translate(g.language, "finweb.tan.prepare.sync.failed"))
                return redirect(url_for(".index"))
            return _transaction_sync_challenge_response(connection_id, token, exc.challenge_state)
        flash(str(exc))
    except FinTSFeatureUnavailable as exc:
        flash(str(exc))
        return redirect(url_for(".index"))
    except (FinTSUnavailable, ValueError) as exc:
        flash(translate(g.language, "finweb.sync.impossible").format(exc=exc))
    except Exception:
        # Never surface library exception details here: a provider could include
        # sensitive dialog material. The store contains a bounded diagnostic.
        flash(translate(g.language, "finweb.sync.failed"))
    finally:
        pin = ""
    return redirect(url_for(".index"))


@bp.post("/bank-connections/<connection_id>/sync/challenge")
@login_required
def continue_bank_connection_sync(connection_id: str):
    actor = _actor()
    store = _store()
    pin = request.form.get("pin", "")
    tan = request.form.get("tan", "")
    try:
        challenge_state = store.consume_fints_challenge(
            request.form.get("challenge_token", ""), connection_id, actor,
        )
        if challenge_state.get("operation") != "transactions":
            raise ValueError("Diese TAN-Freigabe ist kein Umsatzabruf")
        result = FinTSSyncService(store).sync_connection(
            connection_id, pin, actor, challenge_state=challenge_state, tan=tan,
        )
        return _sync_report_response(result)
    except FinTSAuthenticationRequired as exc:
        if exc.challenge_state:
            try:
                token = store.create_fints_challenge(connection_id, exc.challenge_state, actor)
            except ValueError:
                flash(translate(g.language, "finweb.tan.expired.sync"))
                return redirect(url_for(".index"))
            return _transaction_sync_challenge_response(connection_id, token, exc.challenge_state)
        flash(translate(g.language, "finweb.tan.unsupported.sync"))
        return redirect(url_for(".index"))
    except FinTSFeatureUnavailable as exc:
        flash(str(exc))
        return redirect(url_for(".index"))
    except (ValueError, FinTSUnavailable):
        flash(translate(g.language, "finweb.tan.sync.retry"))
        return redirect(url_for(".index"))
    except Exception as exc:
        current_app.logger.warning("FinTS transaction continuation failed: %s", type(exc).__name__)
        flash(translate(g.language, "finweb.tan.resume.sync.failed"))
        return redirect(url_for(".index"))
    finally:
        pin = ""
        tan = ""


def _private_finance_response(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def _sync_report_response(result: dict[str, Any]):
    return _private_finance_response(make_response(render_template("finance/sync_report.html", result=result)))


def _transaction_sync_challenge_response(connection_id: str, token: str, challenge_state: dict[str, Any]):
    store = _store()
    try:
        connection = store.bank_connection(connection_id, _actor())
        mappings = store.bank_account_mappings(connection_id, _actor())
    except ValueError:
        abort(404)
    mapping = next((item for item in mappings if item["remote_account_id"] == challenge_state["remote_account_id"]), None)
    if mapping is None or mapping["account_id"] != challenge_state["local_account_id"]:
        abort(404)
    response = make_response(render_template(
        "finance/sync_challenge.html",
        connection=connection,
        mapping=mapping,
        connection_id=connection_id,
        challenge_token=token,
        challenge_text=challenge_state["challenge_text"],
        decoupled=challenge_state["decoupled"],
        completed_count=len(challenge_state["completed_mappings"]),
    ))
    return _private_finance_response(response)


@bp.get("/transactions/<transaction_id>/matches")
@login_required
def transaction_matches(transaction_id: str):
    actor = _actor()
    try:
        store = _store()
        transaction = store.bank_transaction(transaction_id, actor)
        proposals = proposals_for_transaction(
            _root(), store, transaction_id, actor, include_eur_receipts=has_feature(g.user, "documents"))
        confirmed = store.transaction_matches(transaction_id, actor)
        allocation = store.transaction_match_allocation(transaction_id, actor)
        return _private_finance_response(make_response(render_template(
            "finance/transaction_matches.html",
            transaction=transaction,
            proposals=proposals,
            confirmed=confirmed,
            allocation=allocation,
        )))
    except ValueError as exc:
        flash(translate(g.language, "finweb.assign.impossible").format(exc=exc))
        return redirect(url_for(".index"))


@bp.post("/transactions/<transaction_id>/matches")
@login_required
def confirm_transaction_match(transaction_id: str):
    actor = _actor()
    try:
        try:
            allocated_cents = int((Decimal(request.form.get("allocated_amount", "0").replace(",", ".")) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        except (InvalidOperation, OverflowError, ValueError):
            raise ValueError("Ungültiger Zuordnungsbetrag")
        selected_source_type = request.form.get("source_type", "")
        selected_source_id = request.form.get("source_id", "")
        if selected_source_type == "eur_receipt" and allocated_cents <= 0:
            raise ValueError("Für den EÜR-Beleg muss ein positiver Zuordnungsbetrag bestätigt werden")
        store = _store()
        proposal = next((
            item for item in proposals_for_transaction(
                _root(), store, transaction_id, actor, include_eur_receipts=has_feature(g.user, "documents"))
            if item["source_type"] == selected_source_type
            and item["source_id"] == selected_source_id
        ), None)
        if proposal is None:
            raise ValueError("Die gewählte Zuordnung ist nicht mehr als aktueller Vorschlag verfügbar")
        match = store.confirm_transaction_match(
            transaction_id,
            selected_source_type,
            selected_source_id,
            actor,
            score=int(proposal["score"]),
            allocated_cents=allocated_cents,
            note=request.form.get("note", ""),
        )
        flash(translate(g.language, "finweb.assign.confirmed"))
        return redirect(url_for(".transaction_matches", transaction_id=match["transaction_id"]))
    except (ValueError, TypeError) as exc:
        flash(translate(g.language, "finweb.assign.save.failed").format(exc=exc))
        return redirect(url_for(".transaction_matches", transaction_id=transaction_id))


def init_app(app) -> None:
    app.register_blueprint(bp)
