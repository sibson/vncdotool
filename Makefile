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
	@echo "release-preview:	show the CHANGELOG entries the next release will write"
	@echo "release:	open the release PR (BUMP=minor or BUMP=major for a larger release)"
	@echo "release-tag:	tag the merged release, which publishes it, then run release-dev"
	@echo "release-dev:	open the PR that returns main to a .dev0 version"

BUMP ?= stable
UV_VERSION = uv version --no-sync
VERSION := $(shell $(UV_VERSION) --bump $(BUMP) --dry-run --short 2>/dev/null)

RELEASE_NOTES = awk ' \
	NF == 0 { next } \
	{ sub(/^[ \t]+/, ""); sub(/[ \t]+$$/, "") } \
	FILENAME != cur { if (cur != "") print buf; cur = FILENAME; sub(/^- /, ""); buf = "- " $$0; next } \
	{ buf = buf " " $$0 } \
	END { if (cur != "") print buf } \
	' changes.d/*.txt

.PHONY: release-preview
release-preview:
	@$(RELEASE_NOTES)

.PHONY: release-check
release-check:
	test -n "$(VERSION)"
	test "$$(git rev-parse --abbrev-ref HEAD)" = "main"
	test -z "$$(git status --porcelain)"
	git fetch --tags origin
	test "$$(git rev-parse HEAD)" = "$$(git rev-parse origin/main)"
	test -n "$$($(RELEASE_NOTES))"

.PHONY: release
release: release-check
	git switch -c release/v$(VERSION)
	$(UV_VERSION) --bump $(BUMP)
	{ echo '## $(VERSION) ($(shell date +%Y-%m-%d))'; $(RELEASE_NOTES); echo; cat CHANGELOG.md; } > CHANGELOG.md.new
	mv CHANGELOG.md.new CHANGELOG.md
	printf 'vncdotool ($(VERSION)-1) unstable; urgency=low\n\n  * New upstream release.\n\n -- Marc Sibson <sibson+vncdotool@gmail.com>  $(shell date "+%a, %d %b %Y %H:%M:%S %z")\n\n' | cat - debian/changelog > debian/changelog.tmp
	mv debian/changelog.tmp debian/changelog
	sd '^## Unreleased$$' "## $(VERSION)" docs/upgrading.md
	git rm -q 'changes.d/*.txt'
	git add pyproject.toml uv.lock CHANGELOG.md debian/changelog docs/upgrading.md
	git commit -m "Release $(VERSION)"
	git push -u origin release/v$(VERSION)
	gh pr create --base main --head release/v$(VERSION) --title "Release $(VERSION)" \
		--body "After this merges, run \`make release-tag\` to publish $(VERSION)."
	gh pr merge --auto --squash release/v$(VERSION)

.PHONY: release-tag
release-tag:
	test -z "$$(git status --porcelain)"
	git fetch --tags origin
	@sha=$$(git log -1 --format=%H -G'^version = ' origin/main -- pyproject.toml) && \
	version=$$(git show $$sha:pyproject.toml | awk -F'"' '/^version = / { print $$2; exit }') && \
	test -n "$$version" && \
	case "$$version" in *.dev*) \
		echo "main is at $$version; has the release PR merged?"; exit 1;; \
	esac && \
	if git rev-parse -q --verify "refs/tags/v$$version" >/dev/null; then \
		echo "v$$version is already tagged; run make release-dev if main still carries it"; exit 1; \
	fi && \
	echo "tagging $$sha as v$$version" && \
	git tag -a "v$$version" -m "Release $$version" $$sha && \
	git push origin "v$$version"
	$(MAKE) release-dev

.PHONY: release-dev
release-dev:
	test -z "$$(git status --porcelain)"
	git fetch origin
	git switch --detach origin/main
	! grep '^version = .*dev' pyproject.toml
	$(UV_VERSION) --bump patch --bump dev=0
	@version=$$($(UV_VERSION) --short) && \
	git switch -c "release/v$$version" && \
	git commit -m "Start $$version" pyproject.toml uv.lock && \
	git push -u origin "release/v$$version" && \
	gh pr create --base main --head "release/v$$version" --title "Start $$version" \
		--body "Returns main to a development version after a release." && \
	gh pr merge --auto --squash "release/v$$version"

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
