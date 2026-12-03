# Security policy

## Reporting a vulnerability

Please report security problems privately, not in a public issue: use **Security → Report a vulnerability** on this
repository's GitHub page. Include what you found, how to reproduce it and, if you can, what you think the impact is.

This is a portfolio project, so there is no bug bounty and no service-level promise, but reports are read and answered.

## What is in scope

The code in this repository: the Lambda functions, the Cloud Run services, the CloudFormation template and the web UI.
Any deployment of it is run by whoever deployed it, so reports about a particular running copy belong with that owner.

## How the project handles security

The design choices are written up in [docs/DECISIONS.md](docs/DECISIONS.md#security) and
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): default-deny routes, one least-privilege role per function, a private
bucket with short-lived signed links minted after an access check, no long-lived shared secret between clouds, and a detector that
fetches only from the project's own bucket. Known gaps, such as signed links that work for anyone who holds them until
they expire, and no CAPTCHA or WAF on sign-up, are listed under "Status and limitations" in the [README](README.md).

CI runs CodeQL, `pip-audit` and `npm audit` on every push, and Dependabot proposes dependency updates.

No keys, passwords or tokens are stored in this repository. If you find one, please report it the same way.
