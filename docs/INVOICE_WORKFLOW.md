# Invoice creation workflow

Invoices can be started from **Finance → Invoices → Create invoice** or from
an open task on that task's contact page. The customer selector searches
contacts the signed-in user may manage. A task-started invoice stays scoped to
the task's customer.

The existing invoice editor remains the single creation path. It supports
multiple manually entered or catalog/project/appointment-derived positions,
editing and removal, and moving positions up or down. Quantity units use the
UNECE codes offered in the editor (piece, hour, day, month, metre, kilogram,
litre and kilowatt hour); the server validates these codes before saving.
Net, VAT and gross totals are recalculated on the server using the existing
per-line two-decimal rounding rules.

Saving creates or updates an editable draft without consuming a final invoice
number. Drafts can be reopened from their invoice detail page and have a
watermarked PDF preview. Finalization uses the existing locked number sequence,
validation and immutable-invoice workflow. Starting from a task stores the task
identifier on the invoice; the task's contact page and invoice detail page show
the reciprocal navigation when the user is authorized to access both records.
Creating an invoice never completes the task automatically.
If a draft changes after an editor was opened elsewhere, saving the stale form is
rejected with HTTP 409; reload the latest draft before continuing to prevent
one session from silently replacing another session's changes.

The invoice overview has a text search and a payment status filter. Open
**Advanced filters** to select a project, a linked invoice, or an inclusive
range of invoice issue dates. Status shortcuts keep the other filters.
**Export results as CSV** downloads the current results as UTF-8 with a
semicolon delimiter. The download uses the same contact permissions and
contains the invoice number, customer, issue date, due date, status, currency,
gross amount and outstanding amount.

Invoice and task access is checked server-side. The invoice draft editor and
finalization routes retain the application's authenticated mutation/CSRF
protections. The customer, address, line values, VAT rates, unit codes, and
project/appointment sources continue to be validated by the existing invoice
backend.

## Edit a draft in an external editor

Open a saved draft in the invoice overview and select **Export draft (JSON)**.
Edit the header and position values in a JSON or text editor. Decimal values
are strings (for example `"19.50"`). Keep the format marker, draft ID,
revision and the numbered existing positions unchanged. New manual positions
can be appended; use the standard editor to remove or reorder existing
positions or change contact, address, template or bank details. The JSON is
not an issued invoice and does not include bank details or internal notes.

Upload it from the same draft's **Edit outside SimpleOffice** section.
SimpleOffice recalculates net, VAT, gross and proposed credit allocation and
shows changes before saving anything. **Apply to draft** performs the save;
a concurrent change, an expired preview, or a separately finalized invoice
blocks the import. Re-export a changed draft before applying external edits.

Then reopen the draft and use the standard **Finalize** action to generate
the invoice PDF with embedded ZUGFeRD data. The existing finalization and
validation steps remain separate. The XRechnung XML, when needed, is available
through the existing e-invoice release workflow. The import itself does not
assign a final invoice number, release the invoice, or send it.
