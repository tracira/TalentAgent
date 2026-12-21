from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

import numpy as np
import onnxruntime as ort
from numpy.typing import NDArray
from tokenizers import Padding, Tokenizer, Truncation

from app.embeddings.spec import DEFAULT_MODEL_DIR, EMBEDDING_DIM, MAX_TOKENS, MODEL_VERSION


class Encoder(Protocol):
    """Turns texts into L2-normalised vectors. Rows are stored with `model_version`."""

    model_version: str

    def encode(self, texts: Sequence[str]) -> NDArray[np.float32]: ...


class ModelNotFoundError(FileNotFoundError):
    pass


class OnnxEncoder:
    """BAAI/bge-small-en-v1.5 on CPU: CLS pooling, then L2 normalisation."""

    def __init__(
        self,
        model_dir: Path = DEFAULT_MODEL_DIR,
        *,
        batch_size: int = 32,
        threads: int | None = None,
    ) -> None:
        model_path = model_dir / "model.onnx"
        tokenizer_path = model_dir / "tokenizer.json"
        for path in (model_path, tokenizer_path):
            if not path.is_file():
                raise ModelNotFoundError(f"{path} is missing; run `make model`")

        # onnxruntime ships a telemetry provider that is on by default in some builds.
        # An embedding service has no reason to report anything, so switch it off.
        ort.disable_telemetry_events()
        options = ort.SessionOptions()
        if threads is not None:
            options.intra_op_num_threads = threads
        self._session = ort.InferenceSession(
            str(model_path), sess_options=options, providers=["CPUExecutionProvider"]
        )
        self._input_names = {item.name for item in self._session.get_inputs()}

        # tokenizers 1.x: compile once, pass truncation and padding per call.
        self._tokenizer = Tokenizer.from_file(str(tokenizer_path)).compile()
        self._truncation = Truncation(max_length=MAX_TOKENS)
        # [PAD] is id 0 in this vocabulary; it pads to the longest text in the batch.
        self._padding = Padding(pad_id=0, pad_token="[PAD]")  # noqa: S106 - not a password

        self._batch_size = batch_size
        self.model_version = MODEL_VERSION

    def encode(self, texts: Sequence[str]) -> NDArray[np.float32]:
        # Similar lengths per batch means less padding. Results go back in input order.
        order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
        vectors = np.empty((len(texts), EMBEDDING_DIM), dtype=np.float32)
        for offset in range(0, len(order), self._batch_size):
            indices = order[offset : offset + self._batch_size]
            vectors[indices] = self._encode_batch([texts[i] for i in indices])
        return vectors

    def _encode_batch(self, texts: list[str]) -> NDArray[np.float32]:
        encodings = self._tokenizer.encode_batch(
            texts, padding=self._padding, truncation=self._truncation
        )
        input_ids = np.array([e.ids for e in encodings], dtype=np.int64)
        feed = {
            "input_ids": input_ids,
            "attention_mask": np.array([e.attention_mask for e in encodings], dtype=np.int64),
        }
        if "token_type_ids" in self._input_names:
            feed["token_type_ids"] = np.zeros_like(input_ids)

        hidden = self._session.run(None, feed)[0]  # (batch, tokens, EMBEDDING_DIM)
        if hidden.shape[-1] != EMBEDDING_DIM:
            raise RuntimeError(f"model returned {hidden.shape[-1]} dimensions, expected 384")
        cls = np.asarray(hidden[:, 0, :], dtype=np.float32)
        norms = np.linalg.norm(cls, axis=1, keepdims=True)
        return np.asarray(cls / np.maximum(norms, 1e-12), dtype=np.float32)
