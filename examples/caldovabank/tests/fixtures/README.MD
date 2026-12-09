# Bank test fixtures

`az.cmd` and `fake-az.ps1` provide a fake Azure CLI for regression tests.
They let tests exercise command handling without relying on real Azure changes.

These files are test support, not deployment commands. Keep their use scoped to
the [test suite](../README.MD); do not replace the normal Azure CLI in a working
deployment session.
