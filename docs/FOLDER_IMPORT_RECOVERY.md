# Verified folder import recovery

First independently reviewable part of #1421. The existing authenticated
folder upload, document store and storage adapter remain the single entry
point. A retry of an interrupted multipart import is confirmed only when
the actor-scoped destination and both SHA-256 and byte count agree with the
stored copy and catalog metadata. Legacy V1 document metadata does not contain
an explicit size: the byte count is checked against the verified StoragePort
copy result, and any present catalog size must also agree. The verified size
is returned for inbox completion without changing legacy metadata. The required source-folder provenance must
also be present in persistent metadata. An identical replay does not rewrite
already confirmed provenance or discard additional metadata. Incompatible
source identities are conflicts, not new imports.

If bytes were saved but provenance could not be written or read back, the
batch reports an incomplete, retryable import rather than a false success.
The stored bytes are retained. The client can retry with the same import ID
and same files; the existing verified copy is reused and its missing origin
repaired. A different file is not substituted or overwritten. A batch without
a stable client import ID cannot automatically resume at the previous
destination; inspect the saved documents before repeating it.

This is not yet a full folder migration or watched-directory service.
Cross-import physical blob deduplication, per-occurrence source filename,
path and time history, OCR/metadata conflict resolution, preview and the
four verified post-processing strategies remain part of #1421. No source
file is moved, renamed or deleted by this change.
