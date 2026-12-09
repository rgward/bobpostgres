# Benchmark client infrastructure

`centralus-client.bicep` defines the reference Windows benchmark client and its
supporting resources. [Bootstrap scripts](scripts/README.MD) install and verify
the guest environment and TLS prerequisites.

Use the deployment wrapper described in the [package guide](../../README.md)
rather than deploying this template independently. Review billable resources
and subscription-level Defender changes before approval.
