#!/usr/bin/env python3
"""Live example: fetch a case's full hearing history (M1 proof).

Proves the new ``case_history`` path end-to-end against the live portals:
search for a case, then pull its chronological hearing timeline (business
date, next date, purpose, judge) plus orders.

Usage:
    cd bharat-courts
    pip install -e ".[ocr]"

    # High Court: <court> <case_type_code> <case_number> <year> [bench_code]
    python examples/live_case_history.py hc delhi 134 12345 2024

    # District: <state> <dist> <complex> <est> <case_type> <number> <year>
    python examples/live_case_history.py district 8 1 1080010 2 1 5 2024

The HC case_type/bench codes come from ``list_case_types`` / ``list_benches``;
the district state/dist/complex codes come from the ``list_*`` discovery calls
(see ``live_search.py``). CAPTCHAs are auto-solved with ddddocr.
"""

import asyncio
import sys

from bharat_courts.captcha.ocr import OCRCaptchaSolver
from bharat_courts.courts import get_court
from bharat_courts.districtcourts.client import DistrictCourtClient
from bharat_courts.hcservices.client import HCServicesClient
from bharat_courts.models import CaseHistory


def _print_history(history: CaseHistory) -> None:
    print(f"\n  CNR:      {history.cnr_number}")
    print(f"  Case:     {history.case_type} {history.registration_number}")
    print(f"  Parties:  {history.petitioner}  v  {history.respondent}")
    print(f"  Status:   {history.status or '?'}  |  Stage: {history.stage or '?'}")
    print(f"  Next:     {history.next_hearing_date}")
    print(f"\n  Hearings ({len(history.events)}):")
    for ev in history.events:
        print(
            f"    {ev.business_date}  ->  {ev.next_date}"
            f"   {ev.purpose or '-':<18}  {ev.judge}"
        )
    print(f"\n  Orders ({len(history.orders)}):")
    for od in history.orders:
        print(f"    {od.order_date}  {od.pdf_url}")


async def hc_history(court_code, case_type, case_number, year, bench_code="1"):
    court = get_court(court_code)
    if not court:
        print(f"Unknown court: {court_code}")
        return
    solver = OCRCaptchaSolver()
    async with HCServicesClient(captcha_solver=solver) as client:
        print(f"[1/2] Searching {court.name} for {case_type}/{case_number}/{year}...")
        cases = await client.case_status(
            court,
            case_type=case_type,
            case_number=case_number,
            year=year,
            bench_code=bench_code,
        )
        if not cases:
            print("  No case found.")
            return
        case = cases[0]
        print(f"  Found CNR {case.cnr_number}")

        print("[2/2] Fetching case history (same session, no new CAPTCHA)...")
        history = await client.case_history(
            court,
            cino=case.cnr_number,
            case_no=case.filing_number,
            bench_code=bench_code,
        )
        _print_history(history)


async def district_history(
    state, dist, complex_code, est, case_type, case_number, year
):
    solver = OCRCaptchaSolver()
    async with DistrictCourtClient(captcha_solver=solver) as client:
        print(f"[1/2] Searching district complex {complex_code} for "
              f"{case_type}/{case_number}/{year}...")
        cases = await client.case_status(
            state_code=state,
            dist_code=dist,
            court_complex_code=complex_code,
            est_code=est,
            case_type=case_type,
            case_number=case_number,
            year=year,
        )
        if not cases:
            print("  No case found.")
            return
        case = cases[0]
        cino = case.cnr_number
        print(f"  Found CNR {cino}")

        print("[2/2] Fetching case history via viewHistory (same session)...")
        history = await client.case_history(
            state_code=state,
            dist_code=dist,
            court_complex_code=complex_code,
            est_code=est,
            cino=cino,
            case_no=case.filing_number,
        )
        _print_history(history)


def main():
    print("=== bharat-courts Case History Example (M1) ===")
    if len(sys.argv) < 2:
        print(__doc__)
        return
    mode = sys.argv[1]
    args = sys.argv[2:]
    if mode == "hc":
        asyncio.run(hc_history(*args))
    elif mode == "district":
        asyncio.run(district_history(*args))
    else:
        print(f"Unknown mode: {mode!r} (use 'hc' or 'district')")


if __name__ == "__main__":
    main()
