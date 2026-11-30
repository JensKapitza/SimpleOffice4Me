"""Read-only sorting and filtering for server-rendered expandable record tables."""



def select_records(records, args, columns, *, default_sort, filters=()):
    """Use only adapter-declared fields; never derive a lookup from arbitrary input."""
    keys = frozenset(key for key, _ in columns)
    sort = args.get("sort", default_sort)
    if sort not in keys:
        sort = default_sort
    descending = args.get("order") == "desc"
    def normalized(record, key):
        return str(record.get(key) or "").strip().casefold()

    selected = {key: args.get(key, "").strip()[:120] for key in filters}
    options = {
        key: sorted({str(row.get(key) or "").strip() for row in records} - {""}, key=str.casefold)
        for key in filters
    }
    filtered = [
        row for row in records
        if all(not value or normalized(row, key) == value.casefold() for key, value in selected.items())
    ]
    filtered.sort(key=lambda row: normalized(row, default_sort))
    filtered.sort(key=lambda row: normalized(row, sort), reverse=descending)
    return filtered, selected, options, sort, descending
