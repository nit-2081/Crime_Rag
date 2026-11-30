"""Split Markdown documents into chunks, keeping source metadata."""

from __future__ import annotations

import re

_MAX_CHARS = 900
_OVERLAP_CHARS = 120
_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")


def _sections(text: str) -> list[tuple[str, str]]:
    """Split on Markdown headings; return ``[(heading_path, body)]``."""
    sections: list[tuple[str, str]] = []
    heading = ""
    buffer: list[str] = []

    def flush() -> None:
        body = "\n".join(buffer).strip()
        if body:
            sections.append((heading, body))

    for line in text.splitlines():
        match = _HEADING.match(line)
        if match:
            flush()
            buffer = []
            heading = match.group(2).strip()
        else:
            buffer.append(line)
    flush()
    return sections


def _split_body(body: str) -> list[str]:
    """Split long text on paragraph boundaries with a small overlap."""
    if len(body) <= _MAX_CHARS:
        return [body]

    chunks: list[str] = []
    current = ""
    for paragraph in re.split(r"\n\s*\n", body):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        if len(paragraph) > _MAX_CHARS:
            if current:
                chunks.append(current)
                current = ""
            for start in range(0, len(paragraph), _MAX_CHARS - _OVERLAP_CHARS):
                chunks.append(paragraph[start:start + _MAX_CHARS])
            continue
        if current and len(current) + len(paragraph) + 2 > _MAX_CHARS:
            chunks.append(current)
            current = current[-_OVERLAP_CHARS:] + "\n\n" + paragraph
        else:
            current = f"{current}\n\n{paragraph}" if current else paragraph
    if current.strip():
        chunks.append(current)
    return chunks


def split_documents(documents: list[dict[str, str]]) -> list[dict[str, str]]:
    """Return chunk dicts with ``source``, ``heading`` and ``text``."""
    chunks: list[dict[str, str]] = []
    for document in documents:
        for heading, body in _sections(document["text"]):
            for part in _split_body(body):
                chunks.append(
                    {
                        "source": document["source"],
                        "heading": heading,
                        "text": part.strip(),
                    }
                )
    return chunks
