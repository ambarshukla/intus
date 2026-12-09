"""Upload the generated extract to a lakehouse's Files area in OneLake.

OneLake speaks the Azure Data Lake Storage Gen2 (ADLS Gen2) "DFS" protocol,
so a file is written in three calls, the same as against any ADLS Gen2
account: create an empty file, append the bytes in chunks, then flush at the
final length to commit. Nothing Fabric-specific is needed beyond the endpoint
and a token for the Storage resource.

Every file is checked against the generator's manifest (row count is checked
later, by the bronze notebook; here it is the sha256) *before* it is sent, so
a truncated or hand-edited extract is refused locally instead of landing and
being discovered three steps later.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import requests

from intus_fabric import auth

ENDPOINT = "https://onelake.dfs.fabric.microsoft.com"
API_VERSION = "2023-11-03"
CHUNK_BYTES = 8 * 1024 * 1024
#: Where in the lakehouse's Files area the raw extract lands; bronze reads it.
LANDING_DIR = "Files/landing/raw"


class ManifestMismatchError(RuntimeError):
    """A local file does not match what the generator's manifest recorded."""


@dataclass(frozen=True)
class ManifestFile:
    dataset: str
    path: str
    rows: int
    sha256: str


def read_manifest(directory: Path) -> list[ManifestFile]:
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    return [
        ManifestFile(f["dataset"], f["path"], int(f["rows"]), f["sha256"])
        for f in manifest["files"]
    ]


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def verify_extract(directory: Path) -> list[ManifestFile]:
    """Every manifest file exists locally with the recorded hash."""
    files = read_manifest(directory)
    for entry in files:
        local = directory / entry.path
        if not local.is_file():
            raise ManifestMismatchError(f"{entry.path}: listed in manifest but missing")
        actual = sha256_of(local)
        if actual != entry.sha256:
            raise ManifestMismatchError(
                f"{entry.path}: sha256 {actual[:12]}… != manifest {entry.sha256[:12]}…"
            )
    return files


def _chunks(path: Path, size: int) -> Iterator[bytes]:
    with path.open("rb") as handle:
        while block := handle.read(size):
            yield block


class OneLakeWriter:
    def __init__(
        self,
        workspace_id: str,
        lakehouse_id: str,
        token_provider: Callable[[], str] = lambda: auth.token(auth.STORAGE_SCOPE),
        session: requests.Session | None = None,
    ) -> None:
        self._root = f"{ENDPOINT}/{workspace_id}/{lakehouse_id}"
        self._token = token_provider
        self._session = session or requests.Session()

    def _call(self, method: str, url: str, **kwargs) -> requests.Response:
        headers = {"Authorization": f"Bearer {self._token()}", "x-ms-version": API_VERSION}
        headers.update(kwargs.pop("headers", {}))
        response = self._session.request(method, url, headers=headers, timeout=300, **kwargs)
        if response.status_code >= 400:
            raise RuntimeError(f"{method} {url} -> {response.status_code}: {response.text[:300]}")
        return response

    def upload(self, local: Path, remote_path: str) -> int:
        """Write `local` to `remote_path` (relative to the lakehouse root)."""
        url = f"{self._root}/{remote_path}"
        # PUT ?resource=file creates the file (and any missing parent
        # directories), replacing an existing one: a rerun is idempotent.
        self._call("PUT", f"{url}?resource=file")
        position = 0
        for block in _chunks(local, CHUNK_BYTES):
            self._call("PATCH", f"{url}?action=append&position={position}", data=block)
            position += len(block)
        self._call("PATCH", f"{url}?action=flush&position={position}")
        return position

    def upload_extract(self, directory: Path, log: Callable[[str], None] = print) -> int:
        files = verify_extract(directory)
        total = 0
        for entry in [*files, ManifestFile("manifest", "manifest.json", 0, "")]:
            sent = self.upload(directory / entry.path, f"{LANDING_DIR}/{entry.path}")
            total += sent
            log(f"  {entry.path}: {sent:,} bytes")
        return total
