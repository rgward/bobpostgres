# Campsites application scripts

`deploy.ps1` orchestrates Azure deployment.
`grant-database-access.mjs` supports database authorization.
`smoke-bookings.mjs` exercises the booking workflow.

Follow the [app guide](../README.md) for prerequisites, deployment parameters,
and validation. Booking smoke checks write test reservations; use the documented
cleanup behavior and never remove unrelated bookings.
