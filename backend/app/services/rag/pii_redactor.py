"""PII minimization and redaction utilities applied before RAG chunking and embedding."""

import re

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_UPI_VPA_RE = re.compile(
    r"\b[a-zA-Z0-9._-]{2,}@(?:okicici|okhdfcbank|okaxis|oksbi|ybl|ibl|axl|paytm|upi|apl)\b",
    re.IGNORECASE,
)
_PHONE_RE = re.compile(r"(?<!\w)(?:\+91[\s-]?)?[6-9]\d{9}(?!\w)")
_PAN_RE = re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")
_TOKEN_RE = re.compile(
    r"(?:Bearer\s+|AIza|sk-|x-service-token[:=]\s*)[A-Za-z0-9_\-\.]{12,}",
    re.IGNORECASE,
)
_ADDRESS_KEY_RE = re.compile(
    r'("(?:line1|line2|street|address|recipient_name|postal_code)"\s*:\s*")[^"]*(")',
    re.IGNORECASE,
)


def redact_pii(text: str) -> str:
    """Scrub emails, UPI VPAs, Indian phone numbers, PANs, secrets, and address fields."""
    if not text:
        return ""
    scrubbed = _EMAIL_RE.sub("[REDACTED_EMAIL]", text)
    scrubbed = _UPI_VPA_RE.sub("[REDACTED_UPI_ID]", scrubbed)
    scrubbed = _PHONE_RE.sub("[REDACTED_PHONE]", scrubbed)
    scrubbed = _PAN_RE.sub("[REDACTED_PAN]", scrubbed)
    scrubbed = _TOKEN_RE.sub("[REDACTED_SECRET]", scrubbed)
    scrubbed = _ADDRESS_KEY_RE.sub(r"\1[REDACTED_ADDRESS]\2", scrubbed)
    return scrubbed
