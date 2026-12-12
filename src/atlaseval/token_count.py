"""Text input estimates only. Actual usage and money reservations stay independent."""

import hashlib
import io
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import urlopen
from zipfile import BadZipFile, ZipFile

URL = "https://cdn.deepseek.com/api-docs/deepseek_v4_tokenizer.zip"
SHA256 = "89085f12ef79460ac5f66d1119325ddfc694b4ab209d80bbd81d35f081dc9614"
MAX_BYTES = 10 * 1024**2


def tokenizer_path() -> Path:
    return Path(
        os.getenv("ATLAS_EVAL_V4_TOKENIZER")
        or Path.home() / ".cache" / "atlaseval" / f"{SHA256}.json"
    )


def validated(content: bytes) -> bytes:
    if hashlib.sha256(content).hexdigest() != SHA256:
        raise ValueError("DeepSeek V4 tokenizer checksum mismatch")
    return content


def fetch() -> Path:
    """Read only the pinned data file. No downloaded Python, templates or model code."""
    path = tokenizer_path()
    if path.exists():
        validated(path.read_bytes())
        return path
    with urlopen(URL, timeout=35) as response:
        archive = response.read(MAX_BYTES + 1)
    if len(archive) > MAX_BYTES:
        raise ValueError("tokenizer archive exceeds size limit")
    try:
        with ZipFile(io.BytesIO(archive)) as bundle:
            with bundle.open("deepseek_v4_tokenizer/tokenizer.json") as source:
                raw = validated(source.read(MAX_BYTES + 1))
    except (BadZipFile, KeyError) as exc:
        raise ValueError("invalid tokenizer archive") from exc
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        handle.write(raw)
    tmp = Path(handle.name)
    try:
        # Do not overwrite a user file if a competing process got there first.
        os.link(tmp, path)
    except FileExistsError:
        validated(path.read_bytes())
    finally:
        tmp.unlink(missing_ok=True)
    return path


def estimator(mode):
    if mode == "bytes":
        return lambda body: len(json.dumps(body, ensure_ascii=False).encode()) + 64
    if mode != "deepseek-v4":
        raise ValueError("unknown input estimator")
    try:
        from tokenizers import Tokenizer
    except ImportError as exc:
        raise ValueError("install the tokenizer extra with uv sync --extra tokenizer") from exc
    path = tokenizer_path()
    if not path.is_file():
        raise ValueError("first run: uv run --extra tokenizer atlaseval fetch-tokenizer")
    tokenizer = Tokenizer.from_buffer(validated(path.read_bytes()))
    tokenizer.no_truncation()
    tokenizer.no_padding()

    def estimate(body):
        # Include tool schemas, messages and protocol fields, then reserve framing slack.
        wire = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
        count = len(tokenizer.encode(wire, add_special_tokens=False).ids)
        return count + (count + 19) // 20 + 64

    return estimate
