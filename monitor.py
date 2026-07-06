"""Monitor a Mavat (Israeli urban planning) plan page for changes.

The Mavat SV4 page is an Angular SPA — scraping its DOM text is fragile (nav and
footer links leak into the result). Instead we load the page with a headless
browser and capture the SPA's OWN backend response (/rest/api/SV4/1?mid=...),
which is clean JSON: status, edition date, and per-category document lists.
Diffs against last_state.json and emails on change; weekly "no change" email on
Sunday mornings.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import smtplib
import ssl
import sys
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from playwright.sync_api import sync_playwright

URL = "https://mavat.iplan.gov.il/SV4/1/99005326980/310"
PLAN_LABEL = "תתל/140"
STATE_FILE = Path(__file__).parent / "last_state.json"
DEFAULT_RECIPIENT = "kobi@workies.co.il"  # override with MAIL_TO


def fetch_api_payload() -> dict[str, Any]:
    """Open the plan page and capture the SPA's SV4 JSON (passes bot protection)."""
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            locale="he-IL",
            user_agent=(
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            ),
        )
        page = context.new_page()
        with page.expect_response(
            lambda r: "/rest/api/SV4/1" in r.url and r.status == 200,
            timeout=60_000,
        ) as resp_info:
            page.goto(URL, wait_until="domcontentloaded", timeout=60_000)
        data = resp_info.value.json()
        browser.close()
    if not isinstance(data, dict) or "planDetails" not in data:
        raise RuntimeError("תשובת ה-API של מבא\"ת לא בפורמט הצפוי (אין planDetails)")
    return data


def _doc_list(data: dict[str, Any], keys: list[str]) -> list[str]:
    """Flatten document rows from the given arrays into 'name (date)' strings."""
    out: list[str] = []
    for key in keys:
        for row in data.get(key) or []:
            name = (row.get("DOC_NAME") or "").strip()
            date = (row.get("EDITING_DATE") or row.get("INTERNAL_OPEN_DATE") or "").strip()
            if name:
                out.append(f"{name} ({date})" if date else name)
    return sorted(set(out))


def state_from_api(data: dict[str, Any]) -> dict[str, Any]:
    """Reduce the SV4 payload to the fields worth monitoring."""
    pd = data.get("planDetails") or {}
    documents = {
        "מסמכי התכנית": _doc_list(data, ["rsPlanDocs", "rsPlanDocsGen", "rsPlanDocsAdd", "rsTasrit", "rsInstructions"]),
        "נוסחי פרסום": _doc_list(data, ["rsPubDocs"]),
        "מסמכי ישיבות (החלטות/פרוטוקולים)": _doc_list(data, ["rsMeetingsDocs"]),
        "פרסומים": sorted(
            {
                f"{(r.get('LIS_DESC') or '').strip()} ({(r.get('EIS_DATE') or '').strip()})"
                for r in data.get("rsInternet") or []
                if (r.get("LIS_DESC") or "").strip()
            }
        ),
        "ישיבות ועדה": sorted(
            {
                f"{(r.get('COMMITTE_NAME') or '').strip()} — ישיבה {r.get('MEETING_NO')} ({(r.get('MEETING_DATE') or '').strip()})"
                for r in data.get("rsDes") or []
                if (r.get("COMMITTE_NAME") or "").strip()
            }
        ),
        "התנגדויות": sorted(
            {
                (r.get("OPP_NAME") or r.get("DOC_NAME") or json.dumps(r, ensure_ascii=False)[:80]).strip()
                for r in data.get("rsOppositions") or []
            }
        ),
    }
    return {
        "plan": {"name": (pd.get("E_NAME") or "").strip(), "number": (pd.get("NUMB") or "").strip()},
        "status": (data.get("shortStatus") or data.get("mainStatus") or "").strip() or None,
        "status_date": (data.get("statusDate") or "").strip() or None,
        "last_update": (pd.get("EDITION_DATE") or "").strip() or None,
        "documents": documents,
    }


def load_last_state() -> dict[str, Any] | None:
    if not STATE_FILE.exists():
        return None
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None


def save_state(state: dict[str, Any]) -> None:
    payload = {**state, "fetched_at": dt.datetime.utcnow().isoformat() + "Z"}
    STATE_FILE.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def diff_state(old: dict[str, Any] | None, new: dict[str, Any]) -> list[str]:
    """Return a human-readable list of what changed, in Hebrew."""
    if old is None:
        return ["ריצה ראשונה — נשמר מצב התחלתי."]
    if "plan" not in old:
        # State written by the old DOM-scraping version — establish a new baseline.
        return ["המוניטור שודרג לקריאת ה-API הרשמי של מבא\"ת — נשמר מצב בסיס חדש (ראו 'מצב נוכחי')."]
    changes: list[str] = []
    if old.get("status") != new.get("status"):
        changes.append(f"סטטוס השתנה: '{old.get('status')}' → '{new.get('status')}'")
    if old.get("status_date") != new.get("status_date"):
        changes.append(
            f"תאריך סטטוס השתנה: '{old.get('status_date')}' → '{new.get('status_date')}'"
        )
    if old.get("last_update") != new.get("last_update"):
        changes.append(
            f"תאריך גרסה/עדכון השתנה: '{old.get('last_update')}' → '{new.get('last_update')}'"
        )
    old_docs = old.get("documents") or {}
    new_docs = new.get("documents") or {}
    for category in sorted(set(old_docs) | set(new_docs)):
        old_titles = set(old_docs.get(category, []))
        new_titles = set(new_docs.get(category, []))
        added = new_titles - old_titles
        removed = old_titles - new_titles
        if added:
            changes.append(f"נוספו בקטגוריה '{category}': " + ", ".join(sorted(added)))
        if removed:
            changes.append(f"הוסרו בקטגוריה '{category}': " + ", ".join(sorted(removed)))
    return changes


def _current_state_lines(state: dict[str, Any]) -> list[str]:
    plan = state.get("plan") or {}
    lines = [
        "מצב נוכחי:",
        f"- תוכנית: {plan.get('number') or PLAN_LABEL} — {plan.get('name') or ''}".rstrip(" —"),
        f"- סטטוס: {state.get('status') or 'לא זוהה'} ({state.get('status_date') or '—'})",
        f"- תאריך גרסה/עדכון: {state.get('last_update') or 'לא זוהה'}",
    ]
    for category, docs in (state.get("documents") or {}).items():
        lines.append(f"- {category}: {len(docs)}")
    return lines


def format_change_email(changes: list[str], new: dict[str, Any]) -> str:
    body = [
        f"זוהה שינוי בתוכנית {PLAN_LABEL}.",
        "",
        "שינויים:",
        *[f"• {c}" for c in changes],
        "",
        *_current_state_lines(new),
        "",
        f"קישור: {URL}",
    ]
    return "\n".join(body)


def format_weekly_email(state: dict[str, Any]) -> str:
    body = [
        f"סיכום שבועי עבור תוכנית {PLAN_LABEL}: לא חלו שינויים בשבוע האחרון.",
        "",
        *_current_state_lines(state),
        "",
        f"קישור: {URL}",
    ]
    return "\n".join(body)


def send_email(subject: str, body: str) -> None:
    # `or` (not .get defaults): workflow secrets that are unset arrive as EMPTY
    # strings, which would otherwise shadow the defaults and crash int()/login.
    host = os.environ.get("SMTP_HOST") or "smtp.gmail.com"
    port = int(os.environ.get("SMTP_PORT") or "465")
    user = os.environ.get("SMTP_USER") or ""
    password = os.environ.get("SMTP_PASSWORD") or ""
    sender = os.environ.get("SMTP_FROM") or user
    recipient = os.environ.get("MAIL_TO") or DEFAULT_RECIPIENT
    if not user or not password:
        raise SystemExit(
            "SMTP_USER / SMTP_PASSWORD חסרים — הגדר repository secrets "
            "(Settings → Secrets and variables → Actions) ואז הרץ שוב."
        )

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = recipient
    msg.set_content(body)

    ctx = ssl.create_default_context()
    with smtplib.SMTP_SSL(host, port, context=ctx) as smtp:
        smtp.login(user, password)
        smtp.send_message(msg)


def is_sunday_morning(now: dt.datetime) -> bool:
    # Python weekday(): Monday=0 ... Sunday=6. We want Sunday.
    return now.weekday() == 6


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch and diff but do not send email or write state.",
    )
    parser.add_argument(
        "--force-weekly",
        action="store_true",
        help="Send the weekly summary email regardless of day.",
    )
    parser.add_argument(
        "--from-file",
        help="Build state from a saved SV4 JSON file instead of fetching (testing).",
    )
    args = parser.parse_args()

    if args.from_file:
        data = json.loads(Path(args.from_file).read_text(encoding="utf-8"))
    else:
        data = fetch_api_payload()
    new_state = state_from_api(data)
    old_state = load_last_state()
    changes = diff_state(old_state, new_state)
    changed = bool(changes)

    print("Fetched state:", json.dumps(new_state, ensure_ascii=False, indent=2))
    print("Changes:", json.dumps(changes, ensure_ascii=False))

    if args.dry_run:
        return 0

    if changed:
        subject = f"[{PLAN_LABEL}] שינוי בתוכנית"
        send_email(subject, format_change_email(changes, new_state))
        save_state(new_state)
        print("Change detected — email sent, state updated.")
        return 0

    now = dt.datetime.utcnow() + dt.timedelta(hours=3)  # Israel time (approx)
    if args.force_weekly or is_sunday_morning(now):
        subject = f"[{PLAN_LABEL}] סיכום שבועי — אין שינוי"
        send_email(subject, format_weekly_email(new_state))
        print("Weekly no-change email sent.")
    else:
        print("No change, not Sunday — nothing to do.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
