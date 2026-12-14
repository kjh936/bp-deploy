# 리드가 0단계에서 실제 경로에 맞게 다듬는다.
PY ?= python3
ROLE ?=

.PHONY: test-python test-py39 lint molecule check

test-python:
	$(PY) -m pytest -q tests/python

test-py39:
	uv run --python 3.9 --with pytest --with pyyaml --with jinja2 --with cryptography -- python -m pytest -q tests/python --ignore=tests/python/manager

lint:
	ruff check bpdeploy manager tests
	yamllint -s ansible catalog examples
	cd ansible && ansible-lint --profile production

molecule:
	@test -n "$(ROLE)" || (echo "ROLE=<role 이름>을 지정하세요" && exit 1)
	cd ansible/roles/$(ROLE) && molecule test

check: test-python test-py39 lint
