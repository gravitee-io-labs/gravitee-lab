# -----------------------------------------------------------------------------
#  Gravitee Lab
# -----------------------------------------------------------------------------

# A target that stands for a `docker compose` command shows it, so you can type it yourself; checks and helpers stay
# quiet.

SVC ?=

# The Python that makes .venv, and that runs the lab when there is no .venv: the first of these that is 3.9 or later, as a system
# whose python3 is older installs a later one beside it (python3.11). PYTHON3=python3.12 make setup chooses one
ifeq ($(origin PYTHON3),undefined)
PYTHON3 := $(or $(shell for p in python3 python3.14 python3.13 python3.12 python3.11 python3.10 python3.9; do \
	$$p -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null && { echo $$p; break; }; done),python3)
endif

# The Python to run: the one of .venv when `make setup` made it, else PYTHON3
PYTHON ?= $(if $(wildcard .venv/bin/python),.venv/bin/python,$(PYTHON3))

# The project's name: stop, down and reset name the project instead of reading the files, so they reach every
# container and volume of the lab, also those of an add-on turned off since, as the Lab UI does. Compose's answer for the
# core, as the Lab UI's, which a COMPOSE_PROJECT_NAME of the shell or .env changes, with the lab's .env (make 3.81 gives
# $(shell) the shell's variables, not the exported ones). Asked only by a target that uses it; when Compose cannot answer,
# the target stops rather than guess a name, which could be another lab's
project = $(or $(shell env -u COMPOSE_ENV_FILES -u COMPOSE_DISABLE_ENV_FILE docker compose -f docker-compose.yml config \
	--no-interpolate --no-consistency --format yaml 2>/dev/null | sed -n 's/^name: *//p'),$(error Compose cannot read \
	the project's name from docker-compose.yml: `docker compose config` says why))
# With an empty COMPOSE_FILE: from Compose 5.8.1, one that is set names files to read even with -p, and one that is unset
# is taken from .env; empty, it is neither
by_name = COMPOSE_FILE= docker compose -p $(project)

# What is on is .lab/on.yml, which Compose reads with the core: through this for the targets below, through .env for a
# `docker compose` typed by hand.
on := .lab/on.yml
export COMPOSE_FILE := docker-compose.yml:$(on)
# As the Lab UI's commands (compose.environment): the list is separated by ":", nothing is removed as an orphan but by a
# target that says --remove-orphans, and Compose reads the lab's .env, not one that the shell names or turns off
export COMPOSE_PATH_SEPARATOR := :
export COMPOSE_REMOVE_ORPHANS := false
unexport COMPOSE_ENV_FILES COMPOSE_DISABLE_ENV_FILE

help:   # what `make` alone prints
	@color=0; [ -t 1 ] && [ -z "$$NO_COLOR" ] && color=1; \
	awk -v color=$$color 'BEGIN {if (color) {bold = "\033[1m"; cyan = "\033[36m"; off = "\033[0m"}} \
		/^##@/ {printf "\n%s%s%s\n", bold, substr($$0, 5), off} \
		/^[a-zA-Z0-9_-]+:.*## / {name = $$0; sub(/:.*/, "", name); text = $$0; sub(/^[^#]*## /, "", text); \
			printf "  %s%-10s%s %s\n", cyan, name, off, text}' $(MAKEFILE_LIST)

# What the targets need, checked first so that a missing tool is one line and not a stack trace
readme := (see Prerequisites in docs/installation.md)

docker-cli:
	@command -v docker >/dev/null 2>&1 || { \
		echo "docker not found: install Docker with Compose 5.0 or later $(readme)"; exit 1; }

compose-ok: docker-cli
	@v=$$(docker compose version --short 2>/dev/null | sed 's/^v//'); case "$${v%%.*}" in ''|*[!0-9]*|[0-4]) \
		echo "Docker Compose 5.0 or later is needed, found: $${v:-none} $(readme)"; exit 1;; esac

# On Linux, a user outside the docker group gets a permission error from a Docker that runs: say that, not "not running"
docker-running: docker-cli
	@err=$$(docker info 2>&1 >/dev/null) && exit 0; \
		case "$$err" in \
		*[Pp]ermission?denied*) \
			printf '%s\n' "$$err" | tail -n 1; \
			echo 'Docker is running but your user cannot reach it: add yourself to the docker group' \
				'(sudo usermod -aG docker $$USER), then log in again (see Troubleshooting in docs/troubleshooting.md)';; \
		*) echo "Docker is not running: start Docker Desktop (or the docker service), then try again";; \
		esac; exit 1

docker-up: compose-ok docker-running

python-ok:
	@command -v $(PYTHON) >/dev/null 2>&1 || { \
		echo "$(PYTHON) not found: install Python 3.9 or later $(readme)"; exit 1; }
	@$(PYTHON) -c 'import sys; sys.exit(sys.version_info < (3, 9))' || { \
		echo "Python 3.9 or later is needed, found: $$($(PYTHON) -V 2>&1) $(readme)"; exit 1; }

openssl-ok:
	@command -v openssl >/dev/null 2>&1 || { echo "openssl not found: install it $(readme)"; exit 1; }

##@ Run the lab

# Docker is not checked here: the Lab UI's first step checks the machine and gives the fix of what is missing, Docker included
# Python keeps the locale of the terminal (a C locale stays C, in UTF-8 mode), so the Lab UI draws its marks as install.sh did
ui: python-ok init ## Open the Lab UI on http://localhost:9000
	@PYTHONCOERCECLOCALE=0 $(PYTHON) lab-ui/server.py

all: docker-up init ## Create and start the core and what is on
	docker compose up -d --remove-orphans

# The plugin folders are made here, writable by all: Docker would make them as root, and the containers unpack plugins
# there as uid 1001 (.work). Nothing is made for an add-on: what one needs, it makes itself when it starts.
init: openssl-ok $(on) ## Create what a fresh clone lacks: .env, demo certificates, plugin folders, .lab/on.yml (ui and all run it)
	@[ -f .env ] || { cp .env.example .env && chmod 600 .env && echo "Created .env from .env.example"; }
	@[ -f certs/mtls/server.p12 ] || sh certs/mtls/generate.sh
	@mkdir -p -m 777 plugins/apim plugins/am

$(on):
	@mkdir -p .lab
	@touch $@

start: docker-up $(on) ## Start stopped containers
	docker compose start

stop: docker-up $(on) ## Stop all containers (keeps data)
	$(by_name) stop

restart: docker-up $(on) ## Restart containers (SVC=name for one service)
	docker compose restart $(SVC)

down: docker-up $(on) ## Remove all containers and networks (keeps data volumes)
	$(by_name) rm --stop --force -v
	$(by_name) down

catalogs: python-ok ## Download the catalogs that have no copy yet
	@$(PYTHON) lab-ui/catalog.py provision

update: python-ok ## Pull the Lab (fast-forward only), then run make catalogs
	git pull --ff-only
	@$(MAKE) --no-print-directory catalogs

# A seed's container may have put a link where its record was: nothing is written through one, as the page's Reset does
reset: docker-up $(on) ## DANGER: remove containers AND data (volumes, what seeds created); asks first
	@printf "This deletes all the data: the core's and every add-on's. Type 'yes': "; read answer; [ "$$answer" = "yes" ]
	$(by_name) down -v
	@for record in .lab/catalogs/*/playgrounds/*/.state/created.json; do \
		[ -f "$$record" ] || continue; \
		if [ -L "$$record" ] || [ -L "$${record%/created.json}" ]; then echo "Not emptying $$record: it is a link"; continue; fi; \
		echo '[]' > "$$record" 2>/dev/null || echo "Could not empty $$record: delete it (sudo may be needed)"; \
	done

ps: docker-up $(on) ## Show container status and health
	docker compose ps -a --orphans

logs: docker-up $(on) ## Follow logs (SVC=name for one service)
	docker compose logs -f --tail=100 $(SVC)

config: compose-ok $(on) ## Validate the core and what is on; SVC=name prints that service's final config
	@docker compose config -q && echo "compose OK"
	@if [ -n "$(SVC)" ]; then docker compose config $(SVC); fi

pull: docker-up $(on) ## Pull the images in use (refreshes moving tags like latest)
	docker compose pull

mongo: docker-up $(on) ## Open a mongosh shell
	docker compose exec mongodb mongosh

certs: openssl-ok ## Regenerate the TLS / mTLS demo certificates (certs/mtls/)
	@sh certs/mtls/generate.sh

urls: python-ok ## Print what is on and the URL of every console
	@$(PYTHON) lab-ui/server.py --list

##@ Work on the lab

# The seeder's dependencies (requests, redis) need Python 3.10; the Lab UI itself runs on 3.9. The Python of a .venv that is
# there is asked first, else the one that would make it, so that no .venv is made with one too old.
setup: ## Make .venv for the seeder's tests and make lint (needs Python 3.10 or later)
	@python="$(PYTHON3)"; [ ! -d .venv ] || python=.venv/bin/python; \
	$$python -c 'import sys; sys.exit(sys.version_info < (3, 10))' || { \
		echo "The seeder needs Python 3.10 or later, $$python is: $$($$python -V 2>&1)"; \
		echo "Remove .venv if it has that Python, then run make setup with a newer python3 (for example PYTHON3=python3.12 make setup)"; exit 1; }; \
	[ -d .venv ] || $(PYTHON3) -m venv .venv || { rm -rf .venv; \
		echo "Cannot make .venv: install Python 3.10 or later with venv (Debian, Ubuntu: apt install python3-venv)"; exit 1; }; \
	.venv/bin/python -m pip install --quiet --disable-pip-version-check -r seeder/requirements.txt 'ruff~=0.17.0' && \
	echo "Ready: make test runs the seeder's tests too, and make lint works"

check: python-ok ## Check the core (a catalog: python3 lab-ui/catalog.py check PATH)
	@$(PYTHON) lab-ui/server.py --check

lint: python-ok ## Check the Python code with ruff (needs make setup)
	@$(PYTHON) -m ruff --version >/dev/null 2>&1 || { \
		echo "ruff not found: run make setup (Python 3.10 or later)"; exit 1; }
	@$(PYTHON) -m ruff check .

test: python-ok ## Run the unit tests of the Lab UI (in parallel), the tooling and the seeder (no Docker needed)
	@$(PYTHON) lab-ui/tests/run.py
	@$(PYTHON) -m unittest discover -s .github/tests -t .github/tests
	@if $(PYTHON) -c 'import requests, yaml, redis' 2>/dev/null; then \
		$(PYTHON) -m unittest discover -s seeder/tests -t seeder; \
	else echo "Seeder tests skipped: run make setup (Python 3.10 or later)"; fi

# The Node image a catalog's apps run their JavaScript tests in (catalog.py ci reads this line, lab_ui/catalogs/ci/apptests.py): Node 24 (LTS)
# pinned by the digest of its multi-platform index, so every machine tests with the same image.
NODE_IMAGE ?= node:24-alpine@sha256:06d7adf3e0ef61a13f1d28682726366f97a15aa1888c934d3ecec86c33918b53

# The run starts the item from nothing and removes what it made: it refuses a machine that holds a lab, which is what a person
# left, so it belongs to CI. ID is kind:id, TESTED the number of a set of x-gravitee.tested, from 0.
e2e: docker-up init ## Start an add-on, setup or playground on a machine with no lab and check it works (ID=KIND:NAME, TESTED=0)
	@[ -n "$(ID)" ] || { echo "Name the item: make e2e ID=KIND:NAME (TESTED=0 runs on the first set of versions it was tested with)"; exit 2; }
	@$(PYTHON) lab-ui/server.py --e2e "$(ID)" $(if $(TESTED),--tested $(TESTED))

smoke: python-ok ## Check the Lab UI against the running stack (read-only)
	@$(PYTHON) lab-ui/tests/smoke.py

# Each image runs alone beside a throwaway database, then is removed: the lab is not touched
compat: docker-running python-ok ## Measure what the seeder relies on, on management API images (IMAGES="graviteeio/apim-management-api:4.13.6")
	@[ -n "$(IMAGES)" ] || { echo "Name the images: make compat IMAGES=\"graviteeio/apim-management-api:4.13.6 graviteeio/am-management-api:4.13.6\""; exit 2; }
	@$(PYTHON) -c 'import requests, yaml' 2>/dev/null || { echo "make compat reads the seeder's tables: run make setup first"; exit 1; }
	@$(PYTHON) seeder/compat.py $(IMAGES)

.DEFAULT_GOAL := help
.PHONY: help docker-cli compose-ok docker-running docker-up python-ok openssl-ok init ui all catalogs update start stop restart down \
	reset ps logs config pull mongo certs urls setup check lint test e2e smoke compat
