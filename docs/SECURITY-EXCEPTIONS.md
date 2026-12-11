# Dependency audit policy

Flow Review requires zero findings in both its full and production npm audits.
The build checks the dependency lockfile and inventories the modules and assets
in the browser bundle. The policy currently has no advisory exclusions.
[Audit policy](../apps/flow-review/web/scripts/audit-policy.json)

## Picomatch development tooling

The temporary exception for the Picomatch development dependency has ended.
GitHub withdrew GHSA-fc5q-39xc-vjpf on November 18, 2026. Future audit
findings are checked under the current policy.
[Withdrawn advisory](https://github.com/advisories/GHSA-fc5q-39xc-vjpf) · [Closed tracking issue](https://github.com/e2llm/trollm/issues/7)
