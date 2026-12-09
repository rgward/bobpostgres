# Agent Framework Responses host

`main.py` implements the hosted agent entry point. `Dockerfile` and
`requirements.txt` define its container and Python runtime; `eval.yaml` contains
evaluation configuration.

[Agent configurations](.agent_configs/README.MD) hold the baseline instructions
and metadata. Use the [project guide](../../README.md) for environment setup,
local invocation, and deployment. Keep real credentials out of `.env.example`.
