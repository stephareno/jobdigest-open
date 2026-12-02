# sheet_init.py — `python main.py sheet-init`: create or lay out the Sheet (PUB-10, PUB-23)
#
#   python main.py sheet-init
#
# Google sign-in (GOOGLE_OAUTH_REFRESH_TOKEN, PUB-23) with no GOOGLE_SHEET_ID:
# creates a new Sheet named SHEET_TITLE in the signed-in user's Drive (the
# drive.file permission reaches only files this app creates), writes its ID to
# .env as GOOGLE_SHEET_ID and prints the `gh secret set` command, then lays it
# out as below.
#
# Otherwise it opens the Sheet in GOOGLE_SHEET_ID: as the service account in
# GOOGLE_SERVICE_ACCOUNT_JSON (printing its email: share the Sheet with it as
# Editor), or, signed in, a Sheet an earlier sheet-init created. Then for the
# main tab and the Disqualified tab (sheet_layout.TABS): creates the tab if it
# is missing, writes the header row the pipeline expects, bolds it and freezes it.
#
# Safe to run again: a tab whose header already carries every expected column
# is only re-frozen. A tab with any non-blank row below the header is never
# touched, and the run says which and exits 1. Needs no profile.yaml.

import json
import os

import google_auth
from sheet_layout import TABS

SCOPES = ["https://www.googleapis.com/auth/spreadsheets", "https://www.googleapis.com/auth/drive"]
SHEET_TITLE = "Job Digest Master Sheet"       # PUB-23: the name of a Sheet sheet-init creates
SHEETS_API = "https://sheets.googleapis.com/v4/spreadsheets"


def _client():
    import gspread
    return gspread.authorize(google_auth.credentials(SCOPES))


def _open_book(sheet_id):
    return _client().open_by_key(sheet_id)


def _create_book(title):
    """A new spreadsheet through the Sheets API (spreadsheets.create accepts
    drive.file, so the sign-in path needs no Drive API), opened."""
    gc = _client()
    created = gc.http_client.request("post", SHEETS_API, json={"properties": {"title": title}}).json()
    return gc.open_by_key(created["spreadsheetId"])


def sheet_url(sheet_id):
    return f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit"


def _worksheet(book, title):
    """The tab named `title`, or None."""
    for ws in book.worksheets():
        if ws.title == title:
            return ws
    return None


def _data_rows(values):
    """1-based row numbers below the header that hold anything."""
    return [n for n, row in enumerate(values[1:], 2) if any(str(c).strip() for c in row)]


def init_tab(book, title, headers):
    """(ok, message) for one tab."""
    ws = _worksheet(book, title)
    if ws is None:
        ws = book.add_worksheet(title=title, rows=1000, cols=len(headers) + 2)
        values, created = [], True
    else:
        values, created = ws.get_all_values(), False
        rows = _data_rows(values)
        if rows:
            return False, (f"{title!r}: NOT touched — {len(rows)} row(s) below the header "
                           f"(first at row {rows[0]}). sheet-init only lays out empty tabs; "
                           f"use a new Sheet, or clear the tab yourself if it holds nothing you need.")
    have = [h for h in (values[0] if values else []) if str(h).strip()]
    if have and all(h in have for h in headers):
        ws.freeze(rows=1)
        return True, f"{title!r}: already initialised ({len(have)} columns); header row frozen."
    ws.update(values=[headers], range_name="A1")
    if have:
        # A header row that was there but incomplete: clear any cells past the new one.
        extra = len(have) - len(headers)
        if extra > 0:
            ws.batch_clear([f"R1C{len(headers) + 1}:R1C{len(have)}"])
    try:
        ws.format("1:1", {"textFormat": {"bold": True}})
    except Exception as e:                             # noqa: BLE001 -- cosmetic
        print(f"[SheetInit] could not bold the header of {title!r}: {e}")
    ws.freeze(rows=1)
    what = "created with" if created else "header written:"
    return True, f"{title!r}: {what} {len(headers)} columns; header row frozen."


def main(argv=None, open_book=_open_book, create_book=_create_book, env_path=None):
    if argv:
        print("usage: python main.py sheet-init  (takes no options)")
        return 2
    import envfile
    kind = google_auth.path()
    sheet_id = os.environ.get("GOOGLE_SHEET_ID", "").strip()
    if kind is None:
        print(google_auth.MISSING)
        return 1
    created = False
    if kind == google_auth.SERVICE_ACCOUNT:
        missing = [n for n in ("GOOGLE_SERVICE_ACCOUNT_JSON", "GOOGLE_SHEET_ID") if not os.environ.get(n, "").strip()]
        if missing:
            for name in missing:
                print(f"{name} missing: {envfile.secret(name).where}.")
            print("Set it in .env (see .env.example) or your shell, then run again.")
            return 1
        try:
            info = json.loads(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"])
            email = info["client_email"]
        except (ValueError, KeyError, TypeError) as e:
            print(f"GOOGLE_SERVICE_ACCOUNT_JSON does not parse as a service account key ({type(e).__name__}): "
                  f"paste the whole downloaded .json file's contents, on one line, in single quotes.")
            return 1
        print(f"Acting as {email}")
        try:
            book = open_book(sheet_id)
        except Exception as e:                         # noqa: BLE001
            print(f"The Sheet would not open ({type(e).__name__}): check GOOGLE_SHEET_ID and share the Sheet "
                  f"with {email} as Editor.")
            return 1
    else:
        print("Acting as you (Google sign-in: this app can reach only the files it creates)")
        try:
            if sheet_id:
                book = open_book(sheet_id)
            else:
                book = create_book(SHEET_TITLE)
                created = True
        except google_auth.SignInExpired:
            print(google_auth.RELOGIN)
            return 1
        except Exception as e:                         # noqa: BLE001
            if created or not sheet_id:
                print(f"Could not create the Sheet ({type(e).__name__}: {e}).")
            else:
                print(f"The Sheet would not open ({type(e).__name__}): signed in, the agent can open only a "
                      f"Sheet sheet-init created. Check GOOGLE_SHEET_ID, or empty it and run sheet-init again "
                      f"to create one. To use a Sheet you already have, use a service account instead "
                      f"(.env.example).")
            return 1
        if created:
            envfile.set_value("GOOGLE_SHEET_ID", book.id, env_path or envfile.ENV_PATH)
            print(f"Created the Sheet {SHEET_TITLE!r} in your Google Drive: {sheet_url(book.id)}")
            print("Wrote GOOGLE_SHEET_ID to .env.")
    failed = 0
    for title, headers in TABS:
        ok, message = init_tab(book, title, headers)
        print(("  " if ok else "  REFUSED ") + message)
        failed += not ok
    others = [ws.title for ws in book.worksheets() if ws.title not in dict(TABS)]
    if others:
        print(f"Other tabs left as they are: {', '.join(map(repr, others))}.")
    if created:
        print("For the scheduled runs, put the Sheet's ID in your repository's GitHub secrets too:")
        print(f"    gh secret set GOOGLE_SHEET_ID --body {book.id}")
    print("SHEET-INIT " + ("done." if not failed else f"refused {failed} tab(s); nothing written to them."))
    return 1 if failed else 0
