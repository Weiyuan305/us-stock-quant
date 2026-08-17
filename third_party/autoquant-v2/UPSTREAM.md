# AutoQuant V2 upstream pin

- Repository: https://github.com/TraderAlice/Auto-Quant-V2
- Version: `0.9.31`
- Commit: `0913ebdee58b693a4066185034c11f4de21d2df8`
- Retrieved: 2026-08-14
- Python contract: `>=3.11,<3.13`; Northstar executes it with its existing Python 3.12 interpreter.
- Local changes to upstream package files: none.

Only the upstream `autoquant/` Python package and the package metadata needed for audit are
vendored. Northstar integration code lives under `backend/src/us_stock_quant` and invokes the
package through `python -m autoquant.cli` in a separate process.

The pinned upstream README declares the project as MIT licensed. The pinned commit does not
contain a standalone `LICENSE` file; this absence is retained here rather than inventing or
rewriting upstream attribution.
