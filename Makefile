# Common tasks. None of them needs a cloud account: AWS is mocked and Cognito tokens are signed locally.
PYTHON ?= python3
VENV   := .venv
BIN    := $(VENV)/bin

.PHONY: help install test lint web web-e2e live-test demo clean
help:
	@echo "make install  create .venv with the development dependencies"
	@echo "make test     run the unit tests (about 340)"
	@echo "make lint     ruff on the Python code, cfn-lint on the CloudFormation template"
	@echo "make web      format check, lint, type-check, unit tests and build the web UI"
	@echo "make web-e2e  browser tests of the demo build (Playwright)"
	@echo "make live-test  smoke test against a deployed copy (needs ECOGUARD_* variables, see docs/INTEGRATION_TESTS.md)"
	@echo "make demo     build the demo (simulated backend) and serve it on :4173"

$(VENV)/.installed: requirements-dev.txt
	$(PYTHON) -m venv $(VENV)
	$(BIN)/pip install -q -r requirements-dev.txt ruff
	touch $@

install: $(VENV)/.installed

test: install
	$(BIN)/python -m pytest tests -q

lint: install
	$(BIN)/ruff check .
	$(BIN)/cfn-lint infra/aws/template.yaml

live-test:
	$(BIN)/python -m pytest tests/integration -v

web-e2e:
	cd web && npm ci && npx playwright install chromium && npm run test:e2e

web:
	cd web && npm ci && npx prettier --check src tests && npx eslint . --max-warnings 0 && npx tsc --noEmit && npm test && npm run build

demo:
	cd web && npm ci && VITE_DEMO=1 npm run build -- --base ./ && npx vite preview --port 4173

clean:
	rm -rf $(VENV) web/node_modules web/dist .pytest_cache .ruff_cache
