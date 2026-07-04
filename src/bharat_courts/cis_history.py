"""Shared parser for the CIS "case history" page.

Both the High Court portal (``o_civil_case_history.php``) and the District
Court portal (``casestatus/viewHistory``) are front-ends over the same CIS
(Case Information System) backend. This parses either into a single
:class:`CaseHistory`.

The layout, confirmed against live pages, is a set of HTML tables:

* ``case_details_table`` — Filing / Registration numbers + dates, CNR (shown
  dash-formatted, e.g. ``DLHC01-011391-2024``).
* a status table (``table_r``) — First/Next hearing date, Stage, Coram, as
  ``<label><strong>label</strong></label> | <strong>value</strong>`` rows.
* an orders table (``order_table``) — the dated record of orders with the
  presiding judge and a PDF link. Columns vary by build, so it is parsed
  **by header name**, not fixed position.
* sometimes an IA table and, on some District builds, a classic
  "Business on Date | Hearing Date | Purpose" history table.

The hearing timeline comes from the business-history table when present
(District), and is otherwise derived from the orders table (the HC pages carry
no separate business table — each order is a dated hearing).
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime

from bs4 import BeautifulSoup, Tag

from bharat_courts.models import CaseHistory, CaseHistoryEvent, CaseOrder

logger = logging.getLogger(__name__)

DATE_FORMAT = "%d-%m-%Y"
_ORDINAL_RE = re.compile(r"(\d{1,2})(st|nd|rd|th)", re.IGNORECASE)
_CNR_RE = re.compile(r"[A-Z]{4}\d{12}")


def _clean_text(text: str | None) -> str:
    if not text:
        return ""
    return re.sub(r"\s+", " ", text.strip())


def _parse_date(text: str) -> date | None:
    """Parse a date in DD-MM-YYYY or "10th January 2024" form."""
    text = _clean_text(text)
    if not text:
        return None
    try:
        return datetime.strptime(text, DATE_FORMAT).date()
    except ValueError:
        pass
    cleaned = _ORDINAL_RE.sub(r"\1", text)
    for fmt in ("%d %B %Y", "%d %b %Y"):
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue
    return None


def _row_texts(row: Tag) -> list[str]:
    return [_clean_text(c.get_text()) for c in row.find_all(["td", "th"])]


def _table_classes(table: Tag) -> str:
    return " ".join(table.get("class", [])).lower()


def _header_texts(table: Tag) -> list[str]:
    first = table.find("tr")
    return [t.lower() for t in _row_texts(first)] if first else []


def _looks_like_orders_table(table: Tag) -> bool:
    if "order_table" in _table_classes(table):
        return True
    header = " ".join(_header_texts(table))
    return "order date" in header or ("order number" in header and "order" in header)


def _looks_like_business_history(table: Tag) -> bool:
    if "history_table" in _table_classes(table):
        return True
    header = " ".join(_header_texts(table))
    return "business on date" in header


def _looks_like_ia_table(table: Tag) -> bool:
    if "iaheading" in _table_classes(table):
        return True
    header = " ".join(_header_texts(table))
    return "ia number" in header or "ia status" in header


def _header_index(header: list[str], *names: str) -> int | None:
    for i, text in enumerate(header):
        if any(n in text for n in names):
            return i
    return None


def _collect_label_values(soup: BeautifulSoup, skip: set[int]) -> dict[str, str]:
    """Flatten the label/value metadata tables into a {label: value} dict.

    Metadata is rendered as pairwise ``label, value`` cells (sometimes two pairs
    per row). We walk every non-skipped table's rows pairwise, keeping the first
    value per label. Order / IA / business-history tables are skipped so their
    columns don't pollute the map.
    """
    out: dict[str, str] = {}
    for table in soup.find_all("table"):
        if id(table) in skip:
            continue
        for row in table.find_all("tr"):
            texts = _row_texts(row)
            for i in range(0, len(texts) - 1, 2):
                key = texts[i].rstrip(":").strip().lower()
                if key and key not in out:
                    out[key] = texts[i + 1]
    return out


def _first_label(labels: dict[str, str], *keys: str) -> str:
    for key in keys:
        if labels.get(key):
            return labels[key]
    return ""


def _party_from_element(soup: BeautifulSoup, class_name: str) -> str:
    """Extract a party name from a Petitioner/Respondent_Advocate element.

    The HC page renders these as ``<span class="Petitioner_Advocate_table">1)
    NAME<br>Advocate- …</span>`` (District builds use a table with the same
    class). Keep the numbered party lines, drop the advocate lines and any
    repeated section label, and strip the ``N)`` prefix.
    """
    el = soup.find(class_=class_name)
    if not el:
        return ""
    names: list[str] = []
    for line in el.get_text("\n", strip=True).split("\n"):
        line = line.strip()
        low = line.lower()
        if not line or low.startswith("advocate"):
            continue
        if low.startswith("petitioner") or low.startswith("respondent"):
            continue
        names.append(re.sub(r"^\d+\)\s*", "", line))
    return "; ".join(names)


def _derive_case_type(number: str) -> str:
    """Derive a case type from a number like 'O.M.P. /4/2024' -> 'O.M.P.'.

    Only used when the page has no explicit 'Case Type' label. Returns '' if the
    leading segment is purely numeric (i.e. the number carries no type prefix).
    """
    head = (number or "").split("/")[0].strip()
    return head if re.search(r"[A-Za-z]", head) else ""


def _resolve_link(row: Tag, base_url: str) -> str:
    link = row.find("a")
    if not link or not link.get("href"):
        return ""
    href = link["href"].strip()
    if href.startswith("http"):
        return href
    if not base_url:
        return href
    if href.startswith("/"):
        return base_url + href
    return f"{base_url}/{href}"


def _parse_orders(table: Tag, base_url: str) -> list[CaseOrder]:
    """Parse the orders table by header name (column order varies by build)."""
    rows = table.find_all("tr")
    if not rows:
        return []
    header = _row_texts(rows[0])
    hl = [h.lower() for h in header]
    date_i = _header_index(hl, "order date", "date of order")
    judge_i = _header_index(hl, "judge", "coram")

    orders: list[CaseOrder] = []
    for row in rows[1:]:
        texts = _row_texts(row)
        if not texts:
            continue
        order_date = None
        if date_i is not None and date_i < len(texts):
            order_date = _parse_date(texts[date_i])
        if order_date is None:  # fall back to the first date-looking cell
            for t in texts:
                order_date = _parse_date(t)
                if order_date:
                    break
        if order_date is None:
            continue
        judge = texts[judge_i] if judge_i is not None and judge_i < len(texts) else ""
        orders.append(
            CaseOrder(
                order_date=order_date,
                order_type="Order",
                judge=judge,
                pdf_url=_resolve_link(row, base_url),
            )
        )
    return orders


def _parse_business_history(table: Tag) -> list[CaseHistoryEvent]:
    """Parse a 'Judge | Business Date | Hearing Date | Purpose' history table.

    Handles both variants seen live: some builds print a header row, others
    (District) start straight into data rows with no header. Columns are mapped
    by header name when a header is present, else by fixed position.
    """
    rows = table.find_all("tr")
    if not rows:
        return []

    first = _row_texts(rows[0])
    first_low = " ".join(first).lower()
    has_header = rows[0].find("th") is not None or (
        "business on date" in first_low
        or ("hearing date" in first_low and "purpose" in first_low)
    )
    header = [h.lower() for h in first] if has_header else []
    judge_i = _header_index(header, "judge", "coram")
    bus_i = _header_index(header, "business on date")
    hear_i = _header_index(header, "hearing date")
    purp_i = _header_index(header, "purpose")
    data_rows = rows[1:] if has_header else rows

    def cell(texts: list[str], idx: int | None, default: int) -> str:
        pos = idx if idx is not None else default
        return texts[pos] if 0 <= pos < len(texts) else ""

    events: list[CaseHistoryEvent] = []
    for row in data_rows:
        if row.find("th"):
            continue
        texts = _row_texts(row)
        if len(texts) < 3:
            continue
        business = _parse_date(cell(texts, bus_i, 1))
        nxt = _parse_date(cell(texts, hear_i, 2))
        purpose = cell(texts, purp_i, 3)
        judge = cell(texts, judge_i, 0)
        if not (business or nxt or purpose):
            continue
        events.append(
            CaseHistoryEvent(business_date=business, next_date=nxt,
                             purpose=purpose, judge=judge)
        )
    return events


def parse_cis_case_history(raw: str, base_url: str = "", order_path: str = "") -> CaseHistory:
    """Parse a CIS case-history page into a :class:`CaseHistory`.

    ``order_path`` is accepted for backwards compatibility but no longer used —
    order links are resolved directly against ``base_url``.
    """
    soup = BeautifulSoup(raw, "lxml")
    history = CaseHistory()

    order_tables = [t for t in soup.find_all("table") if _looks_like_orders_table(t)]
    business_tables = [t for t in soup.find_all("table") if _looks_like_business_history(t)]
    ia_tables = [t for t in soup.find_all("table") if _looks_like_ia_table(t)]
    skip = {id(t) for t in order_tables + business_tables + ia_tables}

    labels = _collect_label_values(soup, skip)

    history.case_type = _first_label(labels, "case type")
    history.filing_number = _first_label(labels, "filing number")
    history.filing_date = _parse_date(_first_label(labels, "filing date"))
    history.registration_number = _first_label(labels, "registration number")
    history.registration_date = _parse_date(_first_label(labels, "registration date"))

    raw_cnr = _first_label(labels, "cnr number", "cnr")
    # CNR is shown dash-formatted (DLHC01-011391-2024) — collapse to canonical.
    collapsed = re.sub(r"[^A-Z0-9]", "", raw_cnr.upper())
    cnr_match = _CNR_RE.search(collapsed)
    history.cnr_number = cnr_match.group(0) if cnr_match else raw_cnr

    history.status = _first_label(labels, "case status", "status")
    history.stage = _first_label(labels, "stage of case", "case stage")
    history.disposal_nature = _first_label(labels, "nature of disposal")
    history.court_number = _first_label(labels, "court number and judge", "court number")
    history.judge = _first_label(labels, "coram", "judge") or history.court_number
    history.first_hearing_date = _parse_date(_first_label(labels, "first hearing date"))
    history.next_hearing_date = _parse_date(_first_label(labels, "next hearing date"))
    history.decision_date = _parse_date(
        _first_label(labels, "decision date", "date of decision")
    )
    history.petitioner = (
        _party_from_element(soup, "Petitioner_Advocate_table")
        or _first_label(labels, "petitioner and advocate", "petitioner")
    )
    history.respondent = (
        _party_from_element(soup, "Respondent_Advocate_table")
        or _first_label(labels, "respondent and advocate", "respondent")
    )
    # No explicit "Case Type" label on HC pages — the type prefixes the number.
    if not history.case_type:
        history.case_type = _derive_case_type(
            history.registration_number or history.filing_number
        )

    if order_tables:
        history.orders = _parse_orders(order_tables[0], base_url)

    if business_tables:
        history.events = _parse_business_history(business_tables[0])
    elif history.orders:
        # HC pages have no business-history table — each order is a dated hearing.
        history.events = [
            CaseHistoryEvent(business_date=o.order_date, next_date=None,
                             purpose="Order", judge=o.judge)
            for o in history.orders
        ]

    logger.info(
        "Parsed CIS case history cnr=%s events=%d orders=%d",
        history.cnr_number or "?", len(history.events), len(history.orders),
    )
    return history
