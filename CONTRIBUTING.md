# Contributing

Thanks for looking. This is a portfolio project, but fixes and ideas are welcome.

## Set up

```bash
git clone https://github.com/VLucasChen/Aussie-Ecoguard && cd Aussie-Ecoguard
make test      # unit tests: AWS is mocked and Cognito tokens are signed locally, so no cloud account is needed
make lint      # ruff on the Python code, cfn-lint on the template
make web       # format check, lint, type-check, unit tests and build the web UI
```

[docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) explains how the code and the tests are organised and how to add a function or a
species.

## Making a change

1. Open an issue first for anything larger than a small fix, so the direction can be agreed.
2. Keep a change to one concern, and add or update a test for it. A bug fix should come with a test that fails without it.
3. Run `make test` and `make lint` before you push. CI runs the same checks plus coverage (at least 85%),
   dependency audits, CodeQL and the web unit and browser tests.
4. Write commit messages as [Conventional Commits](https://www.conventionalcommits.org/): `type(scope): description` in
   the imperative, lower case, no full stop, at most 72 characters (Dependabot's own titles are exempt). Types: `feat`,
   `fix`, `docs`, `style`, `refactor`, `test`, `ci`, `build`, `chore`. Scopes: `auth`, `upload`, `thumbnail`, `detector`,
   `tagger`, `query`, `search`, `chatbot`, `notify`, `tools`, `ui`, `infra`, `eval`, `site` (the GitHub Pages page), `deps`.
5. Do not commit keys, passwords, tokens, `.env` files or cloud account identifiers.

## Reporting a security problem

Not here: follow [SECURITY.md](SECURITY.md).
