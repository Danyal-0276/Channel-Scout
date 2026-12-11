"""Translate provider failures and centralize HTTP retries and quota reservation."""

import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from random import uniform

import httpx


class ApiError(Exception):
    def __init__(self, service: str, code: str, retryable=False, delay=0, status=0):
        self.service, self.code = service, code
        self.retryable, self.delay, self.status = retryable, delay, status
        super().__init__(f"{service}: {code}")


def parse_response(service: str, response: httpx.Response) -> dict:
    try:
        result = response.json()
    except ValueError:
        result = None
    status = response.status_code
    if 200 <= status < 300 and isinstance(result, dict):
        return result
    error = result.get("error", {}) if isinstance(result, dict) else {}
    reasons = error.get("errors", []) if isinstance(error, dict) else []
    reason = (
        reasons[0].get("reason") if reasons and isinstance(reasons[0], dict) else ""
    )
    retry_after = response.headers.get("Retry-After", "0")
    try:
        delay = max(0, int(retry_after))
    except ValueError:
        try:
            retry_date = parsedate_to_datetime(retry_after)
            delay = max(0, (retry_date - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            delay = 0
    if reason in {"quotaExceeded", "dailyLimitExceeded"}:
        raise ApiError(service, "daily_quota", delay=delay, status=status)
    if status == 429 or reason in {"rateLimitExceeded", "userRateLimitExceeded"}:
        raise ApiError(service, "rate_limited", True, delay, status)
    raise ApiError(service, f"http_{status}", status >= 500, delay, status)


def request(client, service, method, url, *, attempts=3, before=None, **kwargs) -> dict:
    for attempt in range(attempts):
        if before:
            before()
        try:
            try:
                response = client.request(method, url, **kwargs)
            except httpx.HTTPError:
                raise ApiError(service, "network_error", True) from None
            return parse_response(service, response)
        except ApiError as error:
            sheets_read_limit = (
                service == "sheets" and method == "GET" and error.code == "rate_limited"
            )
            max_wait = 90 if sheets_read_limit else 10
            if not error.retryable or attempt == attempts - 1 or error.delay > max_wait:
                raise
            delay = 61 if sheets_read_limit else 2**attempt
            time.sleep(max(error.delay, delay + uniform(0, 0.4)))
