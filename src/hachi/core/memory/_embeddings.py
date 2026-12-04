"""The local embedding model for semantic memory (ADR-0009).

:class:`MiniLMEmbedder` implements the :class:`~hachi.core.providers.Embedder`
protocol with ``all-MiniLM-L6-v2`` on ONNX Runtime. It is the model ChromaDB uses by
default and gives the same vectors, so facts stored by the ``chroma`` backend compare
directly with the ``sqlite`` backend's. A provider's embedding API can implement the
same protocol instead.

The model files come from Hugging Face at a pinned revision, are checked against
their SHA-256 hashes, and are kept in Hachi's cache folder. They are downloaded the
first time text is embedded.
"""

from __future__ import annotations

import hashlib
import logging
import threading
from typing import TYPE_CHECKING, Any

import httpx

from hachi.core.atomic_io import ChecksumError, atomic_write_chunks
from hachi.core.errors import HachiError
from hachi.core.routing.capability import Capability

if TYPE_CHECKING:
    from pathlib import Path

    import numpy as np
    import numpy.typing as npt

logger = logging.getLogger(__name__)

MINILM_NAME = "all-MiniLM-L6-v2"
_MINILM_DIMENSIONS = 384
_MINILM_MAX_TOKENS = 256
_BATCH_SIZE = 32
_MINILM_REVISION = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
_MINILM_URL = (
    "https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/{revision}/{path}"
)
_MINILM_FILES = {
    "onnx/model.onnx": "6fd5d72fe4589f189f8ebc006442dbb529bb7ce38f8082112682524616046452",
    "tokenizer.json": "be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037",
}
# A slow mirror may take a while to send 90 MB, but a server that doesn't answer fails fast.
_DOWNLOAD_TIMEOUT = httpx.Timeout(60.0, connect=10.0)


class EmbeddingError(HachiError):
    """The embedding model couldn't be downloaded, verified, or run."""

    def __init__(self, detail: str) -> None:
        """Create the error.

        Args:
            detail: What went wrong.
        """
        super().__init__(detail, code="memory.embedding_error")


def _file_matches(path: Path, sha256: str) -> bool:
    if not path.exists():
        return False
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest() == sha256


def download_minilm(model_dir: Path) -> None:
    """Download the MiniLM model files into ``model_dir`` unless they are already there.

    Each file replaces its target only after its SHA-256 hash matches the pinned one.

    Args:
        model_dir: The folder that holds the model files.

    Raises:
        EmbeddingError: When a download or write fails, or a file's hash doesn't match.
    """
    for relative, sha256 in _MINILM_FILES.items():
        target = model_dir / relative
        if _file_matches(target, sha256):
            continue
        url = _MINILM_URL.format(revision=_MINILM_REVISION, path=relative)
        logger.info("Downloading the %s embedding model file %s", MINILM_NAME, relative)
        try:
            with httpx.stream(
                "GET", url, follow_redirects=True, timeout=_DOWNLOAD_TIMEOUT
            ) as response:
                response.raise_for_status()
                atomic_write_chunks(target, response.iter_bytes(), sha256=sha256)
        except (httpx.HTTPError, ChecksumError, OSError) as exc:
            raise EmbeddingError(f"Couldn't get {url}: {exc}") from exc


class MiniLMEmbedder:
    """Embeds text with ``all-MiniLM-L6-v2`` on ONNX Runtime.

    The model loads on the first call to :meth:`embed`, downloading its files if
    needed. Loading is guarded by a lock, so threads can share one embedder.

    Attributes:
        name: The model's name, stored with each vector.
        dimensions: The length of every vector, 384.
    """

    name = MINILM_NAME
    dimensions = _MINILM_DIMENSIONS

    def __init__(self, model_dir: Path) -> None:
        """Create an embedder that keeps its model files in ``model_dir``.

        Args:
            model_dir: The folder for the model files, usually in Hachi's cache.
        """
        self._model_dir = model_dir
        self._lock = threading.Lock()
        self._session: Any = None
        self._tokenizer: Any = None

    def capabilities(self) -> set[Capability]:
        """Return the embeddings capability."""
        return {Capability.EMBEDDINGS}

    def _load(self) -> None:
        with self._lock:
            if self._session is not None:
                return
            import onnxruntime
            from tokenizers import Tokenizer

            download_minilm(self._model_dir)
            tokenizer = Tokenizer.from_file(str(self._model_dir / "tokenizer.json"))
            tokenizer.enable_truncation(max_length=_MINILM_MAX_TOKENS)
            tokenizer.enable_padding(pad_id=0, pad_token="[PAD]")  # noqa: S106 (a padding token)
            options = onnxruntime.SessionOptions()
            options.log_severity_level = 3
            self._session = onnxruntime.InferenceSession(
                str(self._model_dir / "onnx" / "model.onnx"),
                sess_options=options,
                providers=["CPUExecutionProvider"],
            )
            self._tokenizer = tokenizer

    def _embed_batch(self, texts: list[str]) -> npt.NDArray[np.float32]:
        import numpy as np

        encoded = self._tokenizer.encode_batch(texts)
        ids = np.array([e.ids for e in encoded], dtype=np.int64)
        mask = np.array([e.attention_mask for e in encoded], dtype=np.int64)
        inputs = {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)}
        hidden = self._session.run(None, inputs)[0]
        # Mean of the token vectors, ignoring padding, then scaled to unit length.
        weights = mask[..., np.newaxis].astype(np.float32)
        pooled = (hidden * weights).sum(axis=1) / np.clip(weights.sum(axis=1), 1e-9, None)
        norms = np.linalg.norm(pooled, axis=1, keepdims=True)
        result: npt.NDArray[np.float32] = (pooled / np.clip(norms, 1e-12, None)).astype(np.float32)
        return result

    def embed(self, texts: list[str]) -> list[list[float]]:
        """Embed texts, 32 at a time.

        Args:
            texts: The texts to embed; anything past 256 tokens is ignored.

        Returns:
            One unit-length vector of 384 floats per text, in the same order.

        Raises:
            EmbeddingError: When the model can't be downloaded, verified, loaded, or run.
        """
        if not texts:
            return []
        try:
            self._load()
            vectors: list[list[float]] = []
            for start in range(0, len(texts), _BATCH_SIZE):
                vectors.extend(self._embed_batch(texts[start : start + _BATCH_SIZE]).tolist())
        except EmbeddingError:
            raise
        except Exception as exc:
            # Boundary: ONNX Runtime and tokenizers raise their own exception types.
            raise EmbeddingError(f"The {MINILM_NAME} model failed: {exc}") from exc
        return vectors
