import pytest
import requests

from auroracast.ingest import http


class FakeResponse:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self.body = body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code}", response=self)

    def json(self):
        if isinstance(self.body, Exception):
            raise self.body
        return self.body


@pytest.fixture
def responses(monkeypatch):
    """Queue of responses (or exceptions) returned by successive requests.get calls."""
    queue, calls = [], []

    def fake_get(url, params=None, timeout=None):
        calls.append(url)
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(http.requests, "get", fake_get)
    monkeypatch.setattr(http.time, "sleep", lambda s: None)
    return queue, calls


def test_retries_transient_errors_then_succeeds(responses):
    queue, calls = responses
    queue += [requests.ConnectionError("drop"), FakeResponse(503), FakeResponse(body=[1, 2])]
    assert http.get_json("u", attempts=3) == [1, 2]
    assert len(calls) == 3


def test_retries_failed_validation(responses):
    queue, calls = responses
    queue += [FakeResponse(body={"message": "busy"}), FakeResponse(body=[])]

    def must_be_list(data):
        if not isinstance(data, list):
            raise ValueError("not a list")

    assert http.get_json("u", validate=must_be_list) == []
    assert len(calls) == 2


def test_gives_up_after_last_attempt(responses):
    queue, calls = responses
    queue += [requests.Timeout("slow")] * 3
    with pytest.raises(requests.Timeout):
        http.get_json("u", attempts=3)
    assert len(calls) == 3


def test_does_not_retry_client_errors(responses):
    queue, calls = responses
    queue += [FakeResponse(404)]
    with pytest.raises(requests.HTTPError):
        http.get_json("u", attempts=3)
    assert len(calls) == 1
