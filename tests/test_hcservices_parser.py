"""Tests for HC Services parsers (JSON + HTML)."""

from datetime import date

import pytest

from bharat_courts.hcservices.parser import (
    CaptchaError,
    parse_case_history,
    parse_case_status,
    parse_cause_list,
    parse_orders,
)

# ------------------------------------------------------------------
# JSON response tests (real format from showRecords)
# ------------------------------------------------------------------


def test_parse_case_status_json(hcservices_case_status_json):
    results = parse_case_status(hcservices_case_status_json)
    assert len(results) == 2

    case1 = results[0]
    assert case1.cnr_number == "DLHC010582482024"
    assert case1.case_number == "3/2024"
    # case_type is now sourced from `type_name` (the real portal field)
    assert case1.case_type == "W.P.(C)"
    # registration_number is sourced from `case_no2`
    assert case1.registration_number == "3"
    # filing_number is the long `case_no` string
    assert case1.filing_number == "200300000032024"
    assert case1.petitioner == "ABC INDUSTRIES LTD"
    assert case1.respondent == "STATE POLLUTION CONTROL BOARD & ORS."
    # showRecords does not return status / registration_date
    assert case1.status == ""
    assert case1.registration_date is None

    case2 = results[1]
    assert case2.cnr_number == "DLHC010400092024"
    assert case2.case_type == "CRL.A."
    assert case2.registration_number == "9"
    assert case2.petitioner == "XYZ ENTERPRISES PVT LTD"
    assert case2.status == ""


def test_parse_case_status_json_captcha_error():
    raw = '{"con":"Invalid Captcha"}'
    with pytest.raises(CaptchaError):
        parse_case_status(raw)


def test_parse_case_status_json_empty():
    raw = '{"con":[],"totRecords":"0","Error":""}'
    results = parse_case_status(raw)
    assert results == []


# ------------------------------------------------------------------
# HTML response tests (legacy fallback)
# ------------------------------------------------------------------


def test_parse_case_status(hcservices_case_status_html):
    results = parse_case_status(hcservices_case_status_html)
    assert len(results) == 2

    case1 = results[0]
    assert case1.case_number == "WP(C)/12345/2024"
    assert case1.petitioner == "ABC Industries Ltd"
    assert case1.respondent == "Union of India"
    assert case1.status == "Pending"
    assert case1.registration_date == date(2024, 1, 20)

    case2 = results[1]
    assert case2.case_number == "CRL.A./567/2023"
    assert case2.petitioner == "State of Delhi"
    assert case2.respondent == "XYZ Enterprises"
    assert case2.status == "Disposed"


def test_parse_case_status_empty():
    assert parse_case_status("<html><body>No results</body></html>") == []


def test_parse_orders(hcservices_orders_html):
    results = parse_orders(hcservices_orders_html, base_url="https://hcservices.ecourts.gov.in")
    assert len(results) == 2

    order1 = results[0]
    assert order1.order_date == date(2024, 2, 15)
    assert order1.order_type == "Judgment"
    assert "Division Bench" in order1.judge
    assert order1.pdf_url.endswith("order_123.pdf")

    order2 = results[1]
    assert order2.order_type == "Interim Order"


def test_parse_orders_json():
    """Test parse_orders with JSON response containing orderurlpath."""
    import json

    records = [
        {
            "cino": "DLHC010582482024",
            "type_name": "WP(C)",
            "case_no2": "3",
            "case_year": "2024",
            "orderurlpath": "enc_path_abc123",
        },
        {
            "cino": "DLHC010400092024",
            "type_name": "CRL.A.",
            "case_no2": "567",
            "case_year": "2023",
            "orderurlpath": "enc_path_def456",
        },
    ]
    raw = json.dumps(
        {
            "con": [json.dumps(records)],
            "totRecords": "2",
            "Error": "",
        }
    )

    results = parse_orders(
        raw,
        base_url="https://hcservices.ecourts.gov.in/hcservices",
        bench_code="1",
        state_code="26",
    )
    assert len(results) == 2

    order1 = results[0]
    assert "display_pdf.php" in order1.pdf_url
    assert "filename=enc_path_abc123" in order1.pdf_url
    assert "cino=DLHC010582482024" in order1.pdf_url
    assert "cCode=1" in order1.pdf_url
    assert "state_code=26" in order1.pdf_url
    assert "caseno=WP(C)/3/2024" in order1.pdf_url

    order2 = results[1]
    assert "enc_path_def456" in order2.pdf_url
    assert "CRL.A./567/2023" in order2.pdf_url


def test_parse_orders_json_no_orderurlpath():
    """Records without orderurlpath are skipped."""
    import json

    records = [{"cino": "DLHC01", "case_no2": "1", "case_year": "2024"}]
    raw = json.dumps({"con": [json.dumps(records)], "totRecords": "1", "Error": ""})
    results = parse_orders(raw)
    assert results == []


def test_parse_orders_empty():
    assert parse_orders("<html></html>") == []


def test_parse_cause_list(hcservices_cause_list_html):
    results = parse_cause_list(
        hcservices_cause_list_html, base_url="https://hcservices.ecourts.gov.in/hcservices"
    )
    assert len(results) == 2

    entry1 = results[0]
    assert entry1.serial_number == 1
    assert "DIVISION BENCH" in entry1.bench
    assert entry1.cause_list_type == "COMPLETE CAUSE LIST"
    assert "display_causelist_pdf.php" in entry1.pdf_url

    entry2 = results[1]
    assert entry2.serial_number == 2
    assert "SINGLE BENCH" in entry2.bench
    assert entry2.pdf_url != ""


def test_parse_cause_list_empty():
    assert parse_cause_list("<html></html>") == []


# ------------------------------------------------------------------
# Case history tests (o_civil_case_history.php)
# ------------------------------------------------------------------


def test_parse_case_history(hcservices_case_history_html):
    # Fixture is a real captured Delhi HC o_civil_case_history.php page
    # (O.M.P. 4/2024). The HC layout has no "Business on Date" table — the
    # hearing timeline is derived from the dated orders table.
    history = parse_case_history(
        hcservices_case_history_html, base_url="https://hcservices.ecourts.gov.in/hcservices"
    )

    # CNR is shown dash-formatted on the page; parser collapses to canonical.
    assert history.cnr_number == "DLHC010113912024"
    assert history.filing_number == "O.M.P. /102456/2024"
    assert history.filing_date == date(2024, 3, 1)
    assert history.registration_number == "O.M.P. /4/2024"
    assert history.registration_date == date(2024, 3, 5)
    assert history.stage == "FRESH MATTERS and IAS"
    # case_type has no explicit label — derived from the number prefix.
    assert history.case_type == "O.M.P."
    # Parties come from the Petitioner/Respondent_Advocate spans (not a table).
    assert history.petitioner == "ABHISHEK SINGHAL"
    assert history.respondent == "DELHI DEVELOPMENT AUTHORITY"
    # Verbose "11th August 2026" date form is parsed too.
    assert history.first_hearing_date == date(2024, 3, 6)
    assert history.next_hearing_date == date(2026, 8, 11)
    assert "JUSTICE" in history.judge

    # The dated timeline — the core deliverable.
    assert len(history.orders) == 11
    assert len(history.events) == 11
    first_order = history.orders[0]
    assert first_order.order_date == date(2024, 3, 6)
    assert "JUSTICE" in first_order.judge
    assert "display_pdf.php" in first_order.pdf_url
    # Events derived from the orders carry the same dates + judges.
    assert history.events[0].business_date == date(2024, 3, 6)
    assert history.events[0].judge == first_order.judge


def test_parse_case_history_empty():
    history = parse_case_history("<html><body>No record found</body></html>")
    assert history.cnr_number == ""
    assert history.events == []
    assert history.orders == []
