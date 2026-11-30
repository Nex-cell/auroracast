"""HTTP fetching with short retries, shared by the live ingests (NOAA RTSW, GFZ Kp).

A failed hourly poll is only retried by the next scheduled run, so transient errors (timeouts,
connection drops, 5xx, 429, or a malformed body) are retried a few times within the same run.
Other 4xx errors are not retried, because repeating the same request will not fix them.
"""

import logging
import time
from collections.abc import Callable
from typing import Any

import requests

log = logging.getLogger(__name__)

RETRY_STATUS = {429, 500, 502, 503, 504}


def get_json(url: str, *, params: dict | None = None, timeout: float = 30,
             validate: Callable[[Any], None] | None = None,
             attempts: int = 3, backoff_seconds: float = 10) -> Any:
    """GET `url` and return the decoded JSON, retrying transient failures.

    `validate` is called on the decoded body and should raise ValueError if the shape is wrong;
    that counts as a transient failure too. The last error is raised after `attempts` tries.
    """
    for attempt in range(1, attempts + 1):
        try:
            resp = requests.get(url, params=params, timeout=timeout)
            if resp.status_code in RETRY_STATUS:
                raise requests.HTTPError(f"{resp.status_code} from {url}", response=resp)
            resp.raise_for_status()  # other 4xx: raised immediately below, not retried
            data = resp.json()
            if validate is not None:
                validate(data)
            return data
        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else None
            if status not in RETRY_STATUS or attempt == attempts:
                raise
            error = exc
        except (requests.ConnectionError, requests.Timeout, ValueError) as exc:
            # ValueError covers invalid JSON (requests' JSONDecodeError) and failed validation
            if attempt == attempts:
                raise
            error = exc
        wait = backoff_seconds * attempt
        log.warning("attempt %d/%d for %s failed (%s); retrying in %.0f s", attempt, attempts, url, error, wait)
        time.sleep(wait)
    raise AssertionError("unreachable")
