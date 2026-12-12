(() => {
  'use strict';
  const form = document.querySelector('[data-library-csv-import]');
  if (!form) return;
  const find = name => form.querySelector(`[data-csv-${name}]`);
  const file = form.elements.file;
  const delimiter = form.elements.delimiter;
  const source = form.elements.source;
  const status = find('status');
  const mapping = find('mapping');
  const fields = [...mapping.querySelectorAll('[data-csv-field]')];
  const headers = find('headers');
  const preview = find('preview');
  const review = find('review');
  const commit = find('commit');
  const validOnly = find('valid-only');
  const validBox = find('valid-box');
  const summary = find('summary');
  const rowList = find('rows');
  const limit = find('limit');
  const english = form.dataset.language === 'en';
  const messages = english ? {
    invalid_file_size: 'Choose a non-empty file no larger than 8 MiB.',
    import_failed: 'The CSV import could not be completed. Review the file and try again.',
    invalid_encoding: 'Save the file as UTF-8 CSV.',
    invalid_delimiter: 'Choose a supported delimiter.',
    invalid_header: 'Check the delimiter and use unique, non-empty column headers.',
    invalid_mapping: 'Map a title and use each column at most once.',
    malformed_csv: 'The CSV cannot be read. Check its quotes and delimiter.',
    invalid_source: 'Use letters, numbers, hyphens, underscores, or dots for the collection name.',
    preview_required: 'The preview expired or no longer matches this file. Preview it again.',
    confirmation_required: 'Confirm the import explicitly.',
    confirm_valid_only: 'Conflicts were found. Review the preview again.',
    storage_retry: 'Saving was interrupted. Review the preview and retry; saved books will be recognized.',
    too_many_rows: 'The CSV exceeds the limit of 10,000 rows.',
  } : {
    invalid_file_size: 'Wähle eine nicht leere Datei mit höchstens 8 MiB.',
    import_failed: 'Der CSV-Import konnte nicht abgeschlossen werden. Prüfe die Datei und versuche es erneut.',
    invalid_encoding: 'Speichere die Datei als UTF-8-CSV.',
    invalid_delimiter: 'Wähle ein unterstütztes Trennzeichen.',
    invalid_header: 'Prüfe das Trennzeichen und verwende eindeutige, nicht leere Spaltenüberschriften.',
    invalid_mapping: 'Ordne einen Titel zu und verwende jede Spalte höchstens einmal.',
    malformed_csv: 'Die CSV-Datei ist nicht lesbar. Prüfe Anführungszeichen und das Trennzeichen.',
    invalid_source: 'Verwende für den Bestandsnamen Buchstaben, Ziffern, Bindestriche, Unterstriche oder Punkte.',
    preview_required: 'Die Vorschau ist abgelaufen oder passt nicht zur Datei. Zeige sie erneut an.',
    confirmation_required: 'Bestätige den Import ausdrücklich.',
    confirm_valid_only: 'Inzwischen gibt es Konflikte. Prüfe die Vorschau erneut.',
    storage_retry: 'Speichern unterbrochen. Prüfe die Vorschau erneut; bereits gespeicherte Bücher werden erkannt.',
    too_many_rows: 'Die CSV-Datei überschreitet die Grenze von 10.000 Zeilen.',
  };
  const states = english ? {
    new: 'new', already_imported: 'already imported', created: 'created', invalid: 'invalid',
    changed_source_record: 'copy ID has changed source data', conflicting_source_key: 'conflicting copy ID',
    duplicate_source_key: 'duplicate copy ID in this file',
  } : {
    new: 'neu', already_imported: 'bereits importiert', created: 'angelegt', invalid: 'ungültig',
    changed_source_record: 'Kopie-ID mit geänderten Quelldaten', conflicting_source_key: 'widersprüchliche Kopie-ID',
    duplicate_source_key: 'identische Kopie-ID in dieser Datei',
  };
  const problems = english ? {
    column_count: 'wrong number of columns', missing_title: 'missing title', invalid_isbn: 'invalid ISBN',
    field_too_long: 'field is too long', invalid_character: 'invalid character',
  } : {
    column_count: 'falsche Spaltenzahl', missing_title: 'kein Titel', invalid_isbn: 'ungültige ISBN',
    field_too_long: 'Feld zu lang', invalid_character: 'unzulässiges Zeichen',
  };
  let columnsReady = false;
  let busy = false;
  let approval = null;

  function controls() {
    form.setAttribute('aria-busy', String(busy));
    file.disabled = delimiter.disabled = busy;
    headers.disabled = busy || !file.files.length;
    mapping.hidden = !columnsReady;
    mapping.disabled = busy || !columnsReady;
    commit.disabled = busy || !approval || (approval.requires && !validOnly.checked);
    validOnly.disabled = busy;
  }

  function clearReview() {
    approval = null;
    review.hidden = true;
    validOnly.checked = false;
    rowList.replaceChildren();
    controls();
  }

  function configured() {
    if (!source.reportValidity() || !fields.every(field => field.reportValidity())) return null;
    const selected = fields.filter(field => field.value);
    if (new Set(selected.map(field => field.value)).size !== selected.length) {
      status.textContent = messages.invalid_mapping;
      return null;
    }
    return Object.fromEntries(selected.map(field => [field.dataset.csvField, field.value]));
  }

  function showColumns(columns) {
    for (const field of fields) {
      const placeholder = document.createElement('option');
      placeholder.value = '';
      placeholder.textContent = english ? 'Do not import' : 'Nicht übernehmen';
      const options = columns.map(name => {
        const option = document.createElement('option');
        option.value = name;
        option.textContent = name;
        return option;
      });
      field.replaceChildren(placeholder, ...options);
      const aliases = field.dataset.csvAliases.toLowerCase().split('|');
      field.value = columns.find(name => aliases.includes(name.toLowerCase())) || '';
    }
    columnsReady = true;
  }

  function formatSummary(totals) {
    return Object.entries(totals).filter(([, count]) => count > 0)
      .map(([name, count]) => `${count} ${states[name] || name}`).join(' · ') ||
      (english ? 'No book rows.' : 'Keine Buchzeilen.');
  }

  function showReview(result) {
    approval = {token: result.token, requires: result.requires_valid_only};
    const rows = result.rows.map(row => {
      const tr = document.createElement('tr');
      const details = row.values;
      const place = [details.location, details.shelf_code].filter(Boolean).join(' / ');
      const problem = problems[row.problem] || (english ? 'row error' : 'Zeilenfehler');
      const values = [row.line, details.title, details.handwritten_title, details.isbn, details.page_count, place,
        states[row.state] + (row.problem ? `: ${problem}` : '')];
      for (const value of values) {
        const td = document.createElement('td');
        td.textContent = value || '–';
        tr.append(td);
      }
      return tr;
    });
    summary.textContent = formatSummary(result.summary);
    rowList.replaceChildren(...rows);
    limit.hidden = rows.length >= Object.values(result.summary).reduce((a, b) => a + b, 0);
    validBox.hidden = !approval.requires;
    review.hidden = false;
  }

  async function run(action) {
    if (busy || !file.files.length) return;
    if (!file.files[0].size || file.files[0].size > Number(form.dataset.maxBytes)) {
      status.textContent = messages.invalid_file_size;
      return;
    }
    if (action === 'commit' && (!approval || (approval.requires && !validOnly.checked))) return;
    const fieldsSelected = action === 'headers' ? null : configured();
    if (action !== 'headers' && !fieldsSelected) return;
    const data = new FormData();
    for (const [name, value] of Object.entries({
      action, file: file.files[0], delimiter: delimiter.value, source: source.value,
      _csrf_token: form.elements._csrf_token.value,
      mapping: fieldsSelected ? JSON.stringify(fieldsSelected) : '',
    })) data.set(name, value);
    if (action === 'commit') {
      data.set('preview_token', approval.token);
      data.set('confirm', '1');
      if (validOnly.checked) data.set('valid_only', '1');
    } else {
      clearReview();
      if (action === 'headers') columnsReady = false;
    }
    busy = true;
    controls();
    status.textContent = action === 'commit' ?
      (english ? 'Saving books …' : 'Bücher werden gespeichert …') :
      (english ? 'Checking file …' : 'Datei wird geprüft …');
    try {
      const response = await fetch(form.dataset.endpoint, {
        method: 'POST', body: data, credentials: 'same-origin', cache: 'no-store', redirect: 'error',
      });
      const result = await response.json();
      if (!response.ok) {
        if (action === 'commit') clearReview();
        status.textContent = messages[result.error] || (english ?
          'The file could not be processed.' : 'Die Datei konnte nicht verarbeitet werden.');
        return;
      }
      if (action === 'headers') {
        showColumns(result.headers);
        status.textContent = english ? 'Columns found. Check the mapping.' : 'Spalten erkannt. Prüfe die Zuordnung.';
      } else if (action === 'preview') {
        showReview(result);
        status.textContent = english ? 'Preview ready. Nothing has been saved.' :
          'Vorschau bereit. Es wurde noch nichts gespeichert.';
      } else {
        status.textContent = formatSummary(result.summary);
        clearReview();
      }
    } catch {
      if (action === 'commit') clearReview();
      status.textContent = action === 'commit' ? messages.storage_retry : (english ?
        'Connection lost. Check the connection and try again.' :
        'Verbindung unterbrochen. Prüfe die Verbindung und versuche es erneut.');
    } finally {
      busy = false;
      controls();
    }
  }

  form.addEventListener('submit', event => event.preventDefault());
  headers.addEventListener('click', () => run('headers'));
  preview.addEventListener('click', () => run('preview'));
  commit.addEventListener('click', () => run('commit'));
  validOnly.addEventListener('change', controls);
  for (const element of [file, delimiter]) element.addEventListener('change', () => {
    columnsReady = false;
    clearReview();
    status.textContent = '';
  });
  for (const field of fields) field.addEventListener('change', clearReview);
  source.addEventListener('input', clearReview);
  controls();
})();
