"""Large ordinary file through the real Android WebView picker (disposable CI only)."""
from __future__ import annotations

import hashlib
import re
import shlex
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from tools.android_folder_picker_acceptance import (
    APP_PACKAGE, TEST_DIRECTORY, cancel_single_file_picker, enter_fixture_folder, exact_text,
    find_new_original_href, imported_documents, picker_step, safe_emulator,
    same_origin_document_url,
)

MIB = 1024 * 1024
SIZE = 257 * MIB + 17
NAME = "simpleoffice-staged-257mib.bin"


def fixture_parts():
    block = bytes(range(256)) * (MIB // 256)
    remaining = SIZE
    while remaining:
        part = block[:min(remaining, len(block))]
        yield part
        remaining -= len(part)


def _seed(device, serial):
    if not safe_emulator(serial, device.adb("shell", "getprop", "ro.hardware").strip()):
        raise AssertionError("Only the disposable emulator may receive the large fixture")
    parent = f"/sdcard/Documents/{TEST_DIRECTORY}"
    target = f"{parent}/{NAME}"
    device.adb("shell", "mkdir", "-p", parent)
    device.adb("shell", "test", "!", "-e", target)
    digest = hashlib.sha256()
    with tempfile.TemporaryDirectory(prefix="simpleoffice-staged-fixture-") as directory:
        local = Path(directory) / NAME
        with local.open("wb") as stream:
            for part in fixture_parts():
                stream.write(part)
                digest.update(part)
        assert local.stat().st_size == SIZE
        device.adb("push", str(local), target, timeout=180)
    return digest.hexdigest()


def _pick(page, device, model, field):
    field.click()
    node = enter_fixture_folder(device, model, selected_name=NAME)
    if node is None:
        node = picker_step(device, lambda item: exact_text(item, {NAME.casefold()}),
                           "synthetic staged single file in Android Files")
    device.click(node)
    page.wait_for_function("""name => {const f=document.querySelector('#staged-document-file')?.files?.[0]; return f?.name===name;}""", arg=NAME, timeout=30000)
    observed = field.evaluate("""async input => {
      const f=input.files[0], n=1024*1024;
      if(input.files.length!==1||!f||f.size<n)return null;
      const first=new Uint8Array(await f.slice(0,n).arrayBuffer());
      const tail=new Uint8Array(await f.slice(f.size-17,f.size).arrayBuffer());
      return {name:f.name,size:f.size,correct:first.length===n&&tail.length===17&&
        first.every((v,i)=>v===(i&255))&&tail.every((v,i)=>v===i)};
    }""")
    assert observed == {"name": NAME, "size": SIZE, "correct": True}, "Native selected file metadata or bounded slice mismatch"


# CI-only page observer: avoid WebView inspector response-body cache eviction.
# The real fetch/route/response is unmodified; only a bounded clone of the
# first small successful item JSON or finalize JSON per method/path is recorded in page memory.
_STAGE_RESPONSE_OBSERVER = r"""(() => {
  if (window !== window.top || location.origin !== 'http://127.0.0.1:8765') return;
  const evidence = Object.create(null);
  window.__simpleofficeStagedResponseEvidence = evidence;
  const original = window.fetch.bind(window);
  const item = /^\/documents\/upload\/staging\/[0-9a-f]{32}$/;
  const finalize = /^\/documents\/upload\/staging\/[0-9a-f]{32}\/finalize$/;
  async function boundedJson(response) {
    const reader = response.clone().body.getReader(), decoder = new TextDecoder('utf-8', {fatal:true});
    let size = 0, text = '';
    try {
      while (true) {
        const {value, done} = await reader.read();
        if (done) break;
        size += value.byteLength;
        if (size > 16384) throw new Error('stage response too large');
        text += decoder.decode(value, {stream:true});
      }
      return JSON.parse(text + decoder.decode());
    } finally { void reader.cancel().catch(() => {}); }
  }
  window.fetch = async (input, init) => {
    const response = await original(input, init);
    try {
      const url = new URL(typeof input === 'string' ? input : input?.url || input?.href || String(input), location.href);
      const method = String(init?.method || input?.method || 'GET').toUpperCase();
      const key = method + ' ' + url.pathname;
      if (url.origin === location.origin &&
          ((response.ok && item.test(url.pathname) && (method === 'PUT' || method === 'GET')) ||
           (finalize.test(url.pathname) && method === 'POST')) &&
          !(key in evidence) && Object.keys(evidence).length < 12) {
        // Only the first small matching JSON per method/path is retained.
        // Clone before returning the real response to the application.
        try {
          evidence[key] = {status: response.status, body: await boundedJson(response)};
        } catch (_) {
          evidence[key] = {status: response.status, unavailable: true};
        }
      }
    } catch (_) { /* unrelated fetches keep their original response */ }
    return response;
  };
})();"""


def _stage_response_json(page, response):
    path = urlsplit(response.url).path
    key = response.request.method + " " + path
    page.wait_for_function("""key => Object.prototype.hasOwnProperty.call(
        window.__simpleofficeStagedResponseEvidence || {}, key)""", arg=key, timeout=30000)
    observed = page.evaluate("""key => window.__simpleofficeStagedResponseEvidence[key]""", key)
    if (not isinstance(observed, dict) or observed.get("status") != response.status
            or not isinstance(observed.get("body"), dict)):
        raise AssertionError("Bounded same-page stage response evidence is unavailable")
    return observed["body"]


_FINALIZE_ERROR_CODES = frozenset({
    "not_found", "invalid", "length", "hash", "offset", "incomplete",
    "conflict", "committing", "ambiguous", "limit", "busy", "space",
    "integrity", "storage", "storage_mode", "target_staging", "scan_policy", "scan",
})


_AMBIGUOUS_PHASES = frozenset({
    "readback_metadata", "readback_identity", "readback_copy", "readback_result",
    "readback_current", "readback_changed", "readback_size", "origin_existing",
    "origin_history", "origin_defaults", "origin_confirmation", "replay_origin",
    "import_stream", "import_result", "inbox_existing", "inbox_confirmation",
})
_ADAPTER_DETAILS = frozenset({
    "none", "invalid_input", "not_found", "conflict", "forbidden", "integrity_error",
    "storage_unavailable", "retryable", "internal_error",
})
_LINK_DETAILS = frozenset({"unsupported", "permission", "cross_device", "exists",
                           "space", "read_only", "invalid", "other"})
_STAGE_STATES = frozenset({"open", "ready", "confirmation_required", "committed"})


def _ambiguous_log_markers(text):
    """Return only exact fixed diagnostic categories from bounded disposable logs."""
    markers = []
    for line in text.splitlines():
        match = re.search(r"document_staging_ambiguous stage=([a-z_]+) detail=([a-z_]+)$", line)
        if not match:
            continue
        phase, detail = match.groups()
        if ((phase in _AMBIGUOUS_PHASES and detail in _ADAPTER_DETAILS)
                or (phase in {"hardlink", "rename_noreplace"} and detail in _LINK_DETAILS)):
            marker = (phase, detail)
            if marker not in markers:
                markers.append(marker)
    return markers[-8:]


def _diagnose_ambiguous_finalize(page, device, origin, serial, item_url):
    """CI-only read-only failure evidence; never retry the finalize request."""
    if not safe_emulator(serial, device.adb("shell", "getprop", "ro.hardware", timeout=5).strip()):
        return
    state, count, markers = "unknown", "unknown", []
    try:
        # Validate the exact previously observed endpoint, not a public URL.
        url = same_origin_document_url(origin, item_url)
        if not re.fullmatch(r"/documents/upload/staging/[0-9a-f]{32}", urlsplit(url).path):
            raise AssertionError("Unexpected stage status endpoint")
        observed = page.evaluate("""async ({url, filename, total}) => {
          const endpoint = new URL(url, location.href);
          if(endpoint.origin!==location.origin)return null;
          const csrf = document.querySelector('meta[name="csrf-token"]')?.content;
          if(!csrf)return null;
          const controller = new AbortController();
          const timer = setTimeout(()=>controller.abort(), 5000);
          let reader;
          try {
            const response = await fetch(endpoint, {method:'GET', credentials:'same-origin',
              redirect:'error', cache:'no-store', signal:controller.signal,
              headers:{'Accept':'application/json','X-CSRF-Token':csrf,'Upload-Filename':encodeURIComponent(filename)}});
            if(!response.ok)return null;
            reader=response.body.getReader();
            const decoder=new TextDecoder('utf-8',{fatal:true});
            let n=0,text='';
            while(true){const {value,done}=await reader.read();if(done)break;
              n+=value.byteLength;if(n>4096)return null;text+=decoder.decode(value,{stream:true});}
            const value=JSON.parse(text+decoder.decode());
            return value.upload_id===endpoint.pathname.split('/').pop()&&value.total_bytes===total&&
              Number.isSafeInteger(value.offset)&&value.offset>=0&&value.offset<=total?value.state:null;
          } finally {clearTimeout(timer);if(reader)void reader.cancel().catch(()=>{});}
        }""", {"url": url, "filename": NAME, "total": SIZE})
        if isinstance(observed, str) and observed in _STAGE_STATES:
            state = observed
    except Exception:
        pass
    try:
        # Only the known synthetic filename suffix in the app's own inbox.
        script = ('base=files/simpleoffice-runtime/database/documents/inbox; '
                  'test -d "$base" || exit 1; count=0; '
                  'for file in "$base"/*-simpleoffice-staged-257mib.bin; do '
                  'test -f "$file" && test ! -L "$file" || continue; '
                  'count=$((count+1)); test "$count" -lt 2 || break; done; '
                  'printf "%s\n" "$count"')
        result = device.adb("shell", f"run-as {APP_PACKAGE} sh -c {shlex.quote(script)}", timeout=6)
        if result in {"0", "1", "2"}:
            count = "2+" if result == "2" else result
    except Exception:
        pass
    try:
        uid = device.adb("shell", "run-as", APP_PACKAGE, "id", "-u", timeout=5)
        if re.fullmatch(r"[0-9]{5,8}", uid) and int(uid) >= 10000:
            log = device.adb("logcat", "-d", "--uid=" + uid, "-t", "300", "-v", "raw",
                             "python.stderr:V", "python.stdout:V", "*:S", timeout=8)
            markers = _ambiguous_log_markers(log)
    except Exception:
        pass
    if not markers:
        try:
            # Same app UID; fixed bounded log file, no raw content printed.
            log = device.adb("shell", "run-as", APP_PACKAGE, "tail", "-c", "8192",
                             "files/simpleoffice-runtime/logconfig.log", timeout=5)
            markers = _ambiguous_log_markers(log)
        except Exception:
            pass
    print(f"Native staged ambiguous state={state} fixture_originals={count}", flush=True)
    for phase, detail in markers:
        print(f"Native staged ambiguous stage={phase} detail={detail}", flush=True)


def _stage_finalize_receipt(page, response, diagnostics=None):
    if response.status == 200:
        return _stage_response_json(page, response)
    # Evidence only. Never log response body, token, filename or path; a
    # non-200 remains a hard failure, even if diagnostics are unavailable.
    code = "unknown"
    try:
        candidate = _stage_response_json(page, response).get("error")
        if isinstance(candidate, str) and candidate in _FINALIZE_ERROR_CODES:
            code = candidate
    except Exception:
        pass
    if response.status == 409 and code == "ambiguous" and diagnostics is not None:
        try:
            diagnostics()
        except Exception:
            print("Native staged ambiguous diagnostics unavailable", flush=True)
    raise AssertionError(f"Native staged finalize HTTP {response.status}; error={code}")


def _checkpoint(form):
    return form.evaluate("""el => JSON.parse(sessionStorage.getItem('simpleoffice.document-stage.v1:'+el.dataset.documentStageOwner)||'null')""")


def staged_original_href(before, after, document_id):
    previous = {href for _, href in before}
    added = [(path, href) for path, href in after if href not in previous]
    if len(added) != 1:
        raise AssertionError("Expected exactly one new staged original")
    path, href = added[0]
    filename = path.rsplit("/", 1)[-1]
    if not re.fullmatch(r"[0-9a-f]{20}-" + re.escape(NAME), filename):
        raise AssertionError("Expected the deterministic staged filename prefix")
    if document_id not in urlsplit(href).path.split("/"):
        raise AssertionError("Staged original does not match the confirmed receipt")
    return find_new_original_href(before, after, filename)


def _verify_original(page, origin, href, expected):
    actual = page.evaluate("""async ({url, size}) => {
      const controller=new AbortController(), timer=setTimeout(()=>controller.abort(),180000);
      let reader;
      try {
        const response=await fetch(url,{credentials:'same-origin',mode:'same-origin',redirect:'error',cache:'no-store',signal:controller.signal});
        if(!response.ok||!response.body)return null;
        reader=response.body.getReader();const digest=new window.SimpleOfficeStreamHash.Sha256();let total=0;
        while(true){const {value,done}=await reader.read();if(done)break;
          total+=value.byteLength;if(total>size)return null;
          for(let offset=0;offset<value.byteLength;offset+=1048576)digest.update(value.subarray(offset,offset+1048576));}
        return {total,sha256:Array.from(digest.digest(),b=>b.toString(16).padStart(2,'0')).join('')};
      } finally {clearTimeout(timer);if(reader)await reader.cancel();}
    }""", {"url": same_origin_document_url(origin, href), "size": SIZE})
    assert actual == {"total": SIZE, "sha256": expected}, "Original stream differs from the native fixture"


def _phase(timeline, name):
    if timeline is not None:
        try:
            timeline.phase(name)
        except Exception:
            pass


def verify_staged_single_import(page, device, origin, serial):
    timeline = None
    try:
        from tools.android_staged_picker_diagnostics import start_timeline
        timeline = start_timeline(serial, page)
    except Exception:
        pass
    try:
        _verify_staged_single_import(page, device, origin, serial, timeline=timeline)
    except Exception:
        if timeline is not None:
            try:
                # The actual failure has already happened. Record the observed
                # timeline; do not reconnect or resume this failed acceptance.
                try:
                    timeline.close()
                except Exception:
                    pass
                timeline.emit(lambda line: print(line, flush=True))
            except Exception:
                print("simpleoffice_android_staged_timeline unavailable", flush=True)
            finally:
                timeline = None
        try:
            from tools.android_staged_picker_diagnostics import emit
            emit(serial, page=page)
        except Exception:
            # Diagnostics must never replace or turn the original failure green.
            print("simpleoffice_android_staged_diagnostic unavailable", flush=True)
        raise
    finally:
        if timeline is not None:
            try:
                timeline.close()
            except Exception:
                pass


def _verify_staged_single_import(page, device, origin, serial, timeline=None):
    from playwright.sync_api import expect

    page.add_init_script(script=_STAGE_RESPONSE_OBSERVER)
    expected = _seed(device, serial)
    _phase(timeline, "fixture_seeded")
    model = device.adb("shell", "getprop", "ro.product.model").strip()
    page.goto(origin + "/documents/", wait_until="domcontentloaded")
    form = page.locator("form[data-document-stage-url]")
    field = form.locator("#staged-document-file")
    submit = form.locator('button[type="submit"]')
    pause = form.locator("[data-stage-pause]")
    status = form.locator("[data-stage-status]")
    expect(form).to_be_visible(timeout=30000)
    expect(submit).to_be_enabled()
    assert _checkpoint(form) is None
    before = imported_documents(page)
    raw_base = form.get_attribute("data-document-stage-url")
    base = urlsplit(same_origin_document_url(origin, raw_base)).path
    assert base == "/documents/upload/staging"
    _phase(timeline, "form_ready")
    item_pattern = re.compile(re.escape(base) + r"/[0-9a-f]{32}")

    def item_response(response, method):
        url = urlsplit(response.url)
        return (url.scheme + "://" + url.netloc == origin and response.request.method == method
                and item_pattern.fullmatch(url.path) is not None)

    field.click()
    cancel_single_file_picker(page, device)
    assert field.evaluate("el=>el.files.length") == 0
    assert _checkpoint(form) is None and imported_documents(page) == before
    _phase(timeline, "cancel_unmodified")
    _pick(page, device, model, field)
    _phase(timeline, "file_selected")
    if timeline is not None:
        def is_first_put(request):
            url = urlsplit(request.url)
            return (url.scheme + "://" + url.netloc == origin and request.method == "PUT"
                    and item_pattern.fullmatch(url.path) is not None)

        try:
            timeline.watch_first_put(page, is_first_put)
        except Exception:
            pass
    with page.expect_response(lambda r: item_response(r, "PUT"), timeout=240000) as first:
        submit.click()
        _phase(timeline, "first_submit_returned")
    assert first.value.status == 200, f"Native staged PUT HTTP {first.value.status}"
    _phase(timeline, "first_put_200")
    first_ack = _stage_response_json(page, first.value)
    assert first_ack["upload_id"] == urlsplit(first.value.url).path.rsplit("/", 1)[-1]
    assert first_ack["total_bytes"] == SIZE and 0 < first_ack["offset"] <= 8*MIB
    page.wait_for_function("""offset => {const el=document.querySelector('form[data-document-stage-url]'); const r=JSON.parse(sessionStorage.getItem('simpleoffice.document-stage.v1:'+el.dataset.documentStageOwner)||'null'); return r&&r.offset>=offset;}""", arg=first_ack["offset"], timeout=30000)
    _phase(timeline, "first_ack_verified")
    expect(pause).to_be_visible()
    pause.click()
    expect(submit).to_be_enabled(timeout=30000)
    expect(status).to_contain_text(re.compile("unterbrochen|interrupted", re.I))
    saved = _checkpoint(form)
    assert saved["total_bytes"] == SIZE and saved["sha256"] == expected and saved["filename"] == NAME
    assert first_ack["offset"] <= saved["offset"] < SIZE
    assert imported_documents(page) == before
    _phase(timeline, "paused_checkpoint_verified")
    page.reload(wait_until="domcontentloaded")
    expect(submit).to_be_enabled()
    assert field.evaluate("el=>el.files.length") == 0 and _checkpoint(form) == saved
    _pick(page, device, model, field)
    _phase(timeline, "reload_reselected")
    item_url = base + "/" + saved["upload_id"]

    def exact_response(response, method, path):
        url = urlsplit(response.url)
        return url.scheme + "://" + url.netloc == origin and url.path == path and response.request.method == method

    with page.expect_response(lambda r: exact_response(r, "POST", item_url+"/finalize"), timeout=300000) as completed:
        with page.expect_response(lambda r: exact_response(r, "GET", item_url), timeout=240000) as resumed:
            submit.click()
            _phase(timeline, "resume_submit_returned")
        assert resumed.value.status == 200, f"Native staged resume GET HTTP {resumed.value.status}"
        _phase(timeline, "resume_get_200")
        authoritative = _stage_response_json(page, resumed.value)
        assert authoritative["upload_id"] == saved["upload_id"]
        assert authoritative["total_bytes"] == SIZE and saved["offset"] <= authoritative["offset"] <= SIZE
        assert 0 < authoritative["chunk_bytes"] <= 8*MIB
        _phase(timeline, "resume_ack_verified")
    receipt = _stage_finalize_receipt(page, completed.value,
        diagnostics=lambda: _diagnose_ambiguous_finalize(page, device, origin, serial, item_url))
    assert re.fullmatch(r"[0-9a-f]{32}|[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", receipt["document_id"])
    assert receipt["replayed"] is False
    expect(form.locator("[data-stage-open]")).to_be_visible(timeout=30000)
    assert urlsplit(form.locator("[data-stage-open]").get_attribute("href")).path.endswith("/"+receipt["document_id"])
    assert _checkpoint(form) is None
    _phase(timeline, "finalize_receipt_verified")
    page.reload(wait_until="domcontentloaded")
    href = staged_original_href(before, imported_documents(page), receipt["document_id"])
    _verify_original(page, origin, href, expected)
    _phase(timeline, "original_verified")
    print("simpleoffice_android_staged_single_file=pass bytes=269484049 native-picker pause reload reselect verified-receipt original-sha256", flush=True)
