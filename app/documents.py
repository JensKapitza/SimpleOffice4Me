"""Authenticated document pages assembled from focused route modules."""
from __future__ import annotations

from .documents_core import *  # noqa: F401,F403
from . import documents_routes_content as _routes_1
from . import documents_routes_workflows as _routes_2
from . import documents_routes_upload as _routes_3
from . import documents_routes_admin as _routes_4
from . import documents_routes_video as _routes_5
from . import documents_routes_contact_capture as _routes_6
from . import documents_routes_project_tracker as _routes_7
from . import documents_routes_settings as _routes_8
from . import documents_routes_task_source as _routes_9
from . import documents_routes_smart_folders as _routes_10
from . import documents_routes_recovery as _routes_11
from . import documents_routes_migrations as _routes_12
from . import documents_routes_transfer  # noqa: F401  -- registers document transfer routes
from . import documents_routes_iso_boot  # noqa: F401  -- private ISO boot preview
from . import documents_routes_simpleoffice_file  # noqa: F401  -- native archive export and offline tools
from . import documents_routes_phasegrid  # noqa: F401  -- independent lossless archive
from . import documents_routes_bulk  # noqa: F401  -- registers bulk document routes
from . import documents_routes_quicksearch  # noqa: F401  -- registers quick-search workspace routes
from . import documents_routes_desktop  # noqa: F401  -- registers desktop integration routes
from . import documents_routes_calendar_followups  # noqa: F401  -- registers calendar follow-up routes
from . import documents_routes_personal_project_clock  # noqa: F401  -- registers setup choice and private timer
from . import documents_routes_ssh  # noqa: F401  -- registers SSH source routes
from . import documents_routes_cases  # noqa: F401  -- private document cases and tag views
from . import documents_routes_staged_upload  # noqa: F401 -- resumable V1 single-document imports
from . import documents_routes_folder_staged_upload  # noqa: F401 -- resumable V1 folder file

_route_modules = (
    _routes_1, _routes_2, _routes_3, _routes_4, _routes_5, _routes_6,
    _routes_7, _routes_8, _routes_9, _routes_10, _routes_11, _routes_12,
)
# Functions keep the globals of their defining route module. Mirror route names
# between those modules so the rare direct cross-route call remains compatible.
for _target in _route_modules:
    for _source in _route_modules:
        _target.__dict__.update({
            _name: _value for _name, _value in vars(_source).items()
            if not _name.startswith("__")
        })
for _source in _route_modules:
    globals().update({
        _name: _value for _name, _value in vars(_source).items()
        if not _name.startswith("__")
    })
