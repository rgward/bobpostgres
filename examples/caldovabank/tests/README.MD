# Bank regression tests

Python tests cover application behavior, workloads, worker coordination,
authentication, environment guards, deployment, private networking, and HA.
`dashboard_ui.test.cjs` and `test_dashboard_ui.py` cover browser-facing behavior.

[Fixtures](fixtures/README.MD) include a fake Azure CLI for scripted tests.
Use the development dependencies and test instructions in the
[demo guide](../README.md). Check each selected test's prerequisites before
running database, browser, or environment-dependent checks.
