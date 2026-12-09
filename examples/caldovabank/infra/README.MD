# Bank infrastructure

Bicep templates, associated ARM JSON templates, parameter examples, and guest
bootstrap helpers for the Bank environments.

The files cover HorizonDB, PostgreSQL comparison nodes, HA, private networking,
credentials access, runners, and dashboards. Environment prefixes distinguish
Japan, Korea, and Orcas scenarios.

Use the environment-specific controller described in the
[demo guide](../README.md), not an arbitrary template deployment. Review
validation/what-if output and approval scope before changes; never place real
credentials in parameter files.
