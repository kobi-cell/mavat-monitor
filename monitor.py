"""Monitor a Mavat (Israeli urban planning) page for changes.

Fetches the page with a headless browser, extracts status / documents /
last-update date, compares against last_state.json, and emails on change.
Also sends a weekly "no change" email on Sunday mornings.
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
RECIPIENT = "kobi@workies.co.il"
CATEGORIES = ["החלטות", "פרוטוקולים", "סדר יום"]


def fetch_state() -> dict[str, Any]:
    """Load the page, wait for it to settle, extract the three blocks."""
    launch_kwargs: dict[str, Any] = {"headless": True}
    exe = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE")
    if exe:
        launch_kwargs["executable_path"] = exe
    with sync_playwright() as p:
        browser = p.chromium.launch(**launch_kwargs)
        context = browser.new_context(
            locale="he-IL",
            ignore_https_errors=True,
            user_agent=(
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            ),
        )
        page = context.new_page()
        page.goto(URL, wait_until="domcontentloaded", timeout=60_000)
        try:
            page.wait_for_load_state("networkidle", timeout=30_000)
        except Exception:
            pass
        page.wait_for_timeout(5_000)
        html = page.content()
        data = page.evaluate(
            """() => {
                const text = document.body ? document.body.innerText : "";
                const links = Array.from(document.querySelectorAll("a"))
                    .map(a => ({ text: (a.innerText || "").trim(), href: a.href }))
                    .filter(l => l.text);
                return { text, links };
            }"""
        )
        browser.close()

    return extract_blocks(data["text"], data["links"], html)


def extract_blocks(text: str, links: list[dict[str, str]], html: str) -> dict[str, Any]:
    """Pull status, documents per category, and last-update date out of the page."""
    status = _find_status(text)
    last_update = _find_last_update(text)
    documents = _group_documents_by_category(text, links)

    return {
        "status": status,
        "documents": documents,
        "last_update": last_update,
    }


def _find_status(text: str) -> str | None:
    # Look for a line that contains a status keyword. Mavat surfaces the status
    # near the top of the page under a label like "סטטוס" or "מצב התוכנית".
    keywords = ["הופקד", "בבדיקה", "אושרה", "אושר", "פורסם", "מתוכנן", "בטיפול", "בהכנה"]
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    for i, line in enumerate(lines):
        if any(k in line for k in ("סטטוס", "מצב התוכנית", "מצב סטטוטורי")):
            # Status value is usually on the same line after ":" or on the next line.
            parts = line.split(":", 1)
            if len(parts) == 2 and parts[1].strip():
                return parts[1].strip()
            if i + 1 < len(lines):
                return lines[i + 1]
        if any(k == line or line.startswith(k) for k in keywords):
            return line
    return None


def _find_last_update(text: str) -> str | None:
    import re

    patterns = [
        r"תאריך עדכון[^:]*:\s*([0-9./-]+)",
        r"עודכן[^:]*:\s*([0-9./-]+)",
        r"עדכון אחרון[^:]*:\s*([0-9./-]+)",
    ]
    for pat in patterns:
        m = re.search(pat, text)
        if m:
            return m.group(1).strip()
    # Fallback: any dd/mm/yyyy near an "עדכון" word.
    m = re.search(r"עדכון[^0-9]{0,30}(\d{1,2}[./-]\d{1,2}[./-]\d{2,4})", text)
    if m:
        return m.group(1)
    return None


def _group_documents_by_category(
    text: str, links: list[dict[str, str]]
) -> dict[str, list[dict[str, str]]]:
    """Return {category: [{title, href}, ...]}.

    Splits the page text by category headers and collects links whose text
    appears inside each section.
    """
    lines = text.splitlines()
    sections: dict[str, list[str]] = {c: [] for c in CATEGORIES}
    current: str | None = None
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        matched = None
        for c in CATEGORIES:
            if stripped == c or stripped.startswith(c):
                matched = c
                break
        if matched:
            current = matched
            continue
        # Stop collecting if we hit another header-looking line.
        if current and len(stripped) < 2:
            continue
        if current:
            sections[current].append(stripped)

    result: dict[str, list[dict[str, str]]] = {c: [] for c in CATEGORIES}
    for category, section_lines in sections.items():
        seen = set()
        section_blob = "\n".join(section_lines)
        for link in links:
            title = link["text"]
            if not title or title in seen:
                continue
            if title in section_blob:
                result[category].append({"title": title, "href": link["href"]})
                seen.add(title)
    return result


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
    changes: list[str] = []
    if old.get("status") != new.get("status"):
        changes.append(
            f"סטטוס השתנה: '{old.get('status')}' → '{new.get('status')}'"
        )
    if old.get("last_update") != new.get("last_update"):
        changes.append(
            f"תאריך עדכון אחרון השתנה: "
            f"'{old.get('last_update')}' → '{new.get('last_update')}'"
        )
    old_docs = old.get("documents") or {}
    new_docs = new.get("documents") or {}
    for category in CATEGORIES:
        old_titles = {d["title"] for d in old_docs.get(category, [])}
        new_titles = {d["title"] for d in new_docs.get(category, [])}
        added = new_titles - old_titles
        removed = old_titles - new_titles
        if added:
            changes.append(f"נוספו מסמכים בקטגוריה '{category}': " + ", ".join(sorted(added)))
        if removed:
            changes.append(
                f"הוסרו מסמכים בקטגוריה '{category}': " + ", ".join(sorted(removed))
            )
    return changes


def format_change_email(changes: list[str], new: dict[str, Any]) -> str:
    doc_lines = []
    for category in CATEGORIES:
        docs = (new.get("documents") or {}).get(category, [])
        doc_lines.append(f"- {category}: {len(docs)} מסמכים")
    body = [
        f"זוהה שינוי בתוכנית {PLAN_LABEL}.",
        "",
        "שינויים:",
        *[f"• {c}" for c in changes],
        "",
        "מצב נוכחי:",
        f"- סטטוס: {new.get('status') or 'לא זוהה'}",
        f"- תאריך עדכון אחרון: {new.get('last_update') or 'לא זוהה'}",
        *doc_lines,
        "",
        f"קישור: {URL}",
    ]
    return "\n".join(body)


def format_weekly_email(state: dict[str, Any]) -> str:
    body = [
        f"סיכום שבועי עבור תוכנית {PLAN_LABEL}: לא חלו שינויים בשבוע האחרון.",
        "",
        "מצב נוכחי:",
        f"- סטטוס: {state.get('status') or 'לא זוהה'}",
        f"- תאריך עדכון אחרון: {state.get('last_update') or 'לא זוהה'}",
        "",
        f"קישור: {URL}",
    ]
    return "\n".join(body)


def send_email(subject: str, body: str) -> None:
    host = os.environ.get("SMTP_HOST", "smtp.gmail.com")
    port = int(os.environ.get("SMTP_PORT", "465"))
    user = os.environ["SMTP_USER"]
    password = os.environ["SMTP_PASSWORD"]
    sender = os.environ.get("SMTP_FROM", user)

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = RECIPIENT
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
    args = parser.parse_args()

    new_state = fetch_state()
    old_state = load_last_state()
    changes = diff_state(old_state, new_state)
    changed = old_state is None or any(
        not c.startswith("ריצה ראשונה") for c in changes
    ) and bool(changes)

    print("Fetched state:", json.dumps(new_state, ensure_ascii=False, indent=2))
    print("Changes:", changes)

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
