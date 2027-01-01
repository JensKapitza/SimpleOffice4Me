/* Pick existing work without implicitly saving or pricing an invoice. */
const InvoiceProjectPicker = (() => {
  "use strict";
  function bind({body, trigger, panel, target, endpoint, addLine, labels, fetcher = fetch}) {
    const selected = item => Array.from(body.querySelectorAll("tr")).some(row =>
      row.querySelector('[name="line_project_id"]').value === item.project_id &&
      row.querySelector('[name="line_source_type"]').value === item.source_type &&
      row.querySelector('[name="line_source_id"]').value === item.source_id);
    trigger.addEventListener("click", async () => {
      panel.hidden = false;
      trigger.disabled = true;
      target.textContent = labels.loading;
      try {
        const response = await fetcher(endpoint, {headers: {Accept: "application/json"}});
        if (!response.ok) throw new Error("work items unavailable");
        const data = await response.json();
        if (!Array.isArray(data.items)) throw new Error("invalid work response");
        target.replaceChildren();
        const items = data.items.filter(item => !selected(item));
        if (!items.length) target.textContent = labels.none;
        for (const item of items) {
          const button = document.createElement("button");
          button.type = "button";
          button.className = "list-group-item list-group-item-action";
          button.textContent = `${item.project_title} · ${item.description} · ${(item.minutes / 60).toLocaleString("de-DE")} h`;
          button.addEventListener("click", () => {
            if (!selected(item)) addLine(item);
            button.remove();
            if (!target.children.length) target.textContent = labels.none;
          });
          target.append(button);
        }
      } catch {
        target.textContent = labels.error;
      } finally {
        trigger.disabled = false;
      }
    });
  }
  return {bind};
})();
