# Benchmark client maintenance

`Update-WindowsBenchmarkClient.ps1` and `BenchmarkClientPatch.psm1` implement
the required Windows client patch workflow. `BenchmarkClientPatch.Tests.ps1`
contains its offline regression tests.

The workflow can install updates, remove Python, and reboot the benchmark VM.
Follow the approval and launch-gate instructions in the
[package guide](../../README.md). Local `.private-records` evidence is ignored
by Git and must not be committed.
