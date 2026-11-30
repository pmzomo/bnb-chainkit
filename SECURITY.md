# Security policy

People may use this tool to decide whether to buy a token, so a wrong "yes" is the most serious kind of bug.

## Reporting a vulnerability

Please do **not** open a public issue. Email **pmzomo@gmail.com** with the subject "bnb-chainkit security", a
description, and steps to reproduce the problem. If it involves a token or an endpoint, include the saved JSON report.
We aim to reply within 3 business days, and to release a fix for serious problems within 14 days.

## Supported versions

| Version | Supported |
|---|---|
| 0.1.x | Yes |

## What to report

* A result that says a token can be sold when it cannot, at the tested size, moment and pool.
* A wrong clock, block, chain or gas limit that is not noticed.
* A way for a token or an endpoint to make an unclear result look clear.
* An API key or any other part of an RPC URL, except its host, appearing in output, reports or errors.
* Text chosen by a token appearing anywhere except `token_message` (`untrusted_token_message` in JSON), or getting
  past the cleaning of control characters.
* A report file that makes `replay` do anything except repeat a simulation.

A new kind of trap that the tool cannot recognise is also useful to know about, even if the result was "unclear".

## What the tool never does

It never asks for, creates or stores private keys. It never signs or sends a transaction.
