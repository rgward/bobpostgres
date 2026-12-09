"""Durable JSON objects and fenced leases. No filesystem production state."""
import contextlib
import json
import os
import threading
import time

from azure.core.exceptions import HttpResponseError, ResourceExistsError, ResourceNotFoundError
from azure.identity import DefaultAzureCredential
from azure.storage.blob import BlobServiceClient
from app.environment import current


class Busy(Exception):
    pass


class Store:
    def __init__(self):
        if os.environ["BLOB_URL"].rstrip("/") != current().blob_url:
            raise RuntimeError("Control storage is outside the selected banking environment")
        self.credential = DefaultAzureCredential()
        self.container = BlobServiceClient(
            os.environ["BLOB_URL"], credential=self.credential,
            connection_timeout=10, read_timeout=20, retry_total=2,
        ).get_container_client("control")

    def read(self, name, default=None):
        try:
            return json.loads(self.container.get_blob_client(name).download_blob().readall())
        except ResourceNotFoundError:
            return default

    def write(self, name, value, lease=None):
        self.container.get_blob_client(name).upload_blob(
            json.dumps(value, allow_nan=False), overwrite=True, lease=lease,
        )

    def create(self, name, value):
        try:
            self.container.get_blob_client(name).upload_blob(json.dumps(value), overwrite=False)
        except ResourceExistsError:
            pass
        except HttpResponseError as exc:
            # Storage checks an existing lease before the create-only condition.
            if exc.status_code != 412 or exc.error_code != "LeaseIdMissing":
                raise

    @contextlib.contextmanager
    def locked(self, name, renew=False):
        """60s lease; renewal loss fences writes and forces subprocess termination."""
        self.create(name, {})
        try:
            lease = self.container.get_blob_client(name).acquire_lease(lease_duration=60)
        except HttpResponseError as exc:
            if exc.status_code == 409:
                raise Busy("Durable owner holds the lease") from exc
            raise
        guard = LeaseGuard(lease)
        if renew:
            guard.start()
        try:
            yield guard
            guard.check()
        finally:
            guard.close()


class LeaseGuard:
    def __init__(self, lease):
        self.lease = lease
        self.lost = threading.Event()
        self.stop = threading.Event()
        self.thread = None
        self.watchdog = None
        self.last_renewed = time.monotonic()
        self.callbacks = []

    def on_lost(self, callback):
        self.check()
        self.callbacks.append(callback)

    def fence(self):
        if self.lost.is_set():
            return
        self.lost.set()
        for callback in list(self.callbacks):
            with contextlib.suppress(Exception):
                callback()

    def start(self):
        def renew():
            while not self.stop.wait(10):
                try:
                    self.lease.renew()
                    self.last_renewed = time.monotonic()
                except Exception:
                    self.fence()
                    return
        def watch():
            # Stop owned I/O well BEFORE Azure can grant a new 60s owner. Independent
            # of network renewal: a hung SDK request cannot extend the safe deadline.
            while not self.stop.wait(1):
                if time.monotonic() - self.last_renewed >= 35:
                    self.fence()
                    return
        self.thread = threading.Thread(target=renew, daemon=True)
        self.watchdog = threading.Thread(target=watch, daemon=True)
        self.thread.start()
        self.watchdog.start()

    def check(self):
        if self.lost.is_set() or time.monotonic() - self.last_renewed >= 35:
            self.fence()
            raise RuntimeError("Ownership lease lost; run is fenced")

    def close(self):
        self.stop.set()
        if self.thread:
            self.thread.join(timeout=25)
        if self.watchdog:
            self.watchdog.join(timeout=20)
        with contextlib.suppress(Exception):
            self.lease.release()

    def write(self, store, name, value):
        self.check()
        store.write(name, value, self.lease)
