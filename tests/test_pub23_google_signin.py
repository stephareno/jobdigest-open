"""PUB-23 Part A: Google sign-in as the default Google path.

Credential selection (four cases and the empty-value rule), the dead-token
message, google-login (no browser, no network: the flow is stubbed), .env
writes, sheet-init creating a Sheet with the Google calls mocked, doctor's
messages, the workflows, and the docs that make sign-in the default."""

import json
import os
import re
import stat
from pathlib import Path

import pytest

import doctor
import envfile
import google_auth
import sheet_init
import sheets
from tests.test_pub10_setup_plumbing import FakeBook, FakeWorksheet

ROOT = Path(__file__).resolve().parent.parent
REAL_GET_SPREADSHEET = sheets._get_spreadsheet       # before conftest's guard replaces it
REAL_RUN_FLOW = google_auth._run_flow                # likewise
SA = '{"client_email": "digest@proj.iam.gserviceaccount.com", "private_key": "x"}'
SA_SCOPES = ["https://www.googleapis.com/auth/spreadsheets", "https://www.googleapis.com/auth/drive"]


@pytest.fixture
def no_google(monkeypatch):
    for name in ("GOOGLE_OAUTH_REFRESH_TOKEN", "GOOGLE_SERVICE_ACCOUNT_JSON", "GOOGLE_SHEET_ID"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def captured_service_account(monkeypatch):
    calls = []
    from google.oauth2 import service_account

    def fake(info, scopes):
        calls.append((info, scopes))
        return "service-account-creds"
    monkeypatch.setattr(service_account.Credentials, "from_service_account_info", staticmethod(fake))
    return calls


# --- credential selection --------------------------------------------------------

def test_the_refresh_token_alone_gives_sign_in_credentials_with_drive_file_only(no_google, monkeypatch):
    monkeypatch.setenv("GOOGLE_OAUTH_REFRESH_TOKEN", "rt-1")
    creds = google_auth.credentials(SA_SCOPES)
    assert google_auth.path() == google_auth.SIGN_IN
    assert creds.refresh_token == "rt-1" and creds.client_id == google_auth.CLIENT_ID
    assert list(creds.scopes) == ["https://www.googleapis.com/auth/drive.file"]
    assert google_auth.SIGN_IN_SCOPES == ("https://www.googleapis.com/auth/drive.file",)


def test_the_service_account_alone_works_exactly_as_before(no_google, monkeypatch, captured_service_account):
    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_JSON", SA)
    assert google_auth.credentials(SA_SCOPES) == "service-account-creds"
    assert google_auth.path() == google_auth.SERVICE_ACCOUNT
    assert captured_service_account == [(json.loads(SA), SA_SCOPES)]


def test_both_set_uses_the_refresh_token(no_google, monkeypatch, captured_service_account):
    monkeypatch.setenv("GOOGLE_OAUTH_REFRESH_TOKEN", "rt-1")
    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_JSON", SA)
    assert google_auth.credentials(SA_SCOPES).refresh_token == "rt-1"
    assert captured_service_account == [] and google_auth.both_set()


def test_neither_set_names_both_options(no_google):
    with pytest.raises(google_auth.GoogleCredentialsMissing) as e:
        google_auth.credentials(SA_SCOPES)
    assert "GOOGLE_OAUTH_REFRESH_TOKEN" in str(e.value) and "GOOGLE_SERVICE_ACCOUNT_JSON" in str(e.value)
    assert "google-login" in str(e.value)


@pytest.mark.parametrize("empty", ["", "   "])
def test_an_empty_value_counts_as_unset(no_google, monkeypatch, captured_service_account, empty):
    """A workflow passes "" for a secret the repository does not have."""
    monkeypatch.setenv("GOOGLE_OAUTH_REFRESH_TOKEN", empty)
    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_JSON", SA)
    assert google_auth.path() == google_auth.SERVICE_ACCOUNT and not google_auth.both_set()
    assert google_auth.credentials(SA_SCOPES) == "service-account-creds"
    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_JSON", empty)
    assert google_auth.path() is None


# --- a revoked or expired token ---------------------------------------------------

def _refresh_raises(monkeypatch, message):
    from google.auth.exceptions import RefreshError
    from google.oauth2.credentials import Credentials

    def refuse(self, request):
        raise RefreshError(message)
    monkeypatch.setattr(Credentials, "refresh", refuse)


def test_a_dead_token_says_to_run_google_login_again(monkeypatch):
    _refresh_raises(monkeypatch, "invalid_grant: Token has been expired or revoked.")
    creds = google_auth.sign_in_credentials("rt-dead")
    with pytest.raises(google_auth.SignInExpired) as e:
        creds.refresh(None)
    assert str(e.value) == google_auth.RELOGIN and "google-login" in str(e.value)
    from google.auth.exceptions import RefreshError
    assert isinstance(e.value, RefreshError)


def test_other_refresh_errors_pass_through_unchanged(monkeypatch):
    from google.auth.exceptions import RefreshError
    _refresh_raises(monkeypatch, "temporarily_unavailable")
    with pytest.raises(RefreshError) as e:
        google_auth.sign_in_credentials("rt").refresh(None)
    assert not isinstance(e.value, google_auth.SignInExpired)


def test_a_scheduled_run_with_a_dead_token_fails_with_the_same_message(no_google, monkeypatch):
    """sheets._get_spreadsheet (every scheduled Sheet read and write) raises
    the RELOGIN text; the digest's error line carries str(e)."""
    import gspread
    monkeypatch.setenv("GOOGLE_OAUTH_REFRESH_TOKEN", "rt-dead")
    _refresh_raises(monkeypatch, "invalid_grant: Token has been expired or revoked.")

    class Client:
        def __init__(self, creds):
            self.creds = creds

        def open_by_key(self, key):
            self.creds.refresh(None)                 # what gspread's session does on its first call
    monkeypatch.setattr(gspread, "authorize", lambda creds: Client(creds))
    with pytest.raises(google_auth.SignInExpired, match="Run python main.py google-login again"):
        REAL_GET_SPREADSHEET()


# --- .env writes ------------------------------------------------------------------

def test_set_value_replaces_the_line_and_keeps_the_rest(tmp_path):
    env = tmp_path / ".env"
    env.write_text("# keys\nGMAIL_ADDRESS=a@b.c\nexport GOOGLE_SHEET_ID=old\nOTHER='x y'\n")
    assert envfile.set_value("GOOGLE_SHEET_ID", "new123", str(env)) == "updated"
    assert env.read_text() == "# keys\nGMAIL_ADDRESS=a@b.c\nGOOGLE_SHEET_ID=new123\nOTHER='x y'\n"
    assert envfile.set_value("GOOGLE_OAUTH_REFRESH_TOKEN", "1//abc", str(env)) == "added"
    assert env.read_text().endswith("OTHER='x y'\nGOOGLE_OAUTH_REFRESH_TOKEN=1//abc\n")
    assert dict(envfile.parse(env.read_text()))["GOOGLE_OAUTH_REFRESH_TOKEN"] == "1//abc"


def test_set_value_creates_a_private_file_and_refuses_a_newline(tmp_path):
    env = tmp_path / ".env"
    envfile.set_value("GOOGLE_SHEET_ID", "abc", str(env))
    assert stat.S_IMODE(os.stat(env).st_mode) == 0o600
    with pytest.raises(ValueError):
        envfile.set_value("GOOGLE_SHEET_ID", "a\nEVIL=1", str(env))


# --- google-login -------------------------------------------------------------------

class _Creds:
    def __init__(self, refresh_token):
        self.refresh_token = refresh_token


def test_google_login_writes_the_token_and_prints_no_value(no_google, tmp_path, capsys):
    env = tmp_path / ".env"
    seen = []

    def flow(open_browser):
        seen.append((open_browser, capsys.readouterr().out))   # what was said before the browser opened
        return _Creds("1//secret-refresh-token")
    assert google_auth.login([], run_flow=flow, env_path=str(env)) == 0
    out = capsys.readouterr().out
    assert seen[0][0] is True
    said_first = seen[0][1]
    assert "one permission" in said_first and "only the specific Google Drive files" in said_first
    assert "Job Digest Agent" in said_first
    assert "GOOGLE_OAUTH_REFRESH_TOKEN=1//secret-refresh-token" in env.read_text()
    assert "1//secret-refresh-token" not in out + said_first
    assert google_auth.CLIENT_SECRET not in out + said_first
    assert "gh secret set GOOGLE_OAUTH_REFRESH_TOKEN" in out
    assert "python main.py sheet-init" in out


def test_google_login_no_browser_prints_the_address_instead(no_google, tmp_path):
    seen = []
    google_auth.login(["--no-browser"], run_flow=lambda ob: seen.append(ob) or _Creds("t"),
                      env_path=str(tmp_path / ".env"))
    assert seen == [False]


def test_google_login_without_a_refresh_token_writes_nothing(no_google, tmp_path, capsys):
    env = tmp_path / ".env"
    assert google_auth.login([], run_flow=lambda ob: _Creds(None), env_path=str(env)) == 1
    assert not env.exists()
    assert google_auth.login(["--bogus"], run_flow=lambda ob: pytest.fail("no flow"), env_path=str(env)) == 2


def test_the_flow_asks_offline_with_consent_and_drive_file_only(monkeypatch):
    from google_auth_oauthlib import flow as oauth_flow
    seen = {}

    class Flow:
        def run_local_server(self, **kw):
            seen.update(kw)
            return _Creds("t")

    def from_client_config(config, scopes):
        seen["config"], seen["scopes"] = config, scopes
        return Flow()
    monkeypatch.setattr(oauth_flow.InstalledAppFlow, "from_client_config", staticmethod(from_client_config))
    REAL_RUN_FLOW(False)                                # conftest's guard refuses google_auth._run_flow itself
    assert seen["scopes"] == ["https://www.googleapis.com/auth/drive.file"]
    assert seen["access_type"] == "offline" and seen["prompt"] == "consent"
    assert seen["port"] == 0 and seen["open_browser"] is False and seen["host"] == "localhost"
    assert seen["config"]["installed"]["client_id"] == google_auth.CLIENT_ID


def test_google_login_is_a_command():
    import cli
    assert "google-login" in cli.HELP and "--no-browser" in cli.HELP


def test_the_client_secret_line_is_allowed_for_gitleaks_only_by_its_own_line():
    lines = (ROOT / "google_auth.py").read_text().splitlines()
    allowed = [l for l in lines if "gitleaks:allow" in l]
    assert len(allowed) == 1 and allowed[0].startswith("CLIENT_SECRET = ")
    assert "Google does" in (ROOT / "google_auth.py").read_text() and "not treat a Desktop app" in \
        (ROOT / "google_auth.py").read_text()
    assert not list(ROOT.glob("client_secret*.json")) and not (ROOT / ".gitleaks.toml").exists()


# --- sheet-init on the sign-in path ------------------------------------------------------

class CreatedBook(FakeBook):
    id = "newSheet123"


def test_sheet_init_signed_in_creates_the_sheet_and_writes_its_id(no_google, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("GOOGLE_OAUTH_REFRESH_TOKEN", "rt")
    env = tmp_path / ".env"
    titles = []
    book = CreatedBook([FakeWorksheet("Sheet1")])
    code = sheet_init.main([], open_book=lambda sid: pytest.fail("nothing to open"),
                           create_book=lambda title: titles.append(title) or book, env_path=str(env))
    out = capsys.readouterr().out
    assert code == 0 and titles == ["Job Digest Master Sheet"]
    assert {ws.title for ws in book.tabs} >= {sheet_init.TABS[0][0], sheet_init.TABS[1][0]}
    assert "GOOGLE_SHEET_ID=newSheet123" in env.read_text()
    assert "https://docs.google.com/spreadsheets/d/newSheet123/edit" in out
    assert "gh secret set GOOGLE_SHEET_ID --body newSheet123" in out
    assert "Acting as you (Google sign-in" in out


def test_sheet_init_signed_in_with_a_sheet_id_lays_it_out_as_before(no_google, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("GOOGLE_OAUTH_REFRESH_TOKEN", "rt")
    monkeypatch.setenv("GOOGLE_SHEET_ID", "existing")
    opened = []
    book = FakeBook([])
    code = sheet_init.main([], open_book=lambda sid: opened.append(sid) or book,
                           create_book=lambda t: pytest.fail("must not create"), env_path=str(tmp_path / ".env"))
    assert code == 0 and opened == ["existing"] and not (tmp_path / ".env").exists()
    assert "gh secret set" not in capsys.readouterr().out


def test_sheet_init_with_a_dead_token_says_to_sign_in_again(no_google, monkeypatch, capsys):
    monkeypatch.setenv("GOOGLE_OAUTH_REFRESH_TOKEN", "rt")

    def dead(title):
        raise google_auth.SignInExpired(google_auth.RELOGIN)
    assert sheet_init.main([], create_book=dead) == 1
    assert google_auth.RELOGIN in capsys.readouterr().out


def test_create_book_uses_the_sheets_api(monkeypatch, no_google):
    monkeypatch.setenv("GOOGLE_OAUTH_REFRESH_TOKEN", "rt")
    calls = []

    class Response:
        def json(self):
            return {"spreadsheetId": "made1"}

    class Http:
        def request(self, method, url, json=None):
            calls.append((method, url, json))
            return Response()

    class Client:
        http_client = Http()

        def open_by_key(self, key):
            calls.append(("open", key))
            return "book"
    import gspread
    monkeypatch.setattr(gspread, "authorize", lambda creds: Client())
    assert sheet_init._create_book("Job Digest Master Sheet") == "book"
    assert calls == [("post", "https://sheets.googleapis.com/v4/spreadsheets",
                      {"properties": {"title": "Job Digest Master Sheet"}}), ("open", "made1")]


# --- doctor -------------------------------------------------------------------------

class DoctorBook:
    def __init__(self):
        import sheet_layout
        self.tabs = {sheet_layout.SHEET_NAME: list(sheet_layout.SHEET_COLUMNS),
                     sheet_layout.DISQUALIFIED_SHEET_NAME: list(sheet_layout.DISQUALIFIED_COLUMNS)}

    def worksheets(self):
        return [type("WS", (), {"title": t})() for t in self.tabs]

    def worksheet(self, title):
        row = self.tabs[title]
        return type("WS", (), {"row_values": lambda self, n: row})()


def _gspread_opens(monkeypatch, book=None, error=None):
    import gspread

    class Client:
        def open_by_key(self, key):
            if error:
                raise error
            return book or DoctorBook()
    monkeypatch.setattr(gspread, "authorize", lambda creds: Client())


def test_doctor_names_the_sign_in_path_and_skips_the_sharing_check(no_google, monkeypatch):
    monkeypatch.setenv("GOOGLE_OAUTH_REFRESH_TOKEN", "rt")
    monkeypatch.setenv("GOOGLE_SHEET_ID", "s1")
    _gspread_opens(monkeypatch)
    monkeypatch.setattr(doctor, "_drive_role", lambda *a: pytest.fail("no sharing check on sign-in"))
    out = doctor.check_google(None)
    assert out[0]["status"] == doctor.PASS and out[0]["reason"].startswith("Google sign-in:")
    assert "sharing check skipped" in out[0]["reason"]
    assert not any(r["check"] == "GOOGLE credentials" for r in out)


def test_doctor_on_a_dead_token_says_run_google_login_again(no_google, monkeypatch):
    monkeypatch.setenv("GOOGLE_OAUTH_REFRESH_TOKEN", "rt")
    monkeypatch.setenv("GOOGLE_SHEET_ID", "s1")
    _gspread_opens(monkeypatch, error=google_auth.SignInExpired(google_auth.RELOGIN))
    r = doctor.check_google(None)
    assert r["status"] == doctor.FAIL and r["reason"] == google_auth.RELOGIN


def test_doctor_signed_in_without_a_sheet_points_at_sheet_init(no_google, monkeypatch):
    monkeypatch.setenv("GOOGLE_OAUTH_REFRESH_TOKEN", "rt")
    r = doctor.check_google(None)
    assert r["status"] == doctor.FAIL and "sheet-init" in r["reason"]


def test_doctor_names_the_service_account_path(no_google, monkeypatch):
    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_JSON", SA)
    monkeypatch.setenv("GOOGLE_SHEET_ID", "s1")
    _gspread_opens(monkeypatch)
    monkeypatch.setattr(doctor, "_drive_role", lambda *a: "writer")
    import google.oauth2.service_account as sa
    monkeypatch.setattr(sa.Credentials, "from_service_account_info", staticmethod(lambda info, scopes: "c"))
    out = doctor.check_google(None)
    assert out[0]["status"] == doctor.PASS and out[0]["reason"].startswith("Service account:")
    assert "the service account is writer" in out[0]["reason"]


def test_doctor_warns_when_both_are_set(no_google, monkeypatch):
    monkeypatch.setenv("GOOGLE_OAUTH_REFRESH_TOKEN", "rt")
    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_JSON", SA)
    monkeypatch.setenv("GOOGLE_SHEET_ID", "s1")
    _gspread_opens(monkeypatch)
    out = doctor.check_google(None)
    assert out[0]["reason"].startswith("Google sign-in:")
    warn = [r for r in out if r["check"] == "GOOGLE credentials"]
    assert len(warn) == 1 and warn[0]["status"] == doctor.WARN and "sign-in token is used" in warn[0]["reason"]


def test_doctor_with_neither_names_both(no_google):
    r = doctor.check_google(None)
    assert r["status"] == doctor.FAIL
    assert "GOOGLE_OAUTH_REFRESH_TOKEN" in r["reason"] and "GOOGLE_SERVICE_ACCOUNT_JSON" in r["reason"]


def test_the_token_is_a_secret_doctor_scrubs():
    assert "GOOGLE_OAUTH_REFRESH_TOKEN" in doctor.SECRET_VARS


# --- workflows ------------------------------------------------------------------------

def test_every_workflow_that_passes_the_service_account_passes_the_token():
    for wf in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
        lines = wf.read_text().splitlines()
        for i, line in enumerate(lines):
            if "GOOGLE_SERVICE_ACCOUNT_JSON: ${{ secrets.GOOGLE_SERVICE_ACCOUNT_JSON }}" in line:
                indent = line[:len(line) - len(line.lstrip())]
                assert lines[i + 1] == f"{indent}GOOGLE_OAUTH_REFRESH_TOKEN: ${{{{ secrets.GOOGLE_OAUTH_REFRESH_TOKEN }}}}", wf.name


# --- docs -----------------------------------------------------------------------------

def test_env_example_lists_sign_in_first_and_the_service_account_as_the_alternative():
    text = (ROOT / ".env.example").read_text()
    assert text == envfile.example_text()
    group = text.split("# --- Google access")[1].split("# ---")[0]
    assert group.index("GOOGLE_OAUTH_REFRESH_TOKEN=") < group.index("GOOGLE_SERVICE_ACCOUNT_JSON=")
    assert "the alternative to signing in" in group.lower() and "google-login" in group


def test_the_privacy_page_exists_is_allowlisted_and_linked():
    page = (ROOT / "docs" / "privacy.html").read_text()
    for phrase in ("only the Sheet it creates", ".env", "GitHub secret", "runs no server",
                   "myaccount.google.com/permissions", "Google API Services User Data Policy",
                   "Limited Use", "support email"):
        assert phrase in page, phrase
    assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", page)          # no email address on the page
    assert "docs/privacy.html" in (ROOT / "tools" / "export" / "allowlist.txt").read_text().splitlines()
    index = (ROOT / "docs" / "index.html").read_text()
    assert 'href="privacy.html"' in index          # relative: Pages serves it at /<repo>/privacy.html


def test_the_guide_makes_sign_in_the_default():
    guide = (ROOT / "docs" / "SETUP_GUIDE.md").read_text()
    phase2 = guide.split("## Phase 2:")[1].split("## Phase 3:")[0]
    assert "python main.py google-login" in phase2 and "python main.py sheet-init" in phase2
    assert "Job Digest Agent" in phase2
    assert "only the specific Google Drive files you use with this app" in phase2
    assert "if you would rather not sign in to an app, or you want the agent to use a Sheet you already have" in phase2
    assert phase2.index("google-login") < phase2.index("service account")


def test_the_public_readme_prd_and_page_make_sign_in_the_default():
    readme_path = ROOT / "docs" / "public" / "README.md"
    readme = (readme_path if readme_path.exists() else ROOT / "README.md").read_text()   # the export writes it at the root
    assert "google-login" in readme or "sign in to Google" in readme
    prd = (ROOT / "docs" / "PRD.md").read_text()
    assert "By default the user signs in to Google once with `python main.py google-login`." in prd
    assert ("`GOOGLE_OAUTH_REFRESH_TOKEN` (default, written by google-login) or "
            "`GOOGLE_SERVICE_ACCOUNT_JSON` (alternative). If both are set, the refresh token is used.") in prd
    page = (ROOT / "docs" / "index.html").read_text()
    assert "Google sign-in" in page and "Google service account" not in page


# PUB-23 follow-up: Google Search Console verifies the project page with this tag,
# and Google requires that before it verifies the sign-in app's branding. It must
# stay on the page permanently.
SITE_VERIFICATION = '<meta name="google-site-verification" content="_XfVp5XWqDixMzovMrFGp4XXHMhXbRyLhcUa1GbbXg4" />'


def test_the_page_keeps_the_google_site_verification_tag():
    page = (ROOT / "docs" / "index.html").read_text()
    head = page[:page.index("</head>")]
    title = head.index("</title>")
    assert head.count(SITE_VERIFICATION) == 1
    lines = head[title:].splitlines()
    assert lines[1] == ("<!-- Google site verification for the original project page. If this is your own copy, "
                        "you can delete this line and the next. -->")
    assert lines[2] == SITE_VERIFICATION
