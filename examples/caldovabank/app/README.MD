# Caldova Bank application

Python application and worker modules for the [Caldova Bank demo](../README.md).

`main.py` hosts the application; `banking.py` implements banking operations.
The database, environment, authentication, metrics, and storage modules support
the dashboard and workers. `ha.py` and `ha_bootstrap.py` support HA scenarios.
Browser assets and HTML live in [static](static/README.MD) and
[templates](templates/README.MD).

Use the parent guide to select the intended environment and entry point.
Do not treat deployment or benchmark approval as permission to reset data.
