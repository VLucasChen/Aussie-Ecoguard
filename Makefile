# Common tasks. None of them needs a cloud account: AWS is mocked and Cognito tokens are signed locally.
PYTHON ?= python3
VENV   := .venv
BIN    := $(VENV)/bin

.PHONY: help install test lint web clean
help:
	@echo "make install  create .venv with the development dependencies"
	@echo "make test     run the unit tests (about 330)"
	@echo "make lint     ruff on the Python code, cfn-lint on the CloudFormation template"
	@echo "make web      type-check and build the web UI"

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

web:
	cd web && npm ci && npx tsc --noEmit && npm run build

clean:
	rm -rf $(VENV) web/node_modules web/dist .pytest_cache .ruff_cache
