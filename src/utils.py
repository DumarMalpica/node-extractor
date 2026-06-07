import hashlib


def compute_sha256(file_path: str) -> str:
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def compute_sha256_buffer(data: bytes) -> str:
    h = hashlib.sha256()
    for i in range(0, len(data), 65536):
        h.update(data[i : i + 65536])
    return h.hexdigest()
