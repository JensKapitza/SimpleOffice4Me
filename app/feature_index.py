"""An explicit index of user-facing page destinations, not Flask's route map."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache

from flask import Blueprint, current_app, g, make_response, render_template, url_for
from werkzeug.routing import BuildError

from .access_control import has_feature, is_admin
from .auth import feature_for_endpoint, login_required
from .setup_store import account_usage_mode

bp = Blueprint("feature_index", __name__)


@dataclass(frozen=True)
class Link:
    de: str
    en: str
    endpoint: str
    gate: str
    arguments: tuple[tuple[str, str], ...] = ()
    capability: str = ""


SECTIONS = (
    ("Dokumente & Bibliothek", "Documents & library", (
        Link("Dokumente", "Documents", "documents.index", "documents"),
        Link("Aktenübersicht", "Case overview", "documents.case_files", "documents"),
        Link("Übersicht", "Overview", "documents.dashboard", "documents", ()),
        Link("Inbox 3.0", "Inbox 3.0", "v3_inbox.index", "withheld", (), "v3.inbox"),
        Link("Dokument erfassen", "Capture a document", "documents.index", "documents", (("_anchor", "capture-first"),)),
        Link("Bilder und Fotoeingang", "Images and photo inbox", "documents.images", "documents"),
        Link("Dokumentensuche", "Document search", "documents.document_search", "documents"),
        Link("Schnellsuche", "Quick search", "documents.quick_search", "documents"),
        Link("Wiederherstellung", "Recovery", "documents.document_recovery", "documents"),
        Link("Aufbewahrungsfristen", "Retention deadlines", "documents.retention_overview", "documents"),
        Link("Bibliothek", "Library", "library.index", "documents"),
        Link("Massen-Scan", "Bulk scan", "library.index", "documents", (("_anchor", "bulk-scan"),)),
        Link("Buch erfassen", "Capture a book", "inventory.capture_inbox", "documents",
             (("_anchor", "capture-new-book"),)),
        Link("Buchseiten scannen", "Scan book pages", "library.book_scan", "documents"),
        Link("Bücherregal und Reader", "Bookshelf and reader", "reader.shelf", "documents"),
        Link("Vorlagen", "Templates", "contact_audit.business_documents.template_manager", ""),
    )),
    ("Arbeit & Personal", "Work & staff", (
        Link("Projekte", "Projects", "documents.projects", "projects"),
        Link("Büroengel", "Office angel", "contextflow.dashboard", "", (), "contextflow"),
        Link("Aufgaben", "Tasks", "tasks.board", "projects"),
        Link("Ortstermine", "Site visits", "site_visits.index", ""),
        Link("Notizen und Wiki", "Notes and wiki", "documents.notes_wiki", "documents"),
        Link("Formulare", "Forms", "documents.forms", "documents"),
        Link("Lager und Bestand", "Stock and inventory", "inventory.manage_stock", "documents"),
        Link("Inventarliste", "Inventory list", "inventory.index", "documents"),
        Link("Objekte", "Objects", "documents.objects", "documents"),
        Link("Einkaufen", "Shopping", "shopping.index", ""),
        Link("Vermietung", "Rentals", "rentals.index", ""),
        Link("Personal", "Staff", "personnel.index", "staff"),
        Link("Private Projekt-Stempeluhr", "Private project timer", "documents.personal_project_clock", "projects"),
        Link("Stempeluhr", "Time clock", "personnel.index", "clock", (("pwa", "clock"),)),
        Link("Teamkalender", "Team calendar", "personnel.team_calendar", "staff"),
        Link("Personalplanung", "Staff planning", "personnel.hr", "staff_approval"),
        Link("Zeiten verwalten", "Manage working time", "personnel_time.index", "admin"),
        Link("Zeit-Übersicht", "Working-time insights", "personnel_time_insights.index", "admin"),
    )),
    ("Finanzen", "Finance", (
        Link("Finanzübersicht", "Finance overview", "contact_audit.euer.finance.index", ""),
        Link("Bankkonten und Buchungen", "Bank accounts and bookings", "contact_audit.euer.finance.index", "",
             (("_anchor", "finance-accounts-heading"),)),
        Link("Konten und Quellen", "Accounts and sources", "contact_audit.euer.finance.source_profiles_view", ""),
        Link("Kontoauszug fotografieren / Scan-Muster prüfen", "Photograph statement / review scan sample",
             "contact_audit.euer.finance.statement_scan_sample", "contacts"),
        Link("Gespeicherte Auszugs-PDFs prüfen", "Review saved statement PDFs",
             "contact_audit.euer.finance.statement_scan_batch", "documents"),
        Link("EÜR-Belege", "Income and expense receipts", "eur.receipts", ""),
        Link("EÜR-Auswertung", "Income and expense reporting", "contact_audit.euer.overview", ""),
        Link("Rechnungsübersicht", "Invoice overview", "contact_audit.business_documents.invoice_overview", ""),
    )),
    ("Kommunikation", "Communication", (
        Link("Kalender", "Calendar", "documents.calendar", "calendar"),
        Link("Kontakte", "Contacts", "documents.contacts", "contacts"),
        Link("FRITZ!Box-Kontakte", "FRITZ!Box contacts", "fritzbox_contacts.index", "contacts"),
        Link("Mail", "Mail", "mail_reader.index", "mail"),
        Link("Chat", "Chat", "chat.index", ""),
        Link("SMS-Archiv", "SMS archive", "sms_archive.index", "mail"),
        Link("Mail: Spam und Dubletten", "Mail spam and duplicates", "mail_index.index", "mail"),
        Link("Android-Gerätequellen", "Android device sources", "android_device_sources.index", "android_device"),
        Link("Automation 3.0", "Automation 3.0", "v3_automation.index", "", (), "v3.automation"),
    )),
    ("Werkzeuge & Dienste", "Tools & services", (
        Link("Datenlogger", "Data logger", "datalogger.index", "datalogger"),
        Link("Serielles Terminal", "Serial terminal", "datalogger.serial_terminal", "datalogger"),
        Link("Bildschirmfreigabe", "Screen sharing", "screen.index", ""),
        Link("Remote-Anwendungen", "Remote applications", "remote_apps.index", ""),
        Link("SFTP-Quellen", "SFTP sources", "documents.ssh_sources", "ssh_sources"),
        Link("Speicher und Replikation", "Storage and replication", "documents.replication", "sync"),
        Link("Drucker", "Printers", "printershare.index", ""),
        Link("Lesezeichen", "Bookmarks", "browser_bookmarks.index", ""),
        Link("QR und Ton", "QR and sound", "quick_share.index", ""),
        Link("Repository-Arbeitszentrale", "Repository workspace", "repository_workspace.index", ""),
        Link("MCP-Einstellungen", "MCP settings", "mcp.settings", "", ()),
        Link("Android Offline", "Android offline", "v3_android_offline.index", "projects", (), "v3.android_offline"),
        Link("Passwort-Vault", "Password vault", "vault.index", ""),
        Link("Kinderbereich", "Kids area", "kids_matching.dashboard", ""),
        Link("Lernkasse", "Play shop", "kids_learning.register_game", ""),
        Link("E-Technik lernen", "Electrical learning", "electrical_learning.index", ""),
        Link("Daten-Roulette", "Data roulette", "gamification.index", ""),
    )),
    ("Konto & Verwaltung", "Account & administration", (
        Link("Mein Profil", "My profile", "auth.profile", ""),
        Link("Tag-Wolke", "Tag cloud", "documents.case_files", "documents", (("_anchor", "case-tag-heading"),)),
        Link("Sicherheit", "Security", "documents.security_center", ""),
        Link("Einstellungen", "Settings", "documents.settings", ""),
        Link("Einrichtung", "Setup", "documents.first_run_setup", ""),
        Link("Komponentenstatus (OCR, Piper, FFmpeg)", "Component status (OCR, Piper, FFmpeg)",
             "optional_setup.index", "", (("_anchor", "component-manager"),)),
        Link("Logbuch", "Logbook", "documents.logbook", ""),
        Link("Benutzerverwaltung", "User administration", "admin.users", "admin"),
        Link("Server und LAN-Proxy", "Server and LAN proxy", "admin_server.server_settings", "admin"),
        Link("Fernzugriff verwalten", "Manage remote access", "remote_admin.index", "admin"),
        Link("Zeit-Analyse", "Time analytics", "personnel_time_analytics.index", "admin"),
        Link("Software-Updates", "Software updates", "software_admin.index", "admin"),
        Link("Lizenzverwaltung", "Licensing", "licensing_admin.index", "admin"),
        Link("Federation verwalten", "Manage federation", "federation_admin.dashboard", "admin"),
        Link("Mini Services", "Mini services", "mini_services_admin.index", "admin"),
        Link("Geteilter Federation-Status", "Shared federation status", "federation_status.shared_diagnostics", "", ()),
        Link("Netzwerkdiagnose", "Network diagnostics", "federation_peer_admin.dashboard", "admin", (("_anchor", "network-scan"),)),
        Link("Chat-Regeln", "Chat rules", "chat_policy_admin.index", "admin", ()),
        Link("Systemstatus 3.0", "System health 3.0", "v3_health.index", "admin", ()),
        Link("Funktionsschalter 3.0", "Capabilities 3.0", "v3_capabilities_admin.index", "admin", ()),
        Link("Projekt-Repositories", "Project repositories", "project_repo_admin.index", "admin", ()),
        Link("FinTS-Produkt", "FinTS product", "finance_admin.index", "admin", ()),
        Link("Erweiterungen 3.0", "Extensions 3.0", "v3_extensions_admin.index", "admin", ()),
        Link("S3-Overlay", "S3 overlay", "s3_overlay.manage", "admin", ()),
        Link("Google Drive verwalten", "Manage Google Drive", "google_drive_admin.index", "drive", ()),
        Link("Kontoanfragen", "Account requests", "account_requests.admin", "admin", ()),
    )),
)


def _allowed(link: Link, user, employee, feature_allowed: Callable[[str], bool]) -> bool:
    route_feature = feature_for_endpoint(link.endpoint)
    if route_feature and not feature_allowed(route_feature):
        return False
    if link.gate == "admin":
        return is_admin(user)
    if link.gate == "clock":
        return employee is not None
    if link.gate == "staff":
        return employee is not None or is_admin(user)
    if link.gate == "staff_approval":
        from .personnel import can_approve_personnel

        return can_approve_personnel(user, employee)
    if link.gate == "drive":
        from .google_drive_admin import can_access_drive

        return can_access_drive(user)
    if link.gate == "ssh_sources":
        from .sftp_service import on_android

        return not on_android() or is_admin(user)
    if link.gate == "android_device":
        from .android_device_sources import _source_context

        return _source_context()["show_android_device_sources"]
    return not link.gate or feature_allowed(link.gate)


def _configured(link: Link) -> bool:
    if link.capability == "contextflow":
        from .contextflow.web import _enabled

        return _enabled()
    if link.capability:
        from .v3_capabilities import enabled

        return enabled(link.capability)
    return True


def _page_url(link: Link) -> str | None:
    if link.endpoint not in current_app.view_functions:
        return None
    if not any("GET" in (rule.methods or ()) for rule in current_app.url_map.iter_rules(link.endpoint)):
        return None
    try:
        target = url_for(link.endpoint, **dict(link.arguments))
    except BuildError:
        return None
    return target if target.startswith("/") and not target.startswith("//") else None


@bp.get("/funktionen")
@login_required
def index():
    from .personnel import active_employee_profile

    user = g.user
    employee = active_employee_profile(int(user["id"]))
    english = getattr(g, "language", "de") == "en"
    usage = account_usage_mode()

    @lru_cache(maxsize=16)
    def feature_allowed(feature: str) -> bool:
        return has_feature(user, feature)

    stop_only = False
    if usage == "solo_projects" and not feature_allowed("projects"):
        from .documents_routes_personal_project_clock import has_running_personal_project_timer
        stop_only = has_running_personal_project_timer(int(user["id"]))

    visible = []
    for de, en, links in SECTIONS:
        entries = []
        for link in links:
            if usage in {"solo", "solo_projects"} and (
                link.gate in {"clock", "staff", "staff_approval"}
                or link.endpoint.startswith(("personnel.", "personnel_time"))
            ):
                continue
            if link.endpoint == "documents.personal_project_clock" and usage != "solo_projects":
                continue
            if not _configured(link) or (href := _page_url(link)) is None:
                continue
            # The legacy Inbox overview is intentionally not newly linked
            # while its reader scope is being verified separately.
            withheld = link.gate == "withheld"
            if stop_only and link.endpoint == "documents.personal_project_clock":
                label = "Stop running project timer" if english else "Laufende Projektzeit stoppen"
                entries.append((label, href, False))
                continue
            allowed = not withheld and _allowed(link, user, employee, feature_allowed)
            entries.append((link.en if english else link.de, href if allowed else None, withheld))
        if entries:
            visible.append((en if english else de, entries))
    reply = make_response(render_template("documents/feature_index.html", sections=visible, english=english))
    reply.headers["Cache-Control"] = "private, no-store"
    return reply
