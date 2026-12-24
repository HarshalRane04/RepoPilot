"""Keep early setup errors and the terminal result within one fixed-size log budget."""

from collections.abc import Callable
from io import BytesIO
from typing import BinaryIO

MAX_OUTPUT_BYTES = 8_000
OMITTED = b"\n[RepoPilot omitted part of the command output]\n"


def capture_output(stream: BinaryIO, redact: Callable[[str], str]) -> str:
    stream.flush()
    size = stream.seek(0, 2)
    stream.seek(0)

    def clean(data: bytes) -> bytes:
        return redact(data.decode("utf-8", errors="ignore")).encode()

    first_limit = 2600
    last_limit = MAX_OUTPUT_BYTES - first_limit - len(OMITTED)
    if size <= MAX_OUTPUT_BYTES:
        data = clean(stream.read(size))
        if len(data) <= MAX_OUTPUT_BYTES:
            return data.decode()
        prefix, tail = data[:first_limit], data
    else:
        # A partial line may be missing the label that identified a secret.
        # Keep complete lines on both sides of the gap and never load a huge log.
        first = stream.read(first_limit)
        prefix = clean(first[:first.rfind(b"\n") + 1])[:first_limit]
        stream.seek(size - last_limit - 1)
        tail = clean(stream.read(last_limit + 1).partition(b"\n")[2])
    prefix = prefix[:prefix.rfind(b"\n") + 1]
    if len(tail) > last_limit:
        tail = tail[-last_limit - 1:].partition(b"\n")[2]
    return (prefix + OMITTED + tail).decode("utf-8", errors="ignore")


def captured_text(value: str, redact: Callable[[str], str]) -> str:
    return capture_output(BytesIO(value.encode()), redact)
