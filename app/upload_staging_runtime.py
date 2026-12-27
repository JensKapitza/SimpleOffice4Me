"""Activate resumable uploads only while their private cleanup lifecycle is active."""
from contextlib import contextmanager
import sqlite3

from .upload_staging import ChunkStaging, StagingError, start_staging_maintenance


@contextmanager
def upload_staging_runtime(app):
    """Keep the direct-upload fallback usable if private staging is unavailable."""
    app.config['UPLOAD_STAGING_AVAILABLE'] = False
    stop = None
    try:
        document_root = app.config['DOCUMENT_ROOT']
        private_root = app.instance_path
        try:
            # Validate the location, without creating any upload files or ledger.
            ChunkStaging(document_root, private_root)
        except StagingError as exc:
            if exc.code != 'not_found':
                raise
        stop = start_staging_maintenance(document_root, private_root)
        app.config['UPLOAD_STAGING_AVAILABLE'] = True
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        app.logger.warning('Resumable upload staging unavailable (%s); direct upload remains available',
                           exc.code if isinstance(exc, StagingError) else type(exc).__name__)
    try:
        yield
    finally:
        app.config['UPLOAD_STAGING_AVAILABLE'] = False
        if stop is not None:
            stop.set()
