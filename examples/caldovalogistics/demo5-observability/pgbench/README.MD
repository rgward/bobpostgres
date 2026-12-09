# Observability pgbench scripts

- `primary-control.sql` reads the incident shipment on the primary.
- `primary-temp-write.sql` writes a temporary heartbeat table.
- `reader-tracking.sql` reads shipments and their latest events.
- `reader-guidance.sql` searches handling guidance.

Use these as custom pgbench scripts against the appropriate primary or reader
endpoint of the prepared [Logistics database](../../README.md). Each includes
a short sleep to pace activity. The temporary-write script belongs on a writable
endpoint; it is not a persistent business-data update.
