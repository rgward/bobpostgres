# Bank SQL workloads

- `schema.sql` defines workload database objects.
- `seed.sql` supplies initial workload data.
- `banking.sql` and `tpcb-like.sql` define transaction workloads.

Use the [demo workflow](../README.md) to prepare and run the selected profile.
Schema creation and seeding mutate data and must not be run against an adopted
benchmark environment as a readiness check.
