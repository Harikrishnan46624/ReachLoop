"""Split sections into chunks of about 400 tokens, on paragraph and then sentence boundaries."""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from reachloop.knowledge.parsing import Section
from reachloop.llm.gateway import estimate_tokens

TARGET_TOKENS = 400
MAX_TOKENS = 600  # a single sentence longer than this is cut at word boundaries

_SENTENCE = re.compile(r"(?<=[.!?।])\s+")


@dataclass(frozen=True)
class Chunk:
    ordinal: int
    section: str
    content: str
    token_count: int

    def embedding_text(self) -> str:
        """What is embedded: the section title gives a short passage its topic."""
        return f"{self.section}\n{self.content}"


def _pieces(text: str) -> Iterator[str]:
    """Paragraphs, then sentences, then word runs, each under MAX_TOKENS."""
    for paragraph in re.split(r"\n\s*\n|\n", text):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        if estimate_tokens(paragraph) <= TARGET_TOKENS:
            yield paragraph
            continue
        for sentence in _SENTENCE.split(paragraph):
            if estimate_tokens(sentence) <= MAX_TOKENS:
                yield sentence
                continue
            words, run = sentence.split(), []
            for word in words:
                if run and estimate_tokens(" ".join([*run, word])) > MAX_TOKENS:
                    yield " ".join(run)
                    run = []
                run.append(word)
            if run:
                yield " ".join(run)


def chunk_sections(sections: Sequence[Section], *, target_tokens: int = TARGET_TOKENS) -> list[Chunk]:
    chunks: list[Chunk] = []
    for section in sections:
        buffer: list[str] = []
        for piece in _pieces(section.text):
            if buffer and estimate_tokens("\n".join([*buffer, piece])) > target_tokens:
                chunks.append(_make(len(chunks), section.title, buffer))
                buffer = []
            buffer.append(piece)
        if buffer:
            chunks.append(_make(len(chunks), section.title, buffer))
    return chunks


def _make(ordinal: int, section: str, pieces: list[str]) -> Chunk:
    content = "\n".join(pieces)
    return Chunk(ordinal, section, content, estimate_tokens(content))
