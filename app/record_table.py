"""Read-only sorting and filtering for server-rendered expandable record tables."""

from .inventory_asset_types import is_software_type
from .object_table_properties import FIELD_COLUMN, apply_property, property_context


def select_records(records, args, columns, *, default_sort, filters=()):
    """Use only adapter-declared fields; never derive a lookup from arbitrary input."""
    keys = frozenset(key for key, _ in columns)
    sort = args.get("sort", default_sort)
    if sort not in keys:
        sort = default_sort
    descending = args.get("order") == "desc"
    def normalized(record, key):
        return str(record.get(key) or "").strip().casefold()

    # Compare exactly what the dropdown submits. Truncating a stored path
    # can select a different item whose path is the same shortened prefix.
    selected = {key: args.get(key, "").strip() for key in filters}
    requested = {key: value.casefold() for key, value in selected.items() if value}
    options = {
        key: sorted({str(row.get(key) or "").strip() for row in records} - {""}, key=str.casefold)
        for key in filters
    }
    filtered = [
        row for row in records
        if all(normalized(row, key) == value for key, value in requested.items())
    ]
    filtered.sort(key=lambda row: normalized(row, default_sort))
    filtered.sort(key=lambda row: normalized(row, sort), reverse=descending)
    return filtered, selected, options, sort, descending


def catalog_table(store, query, args, *, english):
    """Reuse the authorized catalog read; discover known fields before name search."""
    software = args.get("asset") == "software"
    table = args.get("view") == "table"
    catalog = store.objects("" if table else query)
    if software:
        catalog = [item for item in catalog if is_software_type(item.get("type"))]
    found = store.search_objects(catalog, query) if table else catalog
    return found, software, object_table_context(found, args, english=english, field_scope=catalog)


def object_table_context(records, args, *, english, field_scope=None):
    """Adapt the object catalog without introducing a parallel data store."""
    if args.get("view") != "table":
        return {"objects": records, "table_view": False}
    columns = [
        ("name", "Name"), ("type", "Type" if english else "Typ"), ("status", "Status"),
        ("location", "Location" if english else "Ort"), ("identifier", "Identifier" if english else "Kennung"),
    ]
    rows, selected, options, sort, descending = select_records(
        records, args, columns, default_sort="name", filters=("type", "status", "location")
    )
    visible = set(args.getlist("column")) if args.get("columns_set") == "1" else {"type", "status", "location"}
    custom = property_context(records if field_scope is None else field_scope, args, selected_type=selected["type"])
    custom_sort = bool(custom["field"] and args.get("sort") == FIELD_COLUMN)
    rows = apply_property(rows, custom, sort=custom_sort, descending=descending)
    visible_columns = [column for column in columns if column[0] == "name" or column[0] in visible]
    if custom["field"]:
        visible_columns.append((FIELD_COLUMN, custom["field"]))
    return {
        "objects": rows, "table_view": True, "table_columns": columns, "table_visible": visible,
        "table_visible_columns": visible_columns, "table_property": custom,
        "table_filters": selected, "table_options": options, "table_sort": FIELD_COLUMN if custom_sort else sort, "table_desc": descending,
    }
