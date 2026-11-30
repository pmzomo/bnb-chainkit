# Changelog

All important changes are listed here. This project follows [Semantic Versioning](https://semver.org/).

## 0.1.0 (2026-11-30)

First release.

* `measure`: finds out when a token can be sold after it is bought, exact to the block or second. It tells apart rules
  that depend on blocks, time, either or both. It tests each main PancakeSwap v2 and v3 pool separately, and reports
  the longest wait.
* Checks on both sides of every limit, on the real clock, at later times, and for limits on the size of a sale. An
  exact comparison with a normal simulation includes the gas used.
* Unclear results are never a yes. They include tokens that sell in some pools but not others, and tokens that are
  blocked later, which can be a trap or a limit of simulation.
* `replay` and `--confirm`: repeat every sale test on the same block, with another endpoint or different software.
* `doctor`: checks an endpoint and shows how its simulation clock works.
* `experiment`: runs any calls, then any other calls an exact number of blocks and seconds later. This includes
  moments that `eth_simulateV1` refuses, such as the next block in the same second.
* `simulator`: proves which block, clock, chain and gas limit each response used, and refuses the rest.
