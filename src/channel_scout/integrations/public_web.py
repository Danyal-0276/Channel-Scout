"""Read permitted creator contact pages with network and response boundaries."""

import http.client
import ipaddress
import socket
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from ..domain import URL, business_emails
from .http import ApiError


def public_contact_urls(description: str, hosts: set[str]) -> list[str]:
    result = []
    for address in URL.findall(description):
        url = address.rstrip(".,;)!>")
        try:
            target = urlsplit(url)
            if (
                target.scheme == "https"
                and target.hostname in hosts
                and not target.username
                and not target.password
                and target.port in (443, None)
                and not target.query
                and not target.fragment
                and url not in result
            ):
                result.append(url)
        except ValueError:
            continue
    return result[:2]


class PublicConnection(http.client.HTTPSConnection):
    def connect(self):
        addresses = socket.getaddrinfo(self.host, 443, type=socket.SOCK_STREAM)
        resolved = [ipaddress.ip_address(row[4][0]) for row in addresses]
        if not resolved or any(
            not address.is_global or address.is_multicast for address in resolved
        ):
            raise OSError("non-public destination")
        raw = socket.create_connection((str(resolved[0]), 443), self.timeout)
        try:
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except Exception:
            raw.close()
            raise


def read_contact_page(url):
    target = urlsplit(url)
    if (
        target.scheme != "https"
        or not target.hostname
        or target.username
        or target.password
        or target.port not in (443, None)
        or target.query
        or target.fragment
    ):
        raise ApiError("contact_site", "unsupported_url")
    connection = PublicConnection(target.hostname, timeout=5)
    try:
        connection.request(
            "GET", target.path or "/", headers={"User-Agent": "ChannelScout/0.1"}
        )
        response = connection.getresponse()
        if response.status != 200 or not response.getheader(
            "Content-Type", ""
        ).startswith("text/html"):
            raise ApiError("contact_site", "unavailable_page", response.status >= 500)
        page = response.read(250_001)
        if len(page) > 250_000:
            raise ApiError("contact_site", "page_too_large")
    except (OSError, http.client.HTTPException, ValueError):
        raise ApiError("contact_site", "unavailable_page", True) from None
    finally:
        connection.close()
    soup = BeautifulSoup(page, "html.parser")
    for element in soup(["script", "style", "noscript", "template"]):
        element.decompose()
    for element in soup.select('a[href^="mailto:"]'):
        element.append(" " + element["href"][7:].split("?", 1)[0])
    return business_emails(soup.get_text(" ", strip=True))
