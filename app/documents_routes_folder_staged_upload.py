"""One staged file within the authenticated multipart folder-import batch."""
import base64
import binascii
import json
from pathlib import Path
import sqlite3

from flask import current_app, request, session

from .documents_core import bp, _settings
from .documents_routes_staged_upload import (
    _actor, _authorize, _AuthorizedStream, _chunk_cap, _DECIMAL, _DIGEST,
    _error, _keyed, _response, _store, _TOKEN,
)
from .documents_routes_upload import _parse_preview_overrides
from .document_store import DocumentStore
from .folder_import_batch_paths import FolderBatchPathConflict, check_folder_batch_paths
from .folder_import_batch_settings import FolderBatchSettings, read_folder_batch_settings
from .folder_import_staged_plan import FolderStagedPlan, PURPOSE
from .upload_document_finalize import (
    DocumentReceipt, cancel_document_stage, document_stage_status, enforce_current_cap,
    finalize_document, require_private_destination,
)
from .upload_staging import StagingError

_FIELDS = {'client_import_id','relative_path','filename','source_identity','source_modified_ms'}


def _unique_pairs(pairs):
    result = {}
    for key,value in pairs:
        if key in result:
            raise ValueError('duplicate key')
        result[key]=value
    return result


def _read_descriptor():
    raw=request.headers.get('Upload-Folder-Context','')
    if not raw or len(raw)>8192 or not raw.isascii():
        raise StagingError('invalid')
    try:
        descriptor=json.loads(base64.b64decode(raw,altchars=b'-_',validate=True).decode('utf-8'),object_pairs_hook=_unique_pairs)
    except (ValueError,UnicodeError,binascii.Error,RecursionError) as exc:
        raise StagingError('invalid') from exc
    if not isinstance(descriptor,dict) or set(descriptor)!=_FIELDS:
        raise StagingError('invalid')
    return descriptor


def _plan(descriptor):
    if not isinstance(descriptor,dict) or set(descriptor)!=_FIELDS:
        raise StagingError('invalid')
    actor=_actor()
    plan=FolderStagedPlan.from_client(secret=current_app.secret_key,actor=actor['username'],**descriptor)
    root=Path(current_app.config['DOCUMENT_ROOT']).resolve(strict=True)
    return actor,plan,root


def _context(actor,plan,root,saved):
    csrf=session.get('_csrf_token')
    if not isinstance(csrf,str) or len(csrf)<32:
        raise StagingError('not_found')
    # Match the ordinary document owner HMAC context, with purpose-separated
    # folder binding and the first actual batch settings included.
    account=_keyed(['document-staging-account-v1',str(Path(current_app.config['DATABASE']).resolve()),str(root),actor['id']])
    owner=_keyed(['document-staging-session-v1',account,session.get('auth_version'),csrf])
    binding=_keyed(['folder-staging-context-v1',account,plan.binding_fields,list(saved.tags),saved.state])
    return account,owner,PURPOSE,binding


def _authorize_folder(right, target):
    """Authorize inherited rights for a not-yet-created deep import path.

    Existing VFS checks require an existing parent directory. Do not retry a
    denied existing target against a broader ancestor. Only a genuinely new
    path may inherit the nearest existing directory's policy, after exact
    containment/reserved-segment/symlink validation. Publication repeats the
    exact target check once its parent exists.
    """
    root = Path(current_app.config['DOCUMENT_ROOT']).resolve(strict=True)
    try:
        relative = DocumentStore(root)._safe_managed_relative_path(target,require_name=True)
        destination = root / relative
        if destination.exists() or destination.parent.is_dir():
            _authorize(right,target)
            return
        ancestor = destination.parent
        while not ancestor.exists():
            if ancestor.is_symlink() or ancestor == root:
                raise ValueError('invalid import ancestor')
            ancestor = ancestor.parent
        if not ancestor.is_dir() or ancestor.is_symlink():
            raise ValueError('invalid import ancestor')
        _authorize(right,ancestor.relative_to(root).as_posix())
    except (PermissionError,ValueError) as exc:
        if isinstance(exc,StagingError):
            raise
        raise StagingError('not_found') from exc


def _authorize_folder_response(right, target):
    """Fresh response-release guard; never compensate for a committed upload."""
    actor = _actor()
    _authorize_folder(right, target)
    if dict(_actor()) != dict(actor):
        raise StagingError('not_found')


def _load_current(descriptor, right):
    actor,plan,root=_plan(descriptor)
    _authorize_folder(right,plan.target)
    try:
        saved=read_folder_batch_settings(root,plan.import_id)
        check_folder_batch_paths(root,plan.import_id,[plan.relative_path],[plan.source_identity])
    except (FolderBatchPathConflict,OSError,ValueError) as exc:
        raise StagingError('not_found') from exc
    return actor,plan,saved,_context(actor,plan,root,saved)


def folder_staging_available():
    """Advertise only when current import ACL, storage and lifecycle permit it."""
    try:
        _authorize_folder('read','imports')
        _authorize_folder('write','imports')
        root=Path(current_app.config['DOCUMENT_ROOT']).resolve(strict=True)
        require_private_destination(Path(current_app.instance_path),root/'imports')
        if current_app.config.get('WEBDAV_UPLOAD_SCAN',False):
            from .v3_capabilities import enabled
            if not enabled('v3.inbox',root=root):
                return False
    except (OSError,ValueError,sqlite3.Error):
        return False
    return True


def staging_template_context():
    from .documents_routes_staged_upload import document_staging_available

    return {'document_staging_enabled':document_staging_available(),
            'folder_staging_enabled':folder_staging_available(),
            'folder_staging_total_limit':int(current_app.config['UPLOAD_LIMIT_MIB'])*1024*1024}


@bp.post('/upload/folder-staging')
def folder_staging_initialize():
    data=request.get_json(silent=True)
    if (not isinstance(data,dict) or set(data)!={'purpose','total_bytes','sha256','descriptor','preview_tags','preview_state'}
            or data['purpose']!=PURPOSE or type(data['total_bytes']) is not int or not 0<data['total_bytes']<=2**53-1
            or not isinstance(data['sha256'],str) or not _DIGEST.fullmatch(data['sha256'])
            or not isinstance(data['preview_tags'],str) or not isinstance(data['preview_state'],str)):
        return _error('invalid')
    try:
        actor,plan,root=_plan(data['descriptor'])
        _authorize_folder('write',plan.target)
        enforce_current_cap(current_app.config,data['total_bytes'])
        DocumentStore(root)._safe_managed_relative_path(plan.target,require_name=True)
        overrides,error=_parse_preview_overrides(data)
        if error:
            return _error('invalid')
        defaults=_settings().settings()['documents']
        selected=FolderBatchSettings(tuple(overrides['tags'] or defaults['default_tags']),overrides['state'] or defaults['default_state'])
        stage=_store(create=True)
        require_private_destination(stage.root,(root/plan.target).parent)
        saved=plan.reserve(root,selected)
        DocumentReceipt(stage).initialize()
        result=stage.start(*_context(actor,plan,root,saved),data['total_bytes'],data['sha256'],chunk_bytes=_chunk_cap())
        _authorize_folder_response('write',plan.target)
        return _response({**result,'retained_metadata':saved!=selected},201)
    except StagingError as exc:
        return _error(exc.code)
    except (OSError,ValueError,sqlite3.Error):
        return _error('storage')


@bp.route('/upload/folder-staging/<upload_token>',methods=('GET','PUT','DELETE'))
def folder_staging_item(upload_token):
    if not _TOKEN.fullmatch(upload_token):
        return _error('not_found')
    try:
        _,plan,_,context=_load_current(_read_descriptor(),'read' if request.method in {'GET','HEAD'} else 'write')
        account,owner,_,binding=context
        stage=_store()
        if request.method=='DELETE':
            cancel_document_stage(stage,upload_token,account,owner,binding,purpose=PURPOSE)
            return _response({},204)
        status=document_stage_status(stage,upload_token,account,owner,binding,purpose=PURPOSE)
        if request.method in {'GET','HEAD'}:
            _authorize_folder_response('read',plan.target)
            return _response(status)
        if request.method!='PUT' or status['state'] not in {'open','ready'}:
            return _error('committing')
        enforce_current_cap(current_app.config,status['total_bytes'])
        offset,digest=request.headers.get('Upload-Offset',''),request.headers.get('Upload-Chunk-SHA256','')
        if not _DECIMAL.fullmatch(offset) or not _DIGEST.fullmatch(digest):
            return _error('invalid')
        result=stage.put(upload_token,*context,int(offset),request.content_length,digest,
                         _AuthorizedStream(request.stream,plan.target,request.content_length,authorize=_authorize_folder))
        _authorize_folder('write',plan.target)
        return _response(result)
    except StagingError as exc:
        return _error(exc.code)
    except (OSError,sqlite3.Error):
        return _error('storage')


@bp.post('/upload/folder-staging/<upload_token>/finalize')
def folder_staging_finalize(upload_token):
    if not _TOKEN.fullmatch(upload_token):
        return _error('not_found')
    try:
        actor,plan,saved,context=_load_current(_read_descriptor(),'read')
        account,owner,_,binding=context
        result=finalize_document(_store(),upload_id=upload_token,account=account,owner=owner,binding=binding,
            filename=plan.filename,actor=actor['username'],config=current_app.config,
            defaults={'tags':list(saved.tags),'state':saved.state},authorize=_authorize_folder,folder=plan)
        _authorize_folder_response('read',plan.target)
        return _response(result)
    except StagingError as exc:
        return _error(exc.code)
    except (OSError,sqlite3.Error,ValueError):
        return _error('storage')
