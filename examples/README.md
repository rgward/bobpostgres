# PostgreSQL examples

| Example | Description |
| --- | --- |
| [Caldova Bank](caldovabank/README.md) | Transaction processing and PostgreSQL comparison demos |
| [Caldova Logistics](caldovalogistics/README.md) | Logistics operations, AI pipelines, vector search, agents, and observability |
| [Campsites](campsites/README.md) | Local PostgreSQL portability, migration, and a campsite web app |

These examples were copied from
[microsoft/bobpgdemos](https://github.com/microsoft/bobpgdemos).
Their existing documentation may describe a previously deployed environment;
those descriptions are not verification of current live behavior.

## Working directories and configuration

For Campsites instructions that use `.\campsites\...`, start in this directory:

```powershell
Set-Location .\examples
.\campsites\scripts\local.ps1 -Action Start
```

For Caldova Bank and Caldova Logistics, start in the individual example directory
and follow its README.

Local credentials, virtual environments, caches, build output, Azure deployment
state under `.azure`, and MP4 recordings are not included. Generate or configure
your own local settings before running a demo. Some Caldova Bank tooling depends
on the original environment's `.azure` configuration, including
`.azure/requirements.json` and approved deployment plans; those files are not
included. This copy is not a ready-to-deploy configuration for a new subscription.
Some original documentation and tests also refer to source-repository skills,
which are not included here.

Azure scripts may create billable resources or change an existing environment.
Review their scope, defaults, and approval requirements before executing them.
No Azure resources were deployed or changed when copying these examples.

## License

The copied examples retain the Microsoft Corporation MIT copyright and license
notice in [LICENSE](LICENSE). The repository's [root license](../LICENSE) applies
to its original content.
