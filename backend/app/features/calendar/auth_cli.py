"""One-off Google consent flow. Requests only the read-only scope; writes nothing to disk."""

from google_auth_oauthlib.flow import InstalledAppFlow  # type: ignore[import-untyped]

from backend.app.features.calendar.google import READONLY_SCOPE


def run_google_auth(client_id: str, client_secret: str) -> None:
    config = {
        "installed": {
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": ["http://localhost"],
        }
    }
    flow = InstalledAppFlow.from_client_config(config, scopes=[READONLY_SCOPE])
    creds = flow.run_local_server(port=0, open_browser=True)
    print("Refresh token (shown once):")
    print(creds.refresh_token)
    print("Store it with:")
    print('security add-generic-password -s daily-briefing-google-refresh-token -a "$USER" -w')
