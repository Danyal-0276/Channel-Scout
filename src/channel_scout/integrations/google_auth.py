"""Build separate Google credentials for spreadsheet access and Gmail sending."""

import json

from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request
from google.oauth2 import credentials, service_account

from ..config import ConfigError
from .http import ApiError


class GoogleToken:
    def __init__(self, credential):
        self.credential = credential

    def headers(self):
        if not self.credential.valid:
            try:
                self.credential.refresh(Request())
            except GoogleAuthError:
                raise ApiError("google_auth", "credential_refresh_failed") from None
        return {"Authorization": f"Bearer {self.credential.token}"}

    @classmethod
    def sheets(cls, settings):
        try:
            info = json.loads(settings.require("GOOGLE_SHEETS_SERVICE_ACCOUNT_JSON"))
            if (
                not isinstance(info, dict)
                or info.get("token_uri") != "https://oauth2.googleapis.com/token"
            ):
                raise ValueError(
                    "Unexpected service account credential type or token endpoint"
                )
            account = service_account.Credentials.from_service_account_info(
                info,
                scopes=["https://www.googleapis.com/auth/spreadsheets"],
            )
        except (ValueError, TypeError, KeyError, GoogleAuthError, AttributeError):
            raise ConfigError("Invalid GOOGLE_SHEETS_SERVICE_ACCOUNT_JSON") from None
        return cls(account)

    @classmethod
    def gmail(cls, settings):
        return cls(
            credentials.Credentials(
                token=None,
                refresh_token=settings.require("GMAIL_OAUTH_REFRESH_TOKEN"),
                client_id=settings.require("GMAIL_OAUTH_CLIENT_ID"),
                client_secret=settings.require("GMAIL_OAUTH_CLIENT_SECRET"),
                token_uri="https://oauth2.googleapis.com/token",
                scopes=["https://www.googleapis.com/auth/gmail.send"],
            )
        )
