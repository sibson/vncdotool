#!/usr/bin/make -f
.DEFAULT: help

ifeq ($(shell command -v uv 2>/dev/null),)
$(error uv is required. Install it with `brew install uv`, `winget install astral-sh.uv`, or https://astral.sh/uv/install.sh)
endif

.PHONY: help
help:
	@echo "test:		run unit tests"
	@echo "functional-test:	run functional tests"
	@echo "typecheck:	run mypy over vncdotool and tests"
	@echo "servers-up:	start the docker VNC test servers"
	@echo "servers-down:	stop the docker VNC test servers"
	@echo "test-servers:	smoke test the docker VNC test server fleet"
	@echo "test-os-server:	run functional tests against this OS's VNC server"
	@echo "test-api:	run the in-process vncdotool.api lifecycle suite"
	@echo "screenshots:	screenshot each running VNC test server into a gallery"
	@echo "goldens:	capture decoder golden fixtures from the fleet"
	@echo "scenes:		regenerate the committed scene PNGs from tests/goldens/scenes.py"
	@echo "bench:		time a decoder against a committed golden fixture"
	@echo "bench-record:	time it and append the run to the tracked bench.jsonl"
	@echo "bench-report:	tabulate bench.jsonl, or diff two runs' call counts"
	@echo "eval:		run agents against the eval desktop (EVAL_ARGS=--help); costs money"
	@echo "eval-record:	run the eval twice over and append it to evals/history.jsonl"
	@echo "eval-report:	compare recorded eval runs across commits (ARGS=--by-task)"
	@echo "eval-results:	regenerate the evals/RESULTS.md scoreboard from evals/history.jsonl"
	@echo "coverage:	run both suites under coverage and report"
	@echo "docs:		build documentation"
	@echo "prose-lint:	check docs, README, ARCHITECTURE and specs with vale"
	@echo "changes-preview:	show the unreleased CHANGELOG section with changes.d/ folded in"
	@echo "release:	tag and push current version to trigger PyPI release"

VERSION := $(shell uv version --bump stable --dry-run --short --no-sync 2>/dev/null)
NEXT_VERSION := $(shell uv version --bump patch --bump dev=0 --dry-run --short --no-sync 2>/dev/null)

ASSEMBLE_CHANGES = awk ' \
	FILENAME != "CHANGELOG.md" { \
		if (NF == 0) next; \
		sub(/^[ \t]+/, ""); sub(/[ \t]+$$/, ""); \
		if (FILENAME != cur) { if (cur != "") buf = buf "\n"; cur = FILENAME; sub(/^- /, ""); buf = buf "- " $$0 } \
		else buf = buf " " $$0; \
		next \
	} \
	{ print } \
	FNR == 1 && buf != "" { print buf } \
	' $$(ls changes.d/*.txt 2>/dev/null | sort) CHANGELOG.md

.PHONY: changes-preview
changes-preview:
	@$(ASSEMBLE_CHANGES) | awk 'NR > 1 && /^## / { exit } { print }'

.PHONY: release
release: test-unit
	@echo "Releasing $(VERSION)"
	grep -Eq '^## [^ ]+ \(UNRELEASED\)$$' CHANGELOG.md
	uv version --bump stable --no-sync
	$(ASSEMBLE_CHANGES) > CHANGELOG.md.new
	mv CHANGELOG.md.new CHANGELOG.md
	git rm -q --ignore-unmatch 'changes.d/*.txt'
	sd '^## \S+ \(UNRELEASED\)$$' "## $(VERSION) ($(shell date +%Y-%m-%d))" CHANGELOG.md
	printf 'vncdotool ($(VERSION)-1) unstable; urgency=low\n\n  * New upstream release.\n\n -- Marc Sibson <sibson+vncdotool@gmail.com>  $(shell date "+%a, %d %b %Y %H:%M:%S %z")\n\n' | cat - debian/changelog > debian/changelog.tmp
	mv debian/changelog.tmp debian/changelog
	sd '^## Unreleased$$' "## $(VERSION)" docs/upgrading.md
	git add pyproject.toml uv.lock CHANGELOG.md debian/changelog docs/upgrading.md
	git commit -m "Release $(VERSION)"
	git tag v$(VERSION)
	git push origin main v$(VERSION)
	uv version --bump patch --bump dev=0 --no-sync
	printf '## $(NEXT_VERSION) (UNRELEASED)\n\n' | cat - CHANGELOG.md > CHANGELOG.md.tmp && mv CHANGELOG.md.tmp CHANGELOG.md
	git add pyproject.toml uv.lock CHANGELOG.md
	git commit -m "Bump version to $(NEXT_VERSION)"
	git push origin main

.PHONY: docs
docs:
	uv run --locked --extra docs mkdocs build --strict

.PHONY: test testall test-unit
test: test-unit
testall: test-unit functional-test
test-unit:
	uv run python -m unittest discover tests/unit

.PHONY: bench
bench:
	uv run python -m tests.goldens.benchmark $(ARGS)

.PHONY: bench-record
bench-record:
	uv run python -m tests.goldens.benchmark --record $(ARGS)

.PHONY: bench-report
bench-report:
	uv run python -m tests.goldens.report $(ARGS)

.PHONY: functional-test
functional-test:
	uv run python -m unittest discover -s tests/functional -t .

.PHONY: typecheck
typecheck:
	uv run mypy vncdotool tests

.PHONY: prose-lint
prose-lint:
	vale sync
	uv run vale docs/*.md README.md ARCHITECTURE.md specs/*.md

include tests/servers/servers.mk

.PHONY: eval
eval:
	FLEET_TAG=$(FLEET_TAG) $(DOCKER_COMPOSE) -f $(SERVERS_COMPOSE) --profile eval up -d --build --wait desktop
	uv run python evals/run.py $(EVAL_ARGS)

.PHONY: eval-record
eval-record:
	$(MAKE) eval EVAL_ARGS="--record --repeat 2 $(EVAL_ARGS)"

.PHONY: eval-report
eval-report:
	uv run python evals/report.py $(ARGS)

.PHONY: eval-results
eval-results:
	uv run python evals/report.py --markdown >| evals/RESULTS.md

.PHONY: coverage coverage-unit coverage-func coverage-report
coverage: coverage-unit coverage-func coverage-report

coverage-unit:
	uv run coverage run --parallel-mode -m unittest discover tests/unit

coverage-func:
	uv run coverage run --parallel-mode -m unittest discover -s tests/functional -t .

coverage-report:
	uv run coverage combine
	uv run coverage report
	uv run coverage html
	@echo "open htmlcov/index.html"
