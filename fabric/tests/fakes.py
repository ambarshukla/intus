"""A scripted stand-in for `requests.Session`, shared by the client tests."""

from __future__ import annotations

import json
from dataclasses import dataclass, field


@dataclass
class FakeResponse:
    status_code: int
    body: object = None
    headers: dict = field(default_factory=dict)

    @property
    def content(self) -> bytes:
        return b"" if self.body is None else json.dumps(self.body).encode()

    @property
    def text(self) -> str:
        return self.content.decode()

    def json(self):
        return self.body


class FakeSession:
    """Returns queued responses in order and records every request."""

    def __init__(self, responses: list[FakeResponse]):
        self.responses = list(responses)
        self.calls: list[tuple[str, str, dict]] = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return self.responses.pop(0)
