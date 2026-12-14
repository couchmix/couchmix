"""Public write-only destinations. An unconfigured checkout never uploads."""
import re

CONSOLE_DSN = ""
WEB_DSN = ""
REPORT_URL = "https://couchmix.gg/report/"


def parse_dsn(value):
    """Only accept hosted Sentry projects, without a password, query or port."""
    match = re.fullmatch(
        r"https://([a-f0-9]{32})@(o[0-9]+\.ingest(?:\.[a-z]{2})?\.sentry\.io)/([0-9]+)", value)
    if not match:
        raise ValueError("Invalid public Sentry DSN")
    key, host, project = match.groups()
    return host, project, key
