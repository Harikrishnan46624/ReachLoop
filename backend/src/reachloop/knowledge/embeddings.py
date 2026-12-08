"""Text embeddings for knowledge chunks and in-call queries.

The design stores 1024-wide vectors, which fits multilingual models such as BGE-M3 served
behind an OpenAI-compatible /embeddings endpoint (Text Embeddings Inference, vLLM and most
hosted providers offer one). HashingEmbedder is a deterministic stand-in for development and
tests: it captures shared words, not meaning, and the app refuses it in production.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import random
import re
import time
from collections import Counter
from collections.abc import Sequence
from typing import Protocol

import httpx

from reachloop.db.models import EMBEDDING_DIMENSIONS

logger = logging.getLogger("reachloop.knowledge")

_WORD = re.compile(r"\w+", re.UNICODE)


class EmbeddingError(RuntimeError):
    pass


class Embedder(Protocol):
    model: str
    dimensions: int

    async def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


def _normalise(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vector))
    return [v / norm for v in vector] if norm else vector


class HashingEmbedder:
    """Feature hashing of words and word pairs. Development and tests only."""

    model = "hashing-v1"

    def __init__(self, dimensions: int = EMBEDDING_DIMENSIONS) -> None:
        self.dimensions = dimensions

    def _vector(self, text: str) -> list[float]:
        words = [w.lower() for w in _WORD.findall(text)]
        features = Counter(words + [f"{a} {b}" for a, b in zip(words, words[1:], strict=False)])
        vector = [0.0] * self.dimensions
        for feature, count in features.items():
            digest = hashlib.blake2b(feature.encode(), digest_size=8).digest()
            index = int.from_bytes(digest[:4], "big") % self.dimensions
            sign = 1.0 if digest[4] & 1 else -1.0
            vector[index] += sign * (1.0 + math.log(count))
        return _normalise(vector)

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._vector(text) for text in texts]


class OpenAICompatibleEmbedder:
    """POST {base_url}/embeddings with batching, a timeout and retries with jittered backoff."""

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str | None = None,
        dimensions: int = EMBEDDING_DIMENSIONS,
        batch_size: int = 32,
        timeout: float = 30.0,
        retries: int = 2,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.model = model
        self.dimensions = dimensions
        self._url = base_url.rstrip("/") + "/embeddings"
        self._headers = {"authorization": f"Bearer {api_key}"} if api_key else {}
        self._batch_size = batch_size
        self._timeout = timeout
        self._retries = retries
        self._client = client or httpx.AsyncClient(timeout=timeout)

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self._batch_size):
            vectors.extend(await self._batch(list(texts[start : start + self._batch_size])))
        return vectors

    async def _batch(self, texts: list[str]) -> list[list[float]]:
        for attempt in range(self._retries + 1):
            started = time.perf_counter()
            try:
                async with asyncio.timeout(self._timeout):
                    response = await self._client.post(
                        self._url, json={"model": self.model, "input": texts}, headers=self._headers
                    )
                if response.status_code in (408, 429) or response.status_code >= 500:
                    raise EmbeddingError(f"HTTP {response.status_code}")
                if response.status_code >= 400:
                    raise EmbeddingError(f"HTTP {response.status_code}: not retried")
                data = sorted(response.json()["data"], key=lambda item: item["index"])
                vectors = [item["embedding"] for item in data]
                if len(vectors) != len(texts) or any(len(v) != self.dimensions for v in vectors):
                    raise EmbeddingError(f"expected {len(texts)} vectors of width {self.dimensions}")
                logger.info(
                    "embedded %d texts with %s in %d ms",
                    len(texts),
                    self.model,
                    (time.perf_counter() - started) * 1000,
                )
                return [_normalise([float(x) for x in v]) for v in vectors]
            except (TimeoutError, httpx.TransportError, EmbeddingError, KeyError, ValueError) as exc:
                retryable = not (isinstance(exc, EmbeddingError) and "not retried" in str(exc))
                if not retryable or attempt == self._retries:
                    raise EmbeddingError(f"embedding failed: {exc}") from exc
                await asyncio.sleep(random.uniform(0, min(8.0, 0.5 * 2**attempt)))
        raise AssertionError("unreachable")
