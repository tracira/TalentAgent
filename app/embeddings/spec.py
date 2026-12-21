"""Which embedding model we use, pinned exactly.

Change MODEL_REVISION or TEMPLATE_VERSION and MODEL_VERSION changes with it. Rows
store the version they were embedded with, so the next import re-embeds them.
"""

from pathlib import Path

MODEL_REPO = "BAAI/bge-small-en-v1.5"
MODEL_REVISION = "5c38ec7c405ec4b44b94cc5a9bb96e735b38267a"
# Bump when the text fed to the model changes (see app/embeddings/text.py).
TEMPLATE_VERSION = "t1"

EMBEDDING_DIM = 384
MAX_TOKENS = 512

MODEL_VERSION = f"bge-small-en-v1.5@{MODEL_REVISION[:8]}+{TEMPLATE_VERSION}"

# local file name -> (path inside the HF repo, sha256, size in bytes)
MODEL_FILES: dict[str, tuple[str, str, int]] = {
    "model.onnx": (
        "onnx/model.onnx",
        "828e1496d7fabb79cfa4dcd84fa38625c0d3d21da474a00f08db0f559940cf35",
        133093490,
    ),
    "tokenizer.json": (
        "tokenizer.json",
        "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66",
        711396,
    ),
}

DEFAULT_MODEL_DIR = Path(__file__).resolve().parents[2] / "models" / "bge-small-en-v1.5"
