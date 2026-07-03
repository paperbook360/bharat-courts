"""Shared parser for the CIS "case history" page.

Both the High Court portal (``o_civil_case_history.php``) and the District
Court portal (``casestatus/viewHistory``) are front-ends over the same CIS
(Case Information System) backend, so the case-history page is rendered as the
same set of HTML tables in both: label/value metadata (case details, status,
parties), a chronological "Case History" table (Judge | Business on Date |
Hearing Date | Purpose), and an orders table.

Keeping the parser here — neutral to either portal — means the two clients
share one implementation and one set of tests for that markup.
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime

from bs4 import BeautifulSoup, Tag

from bharat_courts.models import CaseHistory, CaseHistoryEvent, CaseOrder

logger = logging.getLogger(__name__)

DATE_FORMAT = "%d-%m-%Y"

# History tables sometimes print dates as "10th January 2024" instead of
# DD-MM-YYYY. Try the strict format first, then the verbose one.
_ORDINAL_RE = re.compile(r"(\d{1,2})(st|nd|rd|th)", re.IGNORECASE)
_CNR_RE = re.compile(r"[A-Z]{4}\d{12,}")


def _clean_text(text: str | None) -> str:
    """Strip and normalize whitespace."""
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
    """Return cleaned text for each cell (td/th) in a row."""
    return [_clean_text(c.get_text()) for c in row.find_all(["td", "th"])]


def _collect_label_values(soup: BeautifulSoup, skip: set[int]) -> dict[str, str]:
    """Flatten the label/value metadata tables into a {label: value} dict.

    eCourts renders case metadata as pairwise ``label, value`` cells (often
    two pairs per row: ``Filing Number | 123 | Filing Date | 01-01-2024``).
    We walk every row pairwise and keep the first value seen for each label.
    History/party/order tables are skipped by ``id(table)`` so their columns
    don't pollute the label map.
    """
    out: dict[str, str] = {}
    for table in soup.find_all("table"):
        if id(table) in skip:
            continue
        for row in table.find_all("tr"):
            texts = _row_texts(row)
            for i in range(0, len(texts) - 1, 2):
                key = texts[i].rstrip(":").strip().lower()
                val = texts[i + 1]
                if key and key not in out:
                    out[key] = val
    return out


def _first_label(labels: dict[str, str], *keys: str) -> str:
    """Return the first non-empty value among the given label keys."""
    for key in keys:
        val = labels.get(key)
        if val:
            return val
    return ""


def _looks_like_history_table(table: Tag) -> bool:
    """True if the table's header row names the 'Business on Date' column."""
    if "history_table" in " ".join(table.get("class", [])).lower():
        return True
    first_row = table.find("tr")
    if not first_row:
        return False
    header = " ".join(_row_texts(first_row)).lower()
    return "business on date" in header or ("hearing date" in header and "purpose" in header)


def _looks_like_orders_table(table: Tag) -> bool:
    """True if the table looks like the case's orders/judgment table."""
    if "order_table" in " ".join(table.get("class", [])).lower():
        return True
    first_row = table.find("tr")
    if not first_row:
        return False
    header = " ".join(_row_texts(first_row)).lower()
    return "order date" in header or ("order number" in header and "order" in header)


def _parse_history_rows(table: Tag) -> list[CaseHistoryEvent]:
    """Parse the 'Case History' table (Judge | Business Date | Hearing Date | Purpose)."""
    events: list[CaseHistoryEvent] = []
    for row in table.find_all("tr"):
        if row.find("th"):
            continue
        cols = row.find_all("td")
        if len(cols) < 3:
            continue
        judge = _clean_text(cols[0].get_text())
        business_date = _parse_date(cols[1].get_text())
        next_date = _parse_date(cols[2].get_text()) if len(cols) > 2 else None
        purpose = _clean_text(cols[3].get_text()) if len(cols) > 3 else ""
        if not (business_date or next_date or purpose):
            continue
        events.append(
            CaseHistoryEvent(
                business_date=business_date,
                next_date=next_date,
                purpose=purpose,
                judge=judge,
            )
        )
    return events


def _parse_history_orders(table: Tag, base_url: str, order_path: str) -> list[CaseOrder]:
    """Parse the case's orders table (Order Number | Order Date | link)."""
    orders: list[CaseOrder] = []
    for row in table.find_all("tr"):
        if row.find("th"):
            continue
        cols = row.find_all("td")
        if len(cols) < 2:
            continue
        order_date = _parse_date(cols[1].get_text())
        if not order_date:
            # Some layouts put the date in the first column.
            order_date = _parse_date(cols[0].get_text())
        if not order_date:
            continue
        pdf_url = ""
        link = row.find("a")
        if link and link.get("href"):
            href = link["href"].strip()
            if href.startswith("http"):
                pdf_url = href
            elif base_url:
                pdf_url = f"{base_url}/{order_path.strip('/')}/{href.lstrip('/')}"
            else:
                pdf_url = href
        orders.append(CaseOrder(order_date=order_date, order_type="Order", pdf_url=pdf_url))
    return orders


def parse_cis_case_history(
    raw: str,
    base_url: str = "",
    order_path: str = "cases_qry",
) -> CaseHistory:
    """Parse a CIS case-history page into a :class:`CaseHistory`.

    Works for both the HC (``o_civil_case_history.php``) and District
    (``viewHistory``) history pages, which share CIS markup.

    Args:
        raw: Raw HTML from the history page.
        base_url: Base URL for resolving relative order/PDF links.
        order_path: Path segment under ``base_url`` where order links live
            (``cases_qry`` for HC, ``''`` for district — district order hrefs
            are usually absolute).

    Returns:
        A :class:`CaseHistory`. Treat a blank ``cnr_number`` with no
        ``events`` as "not found".
    """
    soup = BeautifulSoup(raw, "lxml")
    history = CaseHistory()

    # Locate the structured (non-label) tables first so we can both parse them
    # and exclude them from the pairwise label scan.
    history_tables = [t for t in soup.find_all("table") if _looks_like_history_table(t)]
    order_tables = [
        t
        for t in soup.find_all("table")
        if _looks_like_orders_table(t) and t not in history_tables
    ]
    skip = {id(t) for t in history_tables + order_tables}

    labels = _collect_label_values(soup, skip)

    history.case_type = _first_label(labels, "case type")
    history.filing_number = _first_label(labels, "filing number")
    history.filing_date = _parse_date(_first_label(labels, "filing date"))
    history.registration_number = _first_label(labels, "registration number")
    history.registration_date = _parse_date(_first_label(labels, "registration date"))
    cnr = _first_label(labels, "cnr number", "cnr")
    # The CNR value cell sometimes trails a "(Note the CNR ...)" hint.
    cnr_match = _CNR_RE.search(cnr)
    history.cnr_number = cnr_match.group(0) if cnr_match else cnr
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
    history.petitioner = _first_label(labels, "petitioner and advocate", "petitioner")
    history.respondent = _first_label(labels, "respondent and advocate", "respondent")

    if history_tables:
        history.events = _parse_history_rows(history_tables[0])
    if order_tables:
        history.orders = _parse_history_orders(order_tables[0], base_url, order_path)

    logger.info(
        "Parsed CIS case history cnr=%s events=%d orders=%d",
        history.cnr_number or "?",
        len(history.events),
        len(history.orders),
    )
    return history
