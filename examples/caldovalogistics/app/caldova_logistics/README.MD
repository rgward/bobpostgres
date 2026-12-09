# Control Tower Python package

`main.py` defines the FastAPI application. `database.py` and `repository.py`
provide database access; `models.py` defines application models. `agent.py`
integrates the hosted agent, and `pipeline_source.py` supplies pipeline display
content.

[Static assets](static/README.MD) and [templates](templates/README.MD) implement
the browser UI. See the [application guide](../README.md) for configuration,
primary/reader routing, and the distinction between the pipeline animation and
live execution.
