(() => {
  'use strict';
  const root = document.getElementById('reader-root');
  if (!root) return;
  const format = root.dataset.format;
  const version = root.dataset.documentVersion;
  const inspectionOnly = root.dataset.documentSearchEntry === 'true';
  let inspectionInactive = false;
  const status = root.querySelector('[data-reader-status]');
  const position = root.querySelector('[data-reader-position]');
  const errorBox = root.querySelector('[data-reader-error]');
  const staleProgress = root.querySelector('[data-reader-stale-progress]');
  const saveNewProgress = root.querySelector('[data-reader-save-new-progress]');
  const saveNewStatus = root.querySelector('[data-reader-save-new-status]');
  let progressPaused = Boolean(staleProgress);
  let positionReady = false;
  let acceptingProgress = false;
  const csrf = () => document.querySelector('meta[name="csrf-token"]')?.content || '';
  const saved = (() => { try { return JSON.parse(root.dataset.savedLocator || '{}'); } catch (_) { return {}; } })();
  const savedPage = Number(saved.page);
  let pdfNeedsSave = !Number.isSafeInteger(savedPage) || savedPage < 1;
  let current = format === 'pdf' ? (Number.isSafeInteger(savedPage) ? Math.max(1, savedPage) : 1) : Math.max(0, Number(saved.chapter_index || 0));
  let currentChapterId = format === 'epub' ? String(saved.chapter || '') : '';
  let currentOffset = format === 'epub' ? Math.max(0, Number(saved.offset || 0)) : 0;
  let restoredOffset = false;
  let requestedEpub = current;
  let resumeEpubIndex = current;
  let epubRequest = 0;
  let displayedEpubRequest = 0;
  let errorSource;
  let scrollTimer = null;
  let fontScale = 1;
  let contrast = false;
  let saveTimer = null;
  const pageCount = Math.max(0, Number(root.dataset.pageCount || 0));
  // The publisher TOC may omit chapters. Older cached markup can only provide
  // a lower bound in the form of the last linked spine position.
  const epubChapterCount = () => {
    const count = Number(root.dataset.chapterCount);
    if (Number.isSafeInteger(count) && count > 0) return count;
    return [...root.querySelectorAll('[data-reader-chapter]')].reduce((highest, item) => {
      const index = Number(item.dataset.readerChapter);
      return Number.isSafeInteger(index) && index >= 0 ? Math.max(highest, index + 1) : highest;
    }, 1);
  };
  const chapterCount = format === 'epub' ? epubChapterCount() : 0;

  const showError = (message, source) => {
    if (!errorBox) return;
    errorSource = source;
    errorBox.textContent = message || 'Reader-Fehler';
    errorBox.classList.remove('d-none');
  };
  const request = async (url, options = {}) => {
    const headers = new Headers(options.headers || {});
    headers.set('Accept', 'application/json');
    if (options.method && options.method !== 'GET') {
      headers.set('Content-Type', 'application/json');
      headers.set('X-CSRF-Token', csrf());
    }
    const response = await fetch(url, {...options, headers, credentials: 'same-origin', cache: 'no-store'});
    let body;
    try { body = await response.json(); }
    catch (_) {
      // A login page or proxy HTML response can have HTTP 200 after a redirect.
      if (response.ok) throw new Error('Ungültige Reader-Antwort. Bitte prüfe die Anmeldung und versuche es erneut.');
    }
    if (!response.ok) {
      throw Object.assign(new Error(body?.error || ('HTTP ' + response.status)), {status: response.status});
    }
    return body;
  };
  const locator = () => format === 'pdf'
    ? {page: current}
    : {chapter: currentChapterId || String(current), chapter_index: current, anchor: '', cfi: '', offset: currentOffset};
  const percent = () => {
    const total = format === 'pdf' ? pageCount : chapterCount;
    return total > 0 ? Math.min(100, Math.max(0, Math.round(((current + (format === 'pdf' ? 0 : 1)) / total) * 100))) : 0;
  };
  const progressPayload = () => JSON.stringify({
    locator: locator(), percent: percent(), document_version: version
  });
  const writeProgress = async body => {
    const state = await request(root.dataset.progressApi, {method: 'POST', body});
    if (state?.document_version !== version || state.stale !== false) {
      throw new Error('Speichern konnte nicht bestätigt werden. Bitte lade den Reader neu.');
    }
    return state;
  };
  let progressWriteInFlight = false;
  let progressWritePending = false;
  const scheduleSave = ({persist = true} = {}) => {
    positionReady = true;
    updateNoteAvailability();
    if (inspectionOnly) return;
    if (progressPaused) {
      if (saveNewProgress && !acceptingProgress) saveNewProgress.disabled = false;
      return;
    }
    if (!persist) return;
    clearTimeout(saveTimer);
    saveTimer = setTimeout(async () => {
      if (!positionReady || progressPaused || (format === 'pdf' && !pdfNeedsSave)) return;
      if (progressWriteInFlight) {
        progressWritePending = true;
        return;
      }
      progressWriteInFlight = true;
      if (format === 'pdf') pdfNeedsSave = false;
      try {
        await writeProgress(progressPayload());
        if (errorSource === 'progress') {
          errorBox?.classList.add('d-none');
          errorSource = undefined;
        }
      } catch (error) {
        // A failed write must not mark a PDF position as persisted. Retry only
        // on a later ready render or an already queued navigation, not a loop.
        if (format === 'pdf') pdfNeedsSave = true;
        showError(error.message, 'progress');
      }
      finally {
        progressWriteInFlight = false;
        if (progressWritePending) {
          progressWritePending = false;
          // Coalesce intermediate positions; never save an unfinished native render.
          if (positionReady && !progressPaused) scheduleSave();
        }
      }
    }, 350);
  };
  saveNewProgress?.addEventListener('click', async () => {
    if (inspectionOnly || !progressPaused || !positionReady || acceptingProgress) return;
    acceptingProgress = true;
    saveNewProgress.disabled = true;
    saveNewStatus.textContent = 'Speichert …';
    const body = progressPayload();
    try {
      await writeProgress(body);
      progressPaused = false;
      if (format === 'pdf' && progressPayload() === body) pdfNeedsSave = false;
      const returnFocus = document.activeElement === saveNewProgress;
      staleProgress.hidden = true;
      if (returnFocus) position?.focus();
      if (positionReady && progressPayload() !== body) scheduleSave();
    } catch (error) {
      saveNewStatus.textContent = error.message;
    } finally {
      acceptingProgress = false;
      saveNewProgress.disabled = !positionReady;
    }
  });
  const updateStatus = (total) => {
    if (position) position.value = String(format === 'pdf' ? current : current + 1);
    if (status) status.textContent = (format === 'pdf' ? 'Seite ' : 'Kapitel ') +
      (format === 'pdf' ? current : current + 1) + (total ? ' / ' + total : '') + ' · ' + percent() + '%';
  };

  const epubBody = root.querySelector('[data-reader-epub-body]');
  const addNote = root.querySelector('[data-reader-add-note]');
  const noteStatus = root.querySelector('[data-reader-note-status]');
  let annotationPending = false;
  const updateNoteAvailability = () => {
    if (addNote) addNote.disabled = annotationPending || !positionReady;
  };
  updateNoteAvailability();
  const loadEpub = async (index) => {
    requestedEpub = Math.max(0, Math.min(chapterCount - 1, Math.trunc(Number(index) || 0)));
    const target = requestedEpub;
    const requestId = ++epubRequest;
    try {
      const chapter = await request(root.dataset.epubUrl + '/' + target);
      if (requestId !== epubRequest) return;
      clearTimeout(scrollTimer);
      displayedEpubRequest = requestId;
      current = target;
      currentChapterId = String(chapter.id || target);
      epubBody.innerHTML = chapter.html || '<p>(Leeres Kapitel)</p>';
      epubBody.style.fontSize = (1.05 * fontScale) + 'rem';
      if (errorSource === 'epub') {
        errorBox?.classList.add('d-none');
        errorSource = undefined;
      }
      updateStatus(chapterCount);
      root.dataset.speechChapter = String(target + 1);
      root.dataset.speechChapterSegments = String(chapter.speech_segments || 0);
      if (typeof CustomEvent === 'function') root.dispatchEvent(new CustomEvent('reader:chapter-displayed'));
      if (!restoredOffset && resumeEpubIndex === current && currentOffset > 0) {
        restoredOffset = true;
        const offset = currentOffset;
        requestAnimationFrame(() => {
          if (displayedEpubRequest === requestId) {
            window.scrollTo({top: epubBody.offsetTop + offset, behavior: 'auto'});
          }
        });
      } else {
        currentOffset = 0;
        window.scrollTo({top: root.offsetTop, behavior: 'smooth'});
      }
      scheduleSave();
    } catch (error) {
      if (requestId !== epubRequest) return;
      requestedEpub = displayedEpubRequest ? current : target;
      if (position) position.value = String(requestedEpub + 1);
      showError(error.message, 'epub');
    }
  };

  const frame = root.querySelector('[data-reader-pdf-frame]');
  const nativeBox = root.querySelector('[data-reader-native-pdf]');
  const nativeImage = root.querySelector('[data-reader-pdf-image]');
  const expectsNativePdf = () => Boolean(window.SimpleOfficeAndroid) ||
    /\bSimpleOffice4Me-Android\//.test(window.navigator?.userAgent || '') ||
    typeof window.SimpleOfficePdf?.render === 'function';
  const showPdfFramePage = () => {
    if (!frame) return;
    const url = new URL(root.dataset.pdfUrl, window.location.href);
    url.hash = 'page=' + current;
    frame.src = url.toString();
    frame.classList.remove('d-none');
  };
  let pdfRequest = 0;
  let pdfRendersInFlight = 0;
  let queuedPdfRequest = null;
  let bridgeTimer = null;
  let waitingForPdfBridge = false;
  let autoOpenPdfHit = false;
  const loadPdf = async (page, {manual = false} = {}) => {
    if (inspectionInactive) return;
    const target = Number(page);
    if (!Number.isSafeInteger(target)) {
      if (position) position.value = String(current);
      return;
    }
    // Only an explicit, valid page selection supersedes search auto-navigation.
    if (manual) autoOpenPdfHit = false;
    const requestId = ++pdfRequest;
    queuedPdfRequest = null;
    clearTimeout(bridgeTimer);
    waitingForPdfBridge = false;
    const previous = current;
    current = Math.max(1, pageCount ? Math.min(pageCount, target) : target);
    updateStatus(pageCount);
    if (current !== previous) {
      pdfNeedsSave = true;
      root.dispatchEvent(new CustomEvent('reader:page-changed', {bubbles: true, detail: {page: current}}));
    }
    if (expectsNativePdf()) {
      // WebView cannot display a raw PDF iframe. Never fall back to one,
      // even while the native bridge is being injected or after a failure.
      clearTimeout(saveTimer);
      positionReady = false;
      updateNoteAvailability();
      if (saveNewProgress) saveNewProgress.disabled = true;
      frame?.classList.add('d-none');
      nativeBox?.classList.add('d-none');
      if (errorSource === 'pdf') errorBox?.classList.add('d-none');
      if (typeof window.SimpleOfficePdf?.render !== 'function') {
        waitingForPdfBridge = true;
        bridgeTimer = setTimeout(() => {
          if (requestId !== pdfRequest) return;
          // Report the delay once, but still accept a late native-ready event.
          showError('PDF-Reader ist noch nicht bereit. Bitte warte oder lade die Ansicht neu.', 'pdf');
        }, 5000);
        return;
      }
      // Android has two native render slots. Keep at most one latest selection
      // waiting instead of submitting every intermediate page or zoom.
      if (pdfRendersInFlight >= 2) {
        queuedPdfRequest = requestId;
        return;
      }
      try {
        const url = new URL(root.dataset.pdfUrl, window.location.href);
        let rendered;
        pdfRendersInFlight++;
        try {
          rendered = await window.SimpleOfficePdf.render(url.toString(), current - 1, Math.min(2048, Math.max(720, window.innerWidth * window.devicePixelRatio * fontScale)));
        } finally {
          pdfRendersInFlight--;
          if (queuedPdfRequest === pdfRequest) loadPdf(current);
        }
        if (requestId !== pdfRequest) return;
        if (!nativeBox || !nativeImage || typeof rendered?.dataUrl !== 'string' ||
            !rendered.dataUrl.startsWith('data:image/jpeg;base64,')) {
          throw new Error('Invalid PDF render result');
        }
        nativeImage.src = rendered.dataUrl;
        await nativeImage.decode();
        if (requestId !== pdfRequest) return;
        // Raster resolution and displayed zoom are independent.
        nativeImage.style.width = Math.round(fontScale * 100) + '%';
        nativeBox.classList.remove('d-none');
      } catch (_) {
        if (requestId !== pdfRequest) return;
        showError('PDF konnte nicht angezeigt werden. Bitte versuche es erneut oder lade die Ansicht neu.', 'pdf');
        return;
      }
    } else {
      showPdfFramePage();
    }
    // Rendering a resumed page or rerasterizing for zoom is not navigation.
    scheduleSave({persist: pdfNeedsSave});
  };
  window.addEventListener('simpleoffice:native-ready', () => {
    // Android emits this event more than once, including before PDF is ready.
    if (waitingForPdfBridge && typeof window.SimpleOfficePdf?.render === 'function') loadPdf(current);
  });

  if (inspectionOnly) window.addEventListener('pagehide', () => {
    inspectionInactive = true;
    autoOpenPdfHit = false;
    ++pdfRequest;
    queuedPdfRequest = null;
    waitingForPdfBridge = false;
    clearTimeout(bridgeTimer);
    clearTimeout(saveTimer);
    nativeBox?.classList.add('d-none');
    frame?.classList.add('d-none');
  });
  if (inspectionOnly) window.addEventListener('pageshow', event => {
    if (event.persisted) inspectionInactive = false;
  });

  let startInspectionSearch;
  const findForm = root.querySelector('[data-reader-find]');
  if (format === 'pdf' && findForm) {
    const queryInput = findForm.querySelector('[data-reader-find-query]');
    const startButton = findForm.querySelector('[data-reader-find-start]');
    const moreButton = findForm.querySelector('[data-reader-find-next]');
    const info = findForm.querySelector('[data-reader-find-status]');
    const results = findForm.querySelector('[data-reader-find-results]');
    const preview = findForm.querySelector('[data-reader-find-preview]');
    const previewStatus = findForm.querySelector('[data-reader-find-preview-status]');
    const labels = findForm.dataset;
    findForm.hidden = false;
    let pending = 0, nextPage = null, activeQuery = '', previewSerial = 0;
    let chooseCount = 0, onlyHit = null, allText = true;
    const clearPreview = () => {
      previewSerial += 1;
      if (!preview || !previewStatus) return;
      preview.hidden = true;
      preview.replaceChildren();
      previewStatus.textContent = '';
    };
    const clear = () => {
      clearPreview();
      nextPage = null;
      chooseCount = 0;
      onlyHit = null;
      allText = true;
      results.replaceChildren();
      moreButton.hidden = true;
    };
    if (inspectionOnly) window.addEventListener('pagehide', () => {
      ++pending;
      activeQuery = '';
      autoOpenPdfHit = false;
      clear();
      info.textContent = '';
      startButton.disabled = false;
      moreButton.disabled = false;
    });
    const isValidHit = hit => Number.isSafeInteger(hit.page) && hit.page > 0 && (!pageCount || hit.page <= pageCount);
    // Validate the entire window before changing the cursor or appending any hit.
    const validWindow = (body, startPage) => {
      if (!body || body.first_page !== startPage || !Number.isSafeInteger(body.last_page) ||
          !Number.isSafeInteger(body.total_pages) || body.last_page < startPage ||
          body.last_page > body.total_pages || body.total_pages > 10000 ||
          (pageCount > 0 && body.total_pages > pageCount) || body.last_page - startPage >= 32 ||
          body.next_page !== (body.last_page < body.total_pages ? body.last_page + 1 : null) ||
          typeof body.has_text !== 'boolean' || !Array.isArray(body.hits) ||
          (body.hits.length > 0 && !body.has_text)) return false;
      let previous = startPage - 1;
      for (const hit of body.hits) {
        if (!hit || !isValidHit(hit) || hit.page <= previous || hit.page > body.last_page ||
            typeof hit.before !== 'string' || typeof hit.match !== 'string' || !hit.match ||
            typeof hit.after !== 'string') return false;
        previous = hit.page;
      }
      return true;
    };
    const validPreview = hit => {
      const boxes = hit?.geometry?.boxes, png = hit?.preview_png;
      return typeof png === 'string' && png.length <= 5592408 && /^iVBORw0KGgo[A-Za-z0-9+/]*={0,2}$/.test(png)
        && Array.isArray(boxes) && boxes.length > 0 && boxes.length <= 12
        && boxes.every(box => Array.isArray(box) && box.length === 4 &&
          box.every(x => Number.isFinite(x) && x >= 0 && x <= 1) && box[0] < box[2] && box[1] < box[3]);
    };
    const showPreview = async (hit, query, item, trigger, focusTitle = true) => {
      if (inspectionInactive) return;
      clearPreview();
      const serial = previewSerial;
      previewStatus.textContent = preview.dataset.loading;
      try {
        const response = await request(findForm.action, {method: 'POST',
          body: JSON.stringify({query, start_page: hit.page, document_version: version,
            highlight_page: hit.page, highlight_preview: true})});
        if (serial !== previewSerial) return;
        const found = validWindow(response, hit.page) && response.hits.find(item => item.page === hit.page);
        if (!validPreview(found)) throw new Error('No precise PDF highlight');
        const title = document.createElement('figcaption');
        title.textContent = labels.pageLabel + ' ' + hit.page;
        title.tabIndex = -1;
        const dismiss = () => {
          clearPreview();
          trigger.focus();
        };
        const escape = event => {
          if (event.key !== 'Escape') return;
          event.preventDefault();
          dismiss();
        };
        title.addEventListener('keydown', escape);
        const close = document.createElement('button');
        close.type = 'button';
        close.className = 'btn btn-outline-secondary mb-2';
        close.style.minHeight = '44px';
        close.textContent = preview.dataset.close;
        close.addEventListener('click', dismiss);
        close.addEventListener('keydown', escape);
        const surface = document.createElement('div');
        surface.className = 'position-relative';
        const img = document.createElement('img');
        img.className = 'd-block w-100 h-auto';
        img.alt = title.textContent;
        img.src = 'data:image/png;base64,' + found.preview_png;
        surface.append(img);
        for (const [left, top, right, bottom] of found.geometry.boxes) {
          const box = document.createElement('span');
          box.className = 'position-absolute border border-warning bg-warning bg-opacity-25 pe-none';
          box.setAttribute('aria-hidden', 'true');
          box.style.left = (100 * left) + '%';
          box.style.top = (100 * top) + '%';
          box.style.width = (100 * (right - left)) + '%';
          box.style.height = (100 * (bottom - top)) + '%';
          surface.append(box);
        }
        // Keep a single preview beside the selected result, not below the whole list.
        item.append(preview);
        preview.append(title, close, surface);
        preview.hidden = false;
        previewStatus.textContent = title.textContent;
        // Don't reclaim focus if the user moved on while the raster arrived.
        if (focusTitle && document.activeElement === trigger) title.focus();
      } catch (_) {
        if (serial === previewSerial) previewStatus.textContent = preview.dataset.unavailable;
      }
    };
    const showHit = (hit, query) => {
      if (!isValidHit(hit)) return;
      const item = document.createElement('li');
      item.className = 'list-group-item';
      const link = document.createElement('button');
      link.type = 'button';
      link.className = 'btn btn-sm btn-outline-primary me-2';
      link.textContent = labels.pageLabel + ' ' + hit.page;
      link.addEventListener('click', () => {
        clearPreview();
        loadPdf(hit.page, {manual: true});
      });
      const excerpt = document.createElement('span');
      const match = document.createElement('mark');
      match.textContent = hit.match;
      excerpt.append(document.createTextNode(hit.before), match, document.createTextNode(hit.after));
      item.append(link, excerpt);
      let show;
      if (preview && previewStatus) {
        show = document.createElement('button');
        show.type = 'button';
        show.className = 'btn btn-sm btn-outline-secondary ms-2';
        show.textContent = preview.dataset.button;
        show.setAttribute('aria-label', preview.dataset.button + ': ' + labels.pageLabel + ' ' + hit.page);
        show.addEventListener('click', () => {
          if (inspectionOnly) autoOpenPdfHit = false;
          showPreview(hit, query, item, show);
        });
        item.append(show);
      }
      results.append(item);
      return {hit, item, trigger: show};
    };
    const search = async (startPage, query) => {
      if (inspectionInactive) return;
      const serial = ++pending;
      moreButton.disabled = true;
      startButton.disabled = true;
      info.textContent = labels.searching;
      try {
        let start = startPage;
        // A click is bounded even for very long PDFs. Continue via the existing
        // button without treating the first few windows as the whole document.
        for (let batch = 0; batch < (inspectionOnly ? 4 : 1); batch++) {
          const body = await request(findForm.action, {method: 'POST',
            body: JSON.stringify({query, start_page: start, document_version: version})});
          if (serial !== pending) return;
          if (!validWindow(body, start) || (inspectionOnly && body.total_pages !== pageCount)) {
            throw new Error("Invalid PDF search response");
          }
          nextPage = body.next_page;
          moreButton.hidden = nextPage === null;
          body.hits.forEach(hit => {
            const result = showHit(hit, query);
            if (inspectionOnly) {
              chooseCount++;
              onlyHit = chooseCount === 1 ? result : null;
            }
          });
          const summary = body.hits.length ? labels.hitsLabel + ' ' + body.hits.length
            : (body.has_text ? labels.noHits : labels.noText);
          const range = labels.rangeLabel + ' ' + (inspectionOnly ? 1 : body.first_page) + '–' +
            body.last_page + ' / ' + body.total_pages + '. ';
          if (!inspectionOnly) {
            info.textContent = range + summary;
            const firstHit = autoOpenPdfHit && body.hits.find(isValidHit);
            if (firstHit) {
              autoOpenPdfHit = false;
              loadPdf(firstHit.page);
            }
            break;
          }
          allText = allText && body.all_pages_have_text === true;
          const status = chooseCount ? labels.hitsLabel + ' ' + chooseCount : summary;
          info.textContent = range + status;
          if (chooseCount > 1) info.textContent += ' ' + labels.moreMatches;
          else if (!allText || nextPage !== null) info.textContent += ' ' + labels.incomplete;
          if (nextPage === null && allText && onlyHit && autoOpenPdfHit) {
            autoOpenPdfHit = false;
            const {hit, item, trigger} = onlyHit;
            loadPdf(hit.page);
            if (trigger) showPreview(hit, query, item, trigger, false);
          }
          if (nextPage === null || chooseCount > 1 || !autoOpenPdfHit) break;
          start = nextPage;
        }
      } catch (error) {
        if (serial !== pending) return;
        if (inspectionOnly && [401, 403, 404, 409].includes(error.status)) {
          autoOpenPdfHit = false;
          clear();
        }
        info.textContent = error.message === 'pdf_extractor_unavailable' ? labels.unavailable : labels.failed;
      } finally {
        if (serial === pending) {
          startButton.disabled = false;
          moreButton.disabled = false;
        }
      }
    };
    queryInput.addEventListener('input', () => {
      pending += 1;
      activeQuery = '';
      autoOpenPdfHit = false;
      clear();
      info.textContent = '';
      startButton.disabled = false;
      moreButton.disabled = false;
    });
    const startFind = () => {
      if (inspectionInactive) return;
      const query = queryInput.value.trim();
      if (query.length < 2) return;
      activeQuery = query;
      autoOpenPdfHit = true;
      clear();
      search(1, activeQuery);
    };
    findForm.addEventListener('submit', event => {
      event.preventDefault();
      startFind();
    });
    if (inspectionOnly) startInspectionSearch = startFind;
    moreButton.addEventListener('click', () => {
      if (!moreButton.disabled && Number.isSafeInteger(nextPage) && nextPage > 0 && activeQuery) {
        search(nextPage, activeQuery);
      }
    });
  }

  root.querySelector('[data-reader-prev]')?.addEventListener('click', () => format === 'pdf' ? loadPdf(current - 1, {manual: true}) : loadEpub(requestedEpub - 1));
  root.querySelector('[data-reader-next]')?.addEventListener('click', () => format === 'pdf' ? loadPdf(current + 1, {manual: true}) : loadEpub(requestedEpub + 1));
  position?.addEventListener('change', () => format === 'pdf' ? loadPdf(position.value.trim() ? Number(position.value) : NaN, {manual: true}) : loadEpub(Number(position.value) - 1));
  root.querySelectorAll('[data-reader-chapter]').forEach(button => button.addEventListener('click', () => loadEpub(Number(button.dataset.readerChapter))));

  addNote?.addEventListener('click', async () => {
    if (annotationPending || !positionReady) return;
    const input = root.querySelector('[data-reader-note]');
    const kindInput = root.querySelector('[data-reader-note-kind]');
    const draft = input?.value || '';
    const text = draft.trim();
    if (!text) return;
    const kind = kindInput?.value || 'note';
    annotationPending = true;
    updateNoteAvailability();
    if (noteStatus) noteStatus.textContent = '';
    try {
      const quote = String(window.getSelection?.().toString() || '').trim().slice(0, 4000);
      const state = await request(root.dataset.annotationApi, {method:'POST', body:JSON.stringify({locator:locator(), text, kind, quote, document_version:version})});
      if (typeof state?.annotation_id !== 'string' || !state.annotation_id.trim() ||
          state.document_version !== version || state.stale !== false) {
        throw new Error('Speichern der Anmerkung konnte nicht bestätigt werden. Bitte prüfe die Anmerkungen vor einem erneuten Versuch.');
      }
    } catch (error) {
      annotationPending = false;
      updateNoteAvailability();
      showError(error.message, 'annotation');
      return;
    }
    if (errorSource === 'annotation') {
      errorBox?.classList.add('d-none');
      errorSource = undefined;
    }
    if (input.value !== draft || (kindInput?.value || 'note') !== kind) {
      annotationPending = false;
      updateNoteAvailability();
      if (noteStatus) noteStatus.textContent = 'Anmerkung gespeichert. Der neue Entwurf ist noch nicht gespeichert.';
      return;
    }
    try { window.location.reload(); }
    catch (error) { showError(error.message); }
  });
  root.querySelectorAll('[data-reader-delete-note]').forEach(button => button.addEventListener('click', async () => {
    if (button.disabled) return;
    button.disabled = true;
    try {
      const state = await request(button.dataset.readerDeleteNote, {method:'POST', body:'{}'});
      if (state?.ok !== true) {
        throw new Error('Löschen konnte nicht bestätigt werden. Bitte lade den Reader neu.');
      }
      button.closest('[data-annotation-id]')?.remove();
    } catch (error) {
      button.disabled = false;
      showError(error.message);
    }
  }));
  root.querySelector('[data-reader-font-plus]')?.addEventListener('click', () => {
    fontScale = Math.min(1.8, fontScale + .1);
    if (epubBody) epubBody.style.fontSize = (1.05 * fontScale) + 'rem';
    if (format === 'pdf') loadPdf(current);
  });
  root.querySelector('[data-reader-font-minus]')?.addEventListener('click', () => {
    fontScale = Math.max(.7, fontScale - .1);
    if (epubBody) epubBody.style.fontSize = (1.05 * fontScale) + 'rem';
    if (format === 'pdf') loadPdf(current);
  });
  root.querySelectorAll('[data-reader-jump-note]').forEach(button => button.addEventListener('click', () => {
    try {
      const target = JSON.parse(button.dataset.readerJumpNote || '{}');
      if (format === 'pdf') return loadPdf(Number(target.page || 1), {manual: true});
      const byId = [...root.querySelectorAll('[data-reader-chapter]')].find(
        item => String(item.dataset.readerChapterId || '') === String(target.chapter || '')
      );
      return loadEpub(byId ? Number(byId.dataset.readerChapter) : Number(target.chapter_index || 0));
    } catch (error) { showError(error.message); }
  }));
  root.querySelector('[data-reader-theme]')?.addEventListener('click', () => { contrast = !contrast; root.classList.toggle('bg-dark', contrast); root.classList.toggle('text-light', contrast); });
  root.querySelector('[data-reader-fullscreen]')?.addEventListener('click', () => { if (!document.fullscreenElement) root.requestFullscreen?.(); else document.exitFullscreen?.(); });
  window.addEventListener('scroll', () => {
    if (format !== 'epub' || !epubBody || !displayedEpubRequest) return;
    clearTimeout(scrollTimer);
    scrollTimer = setTimeout(() => {
      currentOffset = Math.max(0, Math.round(window.scrollY - epubBody.offsetTop));
      scheduleSave();
    }, 250);
  }, {passive: true});

  if (format === 'epub') {
    const byId = [...root.querySelectorAll('[data-reader-chapter]')].find(
      item => String(item.dataset.readerChapterId || '') === String(saved.chapter || '')
    );
    resumeEpubIndex = byId ? Number(byId.dataset.readerChapter) : current;
    loadEpub(resumeEpubIndex);
  } else {
    loadPdf(current);
    startInspectionSearch?.();
  }
})();
