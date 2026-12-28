"""Plan one large staged file inside an existing resumable folder batch."""
from dataclasses import dataclass
import hashlib
import re
from types import SimpleNamespace
from uuid import UUID, uuid5

from .folder_import_batch_paths import FolderBatchPathConflict, reserve_folder_batch_paths
from .folder_import_batch_settings import bind_folder_batch_settings
from .folder_import_recovery import folder_import_origin, verify_existing_folder_receipt
from .folder_import_validation import (
    validate_upload_batch, valid_source_modified_ms, validate_source_identity_groups,
)
from .upload_staging import StagingError

PURPOSE = 'folder-file'
_ID = re.compile(r'[0-9a-f]{32}', re.ASCII)
_SOURCE = re.compile(r'[0-9a-f]{64}', re.ASCII)


@dataclass(frozen=True)
class FolderStagedPlan:
    import_id: str
    relative_path: str
    filename: str
    source_identity: str
    source_modified_ms: int | None
    actor: str

    @classmethod
    def from_client(cls, *, secret, actor, client_import_id, relative_path, filename,
                    source_identity='', source_modified_ms=None):
        if (not isinstance(client_import_id,str) or not _ID.fullmatch(client_import_id)
                or not isinstance(actor,str) or not actor or not isinstance(filename,str)
                or '/' in filename or '\\' in filename or not isinstance(relative_path,str)
                or not isinstance(source_identity,str)
                or source_identity and not _SOURCE.fullmatch(source_identity)
                or not valid_source_modified_ms(source_modified_ms)):
            raise StagingError('invalid')
        if (validate_upload_batch([SimpleNamespace(filename=filename)], [relative_path], folder_import=True)
                or validate_source_identity_groups([relative_path],[source_identity])):
            raise StagingError('invalid')
        # Exactly the existing multipart route derivation, including the actor
        # name and application secret. No new namespace or alternate destination.
        namespace = uuid5(UUID(int=0), str(secret))
        import_id = uuid5(namespace, actor + ':' + client_import_id).hex
        return cls(import_id,relative_path.replace('\\','/'),filename,source_identity,source_modified_ms,actor)

    @property
    def target(self):
        return 'imports/' + self.import_id + '/' + self.relative_path

    @property
    def source_key(self):
        return 'folder-import:' + self.import_id + ':' + hashlib.sha256(self.relative_path.encode('utf-8')).hexdigest()

    @property
    def origin(self):
        return folder_import_origin(self.import_id,self.relative_path,self.actor,self.source_identity,
                                    source_modified_ms=self.source_modified_ms)

    @property
    def binding_fields(self):
        """Use in the existing account/session-scoped HMAC, never log or trust as authorizer."""
        return [PURPOSE,self.import_id,self.relative_path,self.filename,self.source_identity,self.source_modified_ms]

    def reserve(self, root, selected):
        """Mutating POST only; same first-batch snapshot/path registry as multipart."""
        try:
            saved = bind_folder_batch_settings(root,self.import_id,selected)
            reserve_folder_batch_paths(root,self.import_id,[self.relative_path],[self.source_identity])
        except FolderBatchPathConflict as exc:
            raise StagingError('conflict') from exc
        except (OSError,ValueError) as exc:
            raise StagingError('storage') from exc
        return saved

    def check_receipt(self, store, storage, sha256, total, authorize):
        """Read-only adoption of an existing completed folder import; no provenance repair."""
        authorize('read',self.target)
        result = verify_existing_folder_receipt(store,storage,self.target,self.origin,sha256,total)
        if result is None:
            raise StagingError('ambiguous')
        authorize('read',self.target)
        return result

    def confirm_origin(self, store, metadata, *, actor, sha256, total, defaults, fresh, authorize, logger):
        """Existing folder-origin writer, guarded by exact creation history and receipt intent."""
        from .folder_import_recovery import persist_folder_import_origin, FolderImportProvenanceError

        attributes = metadata.get('attributes',{})
        origin = attributes.get('folder_import_origin') if isinstance(attributes,dict) else None
        if origin is not None:
            try:
                # Already verified existing provenance is never rewritten by a
                # staged retry; normal multipart compatibility remains unchanged.
                verified = all(origin.get(key) == value for key,value in self.origin.items())
            except AttributeError as exc:
                raise StagingError('ambiguous') from exc
            if not verified:
                raise StagingError('ambiguous')
            return
        history = metadata.get('content_history',[])
        if (not isinstance(history,list) or not history or not isinstance(history[0],dict)
                or history[0].get('actor') != actor or history[0].get('sha256') != sha256
                or type(history[0].get('size')) is not int or history[0]['size'] != total
                or type(metadata.get('content_revision')) is not int or metadata['content_revision'] != 1):
            raise StagingError('ambiguous')
        tags,state=defaults['tags'],defaults['state']
        authorize('write',self.target)
        if fresh:
            if tags:
                store.set_tags(metadata['document_id'],[*metadata.get('tags',[]),*tags],actor)
            if state != 'new':
                store.set_state(metadata['document_id'],state,actor)
            metadata=store.get_document(metadata['document_id'])
        elif (state != 'new' and metadata.get('state') != state) or not set(tags).issubset(metadata.get('tags',[])):
            raise StagingError('ambiguous')
        try:
            persist_folder_import_origin(store,metadata,self.origin,actor,logger)
        except FolderImportProvenanceError as exc:
            raise StagingError('ambiguous') from exc
