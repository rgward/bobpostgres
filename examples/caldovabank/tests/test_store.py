from types import SimpleNamespace

import pytest
from azure.core.exceptions import HttpResponseError, ResourceExistsError

from app.store import Busy, Store


def error(status, code):
    result = HttpResponseError("Storage error")
    result.status_code = status
    result.error_code = code
    return result


class Blob:
    def __init__(self, failure):
        self.failure = failure
        self.acquire_calls = 0

    def upload_blob(self, data, **kwargs):
        assert kwargs == {"overwrite": False}
        raise self.failure

    def acquire_lease(self, **kwargs):
        self.acquire_calls += 1
        assert kwargs == {"lease_duration": 60}
        raise error(409, "LeaseAlreadyPresent")


def store_with(blob):
    result = Store.__new__(Store)
    result.container = SimpleNamespace(get_blob_client=lambda name: blob)
    return result


@pytest.mark.parametrize("failure", [
    ResourceExistsError("Already exists"),
    error(412, "LeaseIdMissing"),
])
def test_existing_leased_blob_is_busy_not_an_internal_server_error(failure):
    blob = Blob(failure)
    with pytest.raises(Busy):
        with store_with(blob).locked("active.json"):
            pytest.fail("A competing lease must never be bypassed")
    assert blob.acquire_calls == 1


@pytest.mark.parametrize("failure", [
    error(403, "AuthorizationPermissionMismatch"),
    error(412, "ConditionNotMet"),
    error(412, "LeaseIdMismatchWithBlobOperation"),
    error(500, "InternalError"),
])
def test_other_create_failures_surface_without_a_success_fallback(failure):
    blob = Blob(failure)
    with pytest.raises(HttpResponseError) as caught:
        store_with(blob).create("active.json", {})
    assert caught.value is failure
    assert blob.acquire_calls == 0


def test_bootstrap_lease_contention_requests_systemd_retry(monkeypatch, capsys):
    import contextlib
    import json
    import sys
    if sys.platform == "win32":
        monkeypatch.setitem(sys.modules, "pwd", SimpleNamespace(
            getpwnam=lambda name: pytest.fail("Identity lookup before bootstrap lease ownership"),
        ))
    from app import bootstrap

    class BusyStore:
        def read(self, name, default=None):
            return {"phase": "completed", "pin": {"server_version_num": 170006}}

        @contextlib.contextmanager
        def locked(self, name, renew=False):
            raise Busy("Previous bootstrap lease has not expired")
            yield

    monkeypatch.setenv("KIND", "database")
    monkeypatch.setattr(bootstrap, "Path", lambda value: SimpleNamespace(
        read_text=lambda: json.dumps({"KIND": "database"}),
    ))
    monkeypatch.setattr(bootstrap, "Store", BusyStore)
    with pytest.raises(SystemExit) as caught:
        bootstrap.main()
    assert caught.value.code == 1
    assert json.loads(capsys.readouterr().out)["phase"] == "waiting_for_bootstrap_ownership"
