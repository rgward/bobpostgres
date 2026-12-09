# Campsites TypeScript service

`server.ts` starts the service and `app.ts` defines HTTP behavior.
`domain.ts` and `repository.ts` define the domain and data-access contracts.
`postgres.ts` implements the PostgreSQL adapter; `queries.ts` contains the SQL
definitions also used by the Debug response.

See the [app guide](../README.md) for local execution, validation, and deployment.
Keep query execution and displayed SQL aligned; Debug is not an arbitrary SQL
execution endpoint.
