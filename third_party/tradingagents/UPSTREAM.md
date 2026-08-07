# Upstream provenance

- Repository: <https://github.com/TauricResearch/TradingAgents>
- Version: `0.3.1`
- Commit: `a33fd4c0f134485a43553a2c23a63cb14adbd88f`
- License: Apache-2.0 (see `LICENSE`)
- Imported: 2026-08-07

This directory is an unmodified source snapshot, except for this provenance file. Northstar-owned integration code lives outside this directory.

## Refresh procedure

1. Clone the official repository into a temporary directory and check out the intended commit.
2. Review its changelog, license, Python requirements, public `TradingAgentsGraph` API, and test suite.
3. Replace this snapshot while excluding only the upstream `.git` directory.
4. Restore this `UPSTREAM.md` with the new version and commit.
5. Compare relative paths and SHA-256 hashes with the clean checkout, excluding `UPSTREAM.md`.
6. Recreate `.venv`, run upstream tests, and run all Northstar backend/frontend tests.
