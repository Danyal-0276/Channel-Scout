"""Build and submit a single approved MIME message through the Gmail API."""

import base64
from email.message import EmailMessage
from email.utils import formatdate
from urllib.parse import quote

from .http import request


class Gmail:
    def __init__(self, client, token, sender):
        self.client, self.token, self.sender = client, token, sender

    def submit(self, draft, message_id, headers):
        message = EmailMessage()
        message["From"], message["To"] = self.sender, draft["recipient"]
        message["Subject"], message["Message-ID"] = draft["subject"], message_id
        message["Date"] = formatdate(usegmt=True)
        message.set_content(draft["body"])
        raw = base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")
        sender_id = quote(self.sender, safe="")
        response = request(
            self.client,
            "gmail",
            "POST",
            f"https://gmail.googleapis.com/gmail/v1/users/{sender_id}/messages/send",
            attempts=1,
            headers=headers,
            json={"raw": raw},
        )
        return response.get("id")
