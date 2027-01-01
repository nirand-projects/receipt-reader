"""Write receipt lines to the `transaction` tab of the user's spreadsheet.

Rules (_note/design.md, "Google Sheets"):
- rows are found by Line ID in the sheet itself, never by a remembered row number;
- a known Line ID is updated, a new one is appended below the existing rows;
- a line that no longer belongs to the receipt keeps its row with Net amount 0;
- nothing is ever deleted, and only this tab and the columns named below are written.

All changes go out in one spreadsheets.batchUpdate, which Google applies
completely or not at all. Cells are typed values, so text read from a receipt
can never become a formula.
"""

from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal
from urllib.parse import quote

from app.services.google import Google, GoogleError

API = "https://sheets.googleapis.com/v4/spreadsheets"
TAB = "transaction"
LINE_ID, RECEIPT_ID, NET = "Line ID", "Receipt ID", "Net amount"
COLUMNS = [LINE_ID, RECEIPT_ID, "Date", "Vendor", "Document no.", "Description", "Qty", NET, "Category", "Type",
           "PDF link", "Sent at", "Evidence"]


class Link(str):
    """A web address made by the app: shown as a link."""


def cell(value) -> dict:
    """A Python value as a typed Google Sheets cell."""
    if value is None or value == "":
        return {}
    if isinstance(value, bool):
        return {"userEnteredValue": {"boolValue": value}}
    if isinstance(value, (int, float, Decimal)):
        return {"userEnteredValue": {"numberValue": float(value)}}
    if isinstance(value, (date, datetime)):  # Sheets counts days from 1899-12-30
        is_time = isinstance(value, datetime)
        delta = value - datetime(1899, 12, 30) if is_time else value - date(1899, 12, 30)
        fmt = {"type": "DATE_TIME", "pattern": "yyyy-mm-dd hh:mm"} if is_time else {"type": "DATE", "pattern": "yyyy-mm-dd"}
        return {"userEnteredValue": {"numberValue": delta.total_seconds() / 86400},
                "userEnteredFormat": {"numberFormat": fmt}}
    out = {"userEnteredValue": {"stringValue": str(value)}}
    return out | {"userEnteredFormat": {"textFormat": {"link": {"uri": str(value)}}}} if isinstance(value, Link) else out


def _update(sheet_id: int, row: int, col: int, value) -> dict:
    c = cell(value)
    fields = "userEnteredValue" + (",userEnteredFormat.textFormat.link" if isinstance(value, Link)
                                   else ",userEnteredFormat.numberFormat" if "userEnteredFormat" in c else "")
    return {"updateCells": {"start": {"sheetId": sheet_id, "rowIndex": row, "columnIndex": col},
                            "rows": [{"values": [c]}], "fields": fields}}


def title(g: Google, spreadsheet_id: str) -> str:
    return g.call("GET", f"{API}/{spreadsheet_id}", params={"fields": "properties.title"})["properties"]["title"]


def _tab(g: Google, spreadsheet_id: str) -> dict:
    """The tab's properties; creates it when missing. Tab names ignore case, as in Google Sheets."""
    meta = g.call("GET", f"{API}/{spreadsheet_id}", params={"fields": "sheets.properties"})
    for s in meta.get("sheets", []):
        if s["properties"]["title"].casefold() == TAB:
            return s["properties"]
    made = g.call("POST", f"{API}/{spreadsheet_id}:batchUpdate",
                  json={"requests": [{"addSheet": {"properties": {
                      "title": TAB, "gridProperties": {"frozenRowCount": 1}}}}]})
    return made["replies"][0]["addSheet"]["properties"]


def sync_receipt(g: Google, spreadsheet_id: str, receipt_id: str, lines: list[dict], first: bool = False,
                 before_write: Callable[[], None] | None = None) -> dict:
    """Make the sheet match the receipt. `lines`: dicts keyed by COLUMNS. Returns counts.

    first: this receipt was never sent, so rows with its ID belong to something else (the app's
    database was lost and the numbers started again, or a second copy of the app): refuse.
    """
    ids = [x[LINE_ID] for x in lines]
    if len(set(ids)) != len(ids) or not all(ids):
        raise ValueError("every line needs its own Line ID")
    tab = _tab(g, spreadsheet_id)
    sheet_id, grid = tab["sheetId"], tab.get("gridProperties", {})
    name = quote("'" + tab["title"].replace("'", "''") + "'", safe="")
    rows = g.call("GET", f"{API}/{spreadsheet_id}/values/{name}",
                  params={"valueRenderOption": "UNFORMATTED_VALUE"}).get("values", [])

    # columns: by heading; missing ones go to the right of everything that is there
    head = [str(v).strip() for v in rows[0]] if rows else []
    missing = [c for c in COLUMNS if c not in head]
    first_new = max((len(r) for r in rows), default=0)
    col = {c: head.index(c) for c in COLUMNS if c in head} | {c: first_new + i for i, c in enumerate(missing)}
    requests = []
    extra = first_new + len(missing) - grid.get("columnCount", 26)
    if missing and extra > 0:
        requests.append({"appendDimension": {"sheetId": sheet_id, "dimension": "COLUMNS", "length": extra}})
    requests += [_update(sheet_id, 0, col[c], c) for c in missing]

    def at(row: list, c: str) -> str:
        return str(row[col[c]]).strip() if col[c] < len(row) else ""

    where: dict[str, int] = {}
    for i, row in enumerate(rows[1:], 1):
        if (k := at(row, LINE_ID)):
            if k in where and k in ids:
                raise GoogleError(f"Line ID {k} is in the sheet twice (rows {where[k] + 1} and {i + 1}). "
                                  "Remove one of them and send again.")
            where.setdefault(k, i)

    if first:
        taken = [i + 1 for i, row in enumerate(rows[1:], 1) if at(row, RECEIPT_ID) == receipt_id or at(row, LINE_ID) in ids]
        if taken:
            raise GoogleError(f"The sheet already has {receipt_id} (row {taken[0]}), but this receipt was never sent. "
                              "Those rows come from an earlier or another installation of the app. Nothing was changed. "
                              "To send this receipt, change the Line ID and Receipt ID of those rows in the sheet first.")

    new = [x for x in lines if x[LINE_ID] not in where]
    for x in lines:
        if x[LINE_ID] in where:
            requests += [_update(sheet_id, where[x[LINE_ID]], col[c], x.get(c)) for c in COLUMNS]
    gone = [i for k, i in where.items() if k not in ids and at(rows[i], RECEIPT_ID) == receipt_id and at(rows[i], NET) not in ("0", "0.0")]
    requests += [_update(sheet_id, i, col[NET], 0) for i in gone]

    if new:  # explicit rows below the last used one
        start = max(len(rows), 1)
        short = start + len(new) - grid.get("rowCount", 1000)
        if short > 0:
            requests.append({"appendDimension": {"sheetId": sheet_id, "dimension": "ROWS", "length": short}})
        for n, x in enumerate(new):
            requests += [_update(sheet_id, start + n, col[c], x.get(c)) for c in COLUMNS]
    if requests:
        if before_write:
            before_write()
        g.call("POST", f"{API}/{spreadsheet_id}:batchUpdate", json={"requests": requests})
    return {"updated": len(lines) - len(new), "added": len(new), "zeroed": len(gone)}
