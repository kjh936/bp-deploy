# bp-deploy checks. Run `make check` before marking any task done (CLAUDE.md).
# Tools (dev machine, WSL Ubuntu 24.04): python3, pytest, PyYAML, Jinja2, cryptography,
# ruff, yamllint, ansible-core, ansible-lint, uv (for the Python 3.9 run), molecule (per role).
PY ?= python3
ROLE ?=

PY_SRC := bpdeploy manager tests tools ansible/callback_plugins bin/bp-validate bin/bp-image-build bin/bp-image-seal bin/bp-firstboot bin/bp-cluster-join bin/bp-status bin/bp-deploy client/bp-deploy-client
YAML_SRC := ansible catalog examples tests/lint
PY39_DEPS := --with pytest --with pyyaml --with jinja2 --with cryptography

.PHONY: help test-python test-py39 lint lint-python lint-yaml lint-ansible molecule check

help:
	@echo "make test-python | test-py39 | lint | molecule ROLE=<role> | check"

test-python:
	$(PY) -m pytest -q tests/python

# VM-side code (bpdeploy) must stay Python 3.9 compatible. manager/ is 3.11 only, so it is skipped.
test-py39:
	uv run --no-project --python 3.9 $(PY39_DEPS) -- python -m pytest -q tests/python --ignore=tests/python/manager

lint: lint-python lint-yaml lint-ansible

lint-python:
	ruff check $(PY_SRC)

lint-yaml:
	yamllint -s -c tests/lint/yamllint.yml $(YAML_SRC)

lint-ansible:
	cd ansible && ansible-lint -c ../tests/lint/ansible-lint.yml

molecule:
	@test -n "$(ROLE)" || (echo "ROLE=<role 이름>을 지정하세요" && exit 1)
	cd ansible/roles/$(ROLE) && molecule test --all

check: test-python test-py39 lint
