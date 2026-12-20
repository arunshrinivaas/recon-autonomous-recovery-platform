"""Deterministic markdown & verified-incident chunking with metadata preservation."""

import hashlib
import json
import re
from dataclasses import dataclass

from backend.app.services.rag.pii_redactor import redact_pii

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")


@dataclass(frozen=True)
class ChunkPiece:
    chunk_index: int
    section_heading: str
    heading_path: str
    content: str
    content_hash: str


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _split_blocks_preserving_code(text: str) -> list[str]:
    """Split text into paragraphs while keeping fenced code blocks intact."""
    lines = text.splitlines()
    blocks: list[str] = []
    buf: list[str] = []
    in_code = False

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("```"):
            in_code = not in_code
            buf.append(line)
            continue
        if not in_code and stripped == "":
            if buf:
                blocks.append("\n".join(buf).strip())
                buf = []
        else:
            buf.append(line)

    if buf:
        blocks.append("\n".join(buf).strip())
    return [b for b in blocks if b]


def chunk_markdown(
    markdown_text: str,
    *,
    doc_title: str,
    max_chars: int = 1800,
    overlap_chars: int = 200,
) -> list[ChunkPiece]:
    """Split markdown deterministically along heading boundaries with code-block safety."""
    cleaned = redact_pii(markdown_text).strip()
    if not cleaned:
        return []

    sections: list[tuple[str, str, list[str]]] = []
    heading_stack: list[tuple[int, str]] = []
    current_heading = doc_title
    current_path = doc_title
    current_lines: list[str] = []
    in_code = False

    for line in cleaned.splitlines():
        if line.strip().startswith("```"):
            in_code = not in_code
            current_lines.append(line)
            continue

        match = None if in_code else _HEADING_RE.match(line)
        if match:
            if current_lines and any(l.strip() for l in current_lines):
                sections.append((current_heading, current_path, current_lines))
            level = len(match.group(1))
            title = match.group(2).strip()
            heading_stack = [(lvl, h) for lvl, h in heading_stack if lvl < level]
            heading_stack.append((level, title))
            current_heading = title
            current_path = " > ".join(h for _, h in heading_stack)
            current_lines = [line]
        else:
            current_lines.append(line)

    if current_lines and any(l.strip() for l in current_lines):
        sections.append((current_heading, current_path, current_lines))

    pieces: list[ChunkPiece] = []
    idx = 0
    for sec_heading, sec_path, sec_lines in sections:
        non_empty = [l for l in sec_lines if l.strip()]
        if len(non_empty) == 1 and _HEADING_RE.match(non_empty[0]):
            continue
        body = "\n".join(sec_lines).strip()
        if len(body) <= max_chars:
            pieces.append(
                ChunkPiece(
                    chunk_index=idx,
                    section_heading=sec_heading,
                    heading_path=sec_path,
                    content=body,
                    content_hash=sha256_text(body),
                )
            )
            idx += 1
            continue

        blocks = _split_blocks_preserving_code(body)
        current_buf = ""
        for blk in blocks:
            candidate = f"{current_buf}\n\n{blk}".strip() if current_buf else blk
            if len(candidate) <= max_chars or not current_buf:
                current_buf = candidate
            else:
                pieces.append(
                    ChunkPiece(
                        chunk_index=idx,
                        section_heading=sec_heading,
                        heading_path=sec_path,
                        content=current_buf,
                        content_hash=sha256_text(current_buf),
                    )
                )
                idx += 1
                tail = current_buf[-overlap_chars:].strip() if overlap_chars > 0 else ""
                current_buf = f"{tail}\n\n{blk}".strip() if tail else blk

        if current_buf:
            pieces.append(
                ChunkPiece(
                    chunk_index=idx,
                    section_heading=sec_heading,
                    heading_path=sec_path,
                    content=current_buf,
                    content_hash=sha256_text(current_buf),
                )
            )
            idx += 1

    return pieces


def build_verified_incident_summary(incident, recovery, txn) -> str:
    """Build a PII-redacted factual summary for a VERIFIED & RESOLVED historical incident."""
    rca_hypothesis = ""
    if incident.rca_json:
        try:
            rca_hypothesis = str(json.loads(incident.rca_json).get("primary_hypothesis") or "")
        except Exception:
            rca_hypothesis = ""

    parts = [
        f"Incident Type: {incident.incident_type} (Severity: {incident.severity})",
        f"Data Origin: {txn.data_origin} | Payment Method: {txn.payment_method} | Currency: {txn.currency}",
        f"Description: {incident.description}",
    ]
    if rca_hypothesis:
        parts.append(f"Verified Root Cause: {rca_hypothesis}")
    parts.extend(
        [
            f"Verified Recovery Operation: {recovery.operation_type} on {recovery.target}",
            f"Proposed Action: {recovery.proposed_action}",
            f"Execution Result: {recovery.execution_result or 'COMPLETED'}",
            f"Verification Status: {recovery.verification_status}",
            f"Resolved At: {incident.updated_at.isoformat() if incident.updated_at else ''}",
        ]
    )
    return redact_pii("\n".join(parts))
