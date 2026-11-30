# Contributing

Thank you for helping. Please keep every change easy to check, because people may rely on these results.

1. For anything bigger than a small fix, please discuss it first, so we can agree on the approach.
2. Add tests for new behaviour. Line and branch coverage must stay at 100%.
3. For every safety check, break the check on purpose and make sure that a test fails.
4. Run the checks:

   ```bash
   pip install -e ".[dev]"
   ruff check . && mypy && pytest --cov
   BNB_CHAINKIT_LIVE=1 pytest -m live    # optional: uses public endpoints
   ```

5. Describe changes that users will notice in `CHANGELOG.md`.

## Rules for the code

* **If something is unclear, say so.** A problem must never become a "yes". When in doubt, the verdict is `unknown`.
* **Do not trust HTTP 200.** Check what the node really did: the block, the clock, the chain and the gas.
* **Keep the fake node as strict as real nodes.** If a real node refuses something that `tests/fake_chain.py` allows,
  fix the fake node first, then the code.
* **Keep untrusted text separate.** Text from a token belongs only in `token_message`. Never show an RPC URL, only its
  host.
* **Do not use fixed addresses for simulated accounts.** A token could look for them.
* Use `requests` as the only dependency. Never add signing, sending or private keys.

By contributing, you agree that your contributions are licensed under the Apache License 2.0.
