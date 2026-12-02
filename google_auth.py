# google_auth.py — the Google credentials every caller uses (PUB-23)
#
#   python main.py google-login                # sign in once; writes the token to .env
#   python main.py google-login --no-browser   # print the sign-in address instead of opening it
#
# Two paths, chosen by what is set. An empty value counts as unset (a workflow
# passes an empty string for a secret the repository does not have).
#
#   1. GOOGLE_OAUTH_REFRESH_TOKEN, the default, written by google-login. The
#      user signs in once to this project's Google app, which asks for one
#      permission: drive.file, access to the files this app creates and nothing
#      else in their Drive. sheet-init then creates the Sheet itself.
#   2. GOOGLE_SERVICE_ACCOUNT_JSON, the alternative: a service account the user
#      creates and shares a Sheet with. Unchanged from before PUB-23.
#
# If both are set, the refresh token is used and doctor warns.

import json
import os
import sys

from google.auth.exceptions import RefreshError

TOKEN_VAR = "GOOGLE_OAUTH_REFRESH_TOKEN"
SERVICE_ACCOUNT_VAR = "GOOGLE_SERVICE_ACCOUNT_JSON"
SIGN_IN = "Google sign-in"
SERVICE_ACCOUNT = "service account"

DRIVE_FILE = "https://www.googleapis.com/auth/drive.file"
SIGN_IN_SCOPES = (DRIVE_FILE,)      # the sign-in path asks for this and nothing else

# The project's Google app: an OAuth client of type "Desktop app". Google does
# not treat a Desktop app's client secret as confidential: it ships inside every
# copy of an installed app, and what protects the sign-in is the user's own
# consent on Google's screen and the redirect to their own computer
# (developers.google.com/identity/protocols/oauth2/native-app).
CLIENT_ID = "206167067570-es3oqcedetrmb5h68pad3d52dm9dprnk.apps.googleusercontent.com"
CLIENT_SECRET = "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"  # gitleaks:allow -- a Desktop app client secret is not confidential (above)
AUTH_URI = "https://accounts.google.com/o/oauth2/auth"
TOKEN_URI = "https://oauth2.googleapis.com/token"

MISSING = (f"No Google credentials: set {TOKEN_VAR} (run python main.py google-login; the default) "
           f"or {SERVICE_ACCOUNT_VAR} (the service-account alternative). See .env.example.")
RELOGIN = (f"Google sign-in no longer works: the token in {TOKEN_VAR} was revoked or has expired. "
           f"Run python main.py google-login again, then update the {TOKEN_VAR} GitHub secret "
           f"with the command it prints.")


class GoogleCredentialsMissing(RuntimeError):
    """Neither credential is set."""


class SignInExpired(RefreshError):
    """The refresh token was revoked or has expired. A RefreshError, so code
    that already handles one still does; its text is RELOGIN."""


def _value(name, environ=None):
    environ = os.environ if environ is None else environ
    return (environ.get(name) or "").strip()


def path(environ=None):
    """SIGN_IN, SERVICE_ACCOUNT, or None when neither is set."""
    if _value(TOKEN_VAR, environ):
        return SIGN_IN
    if _value(SERVICE_ACCOUNT_VAR, environ):
        return SERVICE_ACCOUNT
    return None


def both_set(environ=None):
    return bool(_value(TOKEN_VAR, environ) and _value(SERVICE_ACCOUNT_VAR, environ))


def _dead_token(error):
    """True for Google's answer to a revoked or expired refresh token."""
    return "invalid_grant" in str(error)


def sign_in_credentials(refresh_token):
    """Credentials from a refresh token, scope drive.file only. A dead token
    raises SignInExpired the first time a call needs a fresh access token."""
    from google.oauth2.credentials import Credentials

    class _SignInCredentials(Credentials):
        def refresh(self, request):
            try:
                super().refresh(request)
            except SignInExpired:
                raise
            except RefreshError as e:
                if _dead_token(e):
                    raise SignInExpired(RELOGIN) from e
                raise

    return _SignInCredentials(token=None, refresh_token=refresh_token, client_id=CLIENT_ID,
                              client_secret=CLIENT_SECRET, token_uri=TOKEN_URI,
                              scopes=list(SIGN_IN_SCOPES))


def credentials(scopes, environ=None):
    """The Google credentials for every caller. The refresh token if set
    (scopes are ignored: the sign-in path asks for drive.file only), else the
    service account with `scopes`, exactly as before PUB-23, else
    GoogleCredentialsMissing naming both."""
    token = _value(TOKEN_VAR, environ)
    if token:
        return sign_in_credentials(token)
    raw = _value(SERVICE_ACCOUNT_VAR, environ)
    if raw:
        from google.oauth2.service_account import Credentials
        return Credentials.from_service_account_info(json.loads(raw), scopes=scopes)
    raise GoogleCredentialsMissing(MISSING)


# --- python main.py google-login ---------------------------------------------------

INTRO = """\
Google sign-in for the Job Digest Agent.

Your browser opens Google's sign-in page. Choose the Google account that should
own your Sheet. Google then shows the app's name (Job Digest Agent, or the
address of its website) and asks for one permission: to see, edit, create and
delete only the specific Google Drive files you use with this app. That is the
Sheet the agent creates with python main.py sheet-init. It cannot see any other
file in your Drive. Click Continue.
"""
PROMPT_OPEN = "If the browser did not open, copy this address into a browser on this computer:\n\n    {url}\n"
PROMPT_PRINT = "Open this address in a browser on this computer:\n\n    {url}\n"
SUCCESS_PAGE = "Signed in. You can close this tab and go back to the terminal."
GH_TOKEN_COMMAND = (f"grep '^{TOKEN_VAR}=' .env | cut -d= -f2- | gh secret set {TOKEN_VAR}")


def _client_config():
    return {"installed": {"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
                          "auth_uri": AUTH_URI, "token_uri": TOKEN_URI,
                          "redirect_uris": ["http://localhost"]}}


def _run_flow(open_browser):
    """The installed-app loopback flow: a one-shot server on this computer
    receives Google's answer. Offline access and a forced consent screen, so
    Google always returns a refresh token."""
    from google_auth_oauthlib.flow import InstalledAppFlow
    flow = InstalledAppFlow.from_client_config(_client_config(), scopes=list(SIGN_IN_SCOPES))
    return flow.run_local_server(host="localhost", port=0, open_browser=open_browser,
                                 authorization_prompt_message=PROMPT_OPEN if open_browser else PROMPT_PRINT,
                                 success_message=SUCCESS_PAGE, access_type="offline", prompt="consent")


def login(argv=None, run_flow=None, env_path=None):
    import envfile
    run_flow = run_flow or _run_flow     # looked up at call time, so tests can refuse it
    argv = list(argv or [])
    if argv not in ([], ["--no-browser"]):
        print("usage: python main.py google-login [--no-browser]")
        return 2
    open_browser = argv != ["--no-browser"]
    print(INTRO)
    try:
        creds = run_flow(open_browser)
    except Exception as e:                             # noqa: BLE001 -- say what failed, then stop
        print(f"Sign-in did not finish ({type(e).__name__}: {e}). Nothing was written. Run it again.")
        return 1
    token = getattr(creds, "refresh_token", None)
    if not token:
        print("Google returned no refresh token, so nothing was written. Run python main.py google-login again.")
        return 1
    target = env_path or envfile.ENV_PATH
    envfile.set_value(TOKEN_VAR, token, target)
    print(f"Signed in. Wrote {TOKEN_VAR} to {os.path.basename(target)} (the value is not shown).")
    print("For the scheduled runs, put it in your repository's GitHub secrets too. This reads it from .env "
          "and prints nothing:")
    print(f"    {GH_TOKEN_COMMAND}")
    if _value(SERVICE_ACCOUNT_VAR):
        print(f"{SERVICE_ACCOUNT_VAR} is also set: the sign-in token is used from now on. Remove the "
              f"service account if you no longer need it.")
    if not _value("GOOGLE_SHEET_ID"):
        print("Next: python main.py sheet-init creates your Sheet.")
    return 0


if __name__ == "__main__":
    sys.exit(login(sys.argv[1:]))
