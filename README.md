# infra

Infrastructure as code for [HATOS](https://github.com/openhatos) and
`openhatos.org`.

**Status:** The [OpenHATOS package repositories](packages/README.md) are live
at `packages.openhatos.org`. Other infrastructure is still planned.

## Planned contents

- Cloudflare configuration: Workers, R2 buckets, DNS records and redirect
  rules for `openhatos.org`.
- Release endpoints: `updates.openhatos.org` (signed TUF update repository),
  and `images.openhatos.org` (SD images and catalogue).
- Public signing keys and their fingerprints, and update-channel policy.
- Scripts that apply repository rulesets across the org.

Changes will be planned on pull requests and applied on merge through a
protected environment.

## Current state outside this repository

These were set up by hand in the Cloudflare zone and should be moved here:

- A proxied `AAAA 100::` record for `openhatos.org` and a Single Redirect
  rule that sends `openhatos.org` to `https://www.openhatos.org` (301,
  path and query kept).
- The `www.openhatos.org` custom domain, managed by
  [`website`](https://github.com/openhatos/website)'s `wrangler.jsonc`.

See [proposal 0001](https://github.com/openhatos/.github/blob/main/proposals/0001-org-structure.md) for the plan.
