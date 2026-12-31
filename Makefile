.PHONY: help
help: ## Show this help.
	@uv run python -c "import re; \
	[[print(f'\033[36m{m[0]:<20}\033[0m {m[1]}') for m in re.findall(r'^([a-zA-Z_-]+):.*?## (.*)$$', open(makefile).read(), re.M)] for makefile in ('$(MAKEFILE_LIST)').strip().split()]"

.PHONY: install
install: ## Create the project's virtual environment.
	@echo "🚀 Creating virtual environment"
	# --all-packages, since a bare `uv sync` would install only this
	# package and uninstall the hub backend's dependencies from the
	# workspace's single shared .venv
	@uv sync --all-packages

.PHONY: dev
dev: ## Start up the hub containers for development.
	@$(MAKE) -C hub dev

.PHONY: dev-reset-user
dev-reset-user: ## Reset the hub development user's data.
	@$(MAKE) -C hub dev-reset-user

.PHONY: frontend-client
frontend-client: ## Regenerate the hub frontend's API client.
	@$(MAKE) -C hub/frontend client

.PHONY: format
format: ## Automatically format files and regenerate what's generated.
	@echo "🚀 Linting code with pre-commit"
	@uv run pre-commit run -a

# Collect data once a day; update-data.yml runs them, so a pull request
# doesn't carry their results
DATA_STAGES := find-calkit-projects find-calkit-papers traction \
	github-engagement pypi-downloads

# The examples run-pipeline.yml runs, as its EXAMPLES lists them
EXAMPLES := latex-word markdown markdown-python myst powerpoint quarto subprojects

# The examples the branch could make stale, chosen as run-pipeline.yml
# does: all of them if it changes Calkit itself, apart from its tests,
# or how they're run, and otherwise those whose own files it changes
PR_EXAMPLES = files="$$(git diff --name-only "$$(git merge-base HEAD origin/main)")"; \
	shared='^(pyproject\.toml|uv\.lock|actions/run/|\.github/workflows/run-pipeline\.yml)'; \
	if echo "$$files" | grep -qE "$$shared" \
		|| echo "$$files" | grep -E '^calkit/' | grep -qvE '^calkit/tests/'; \
	then examples="$(EXAMPLES)"; \
	else examples="$$(echo "$$files" \
		| sed -n 's|^examples/\([^/]*\)/.*|\1|p' | sort -u)"; \
	fi; \
	examples="$$(for e in $$examples; do \
		case " $(EXAMPLES) " in (*" $$e "*) echo $$e ;; esac; done)"

.PHONY: pr
pr: ## Get a pull request ready to pass: format, and run the pipelines.
	@# Check the examples' apps first, so all that's missing shows at once,
	@# or with INSTALL=1, install it without asking
	@git fetch -q origin main || true
	@$(PR_EXAMPLES); failed=; \
		for example in $$examples; do \
			echo "🚀 Checking requirements of examples/$$example"; \
			(cd examples/$$example \
				&& uv run --project "$(CURDIR)" calkit check requirements \
					$(if $(INSTALL),--install)) \
				|| failed="$$failed $$example"; \
		done; \
		[ -z "$$failed" ] \
			|| (echo "Missing requirements for examples:$$failed" && exit 1)
	@echo "🚀 Formatting, then checking it's done"
	@uv run pre-commit run -a > /dev/null || uv run pre-commit run -a
	@echo "🚀 Pulling the pipeline's outputs, so only what changed reruns"
	@uv run calkit dvc pull || true
	@echo "🚀 Running the pipeline"
	@uv run calkit run $(addprefix --skip ,$(DATA_STAGES))
	@echo "🚀 Pushing the pipeline's outputs"
	@uv run calkit dvc push
	@echo "🚀 Checking the run left nothing to format or rerun"
	@files="$$(git diff --name-only)"; \
		[ -z "$$files" ] || uv run pre-commit run --files $$files
	@uv run calkit status --json | uv run python -c \
		"import json, sys; p = json.load(sys.stdin)['pipeline']; \
		sys.exit(bool(set(p['stale_stage_names']) - set(sys.argv[1:])))" \
		$(DATA_STAGES) \
		|| (echo "The pipeline is stale; see 'calkit status'" && exit 1)
	@$(PR_EXAMPLES); \
		for example in $$examples; do \
			echo "🚀 Running examples/$$example"; \
			(cd examples/$$example \
				&& (uv run --project "$(CURDIR)" calkit dvc pull || true) \
				&& uv run --project "$(CURDIR)" calkit run \
				&& uv run --project "$(CURDIR)" calkit push --no-git --no-docker) \
				|| exit 1; \
		done

.PHONY: check
check: format ## Run code quality tools.
	@echo "🚀 Checking lock file consistency with 'pyproject.toml'"
	@uv lock --locked
	@echo "🚀 Static type checking with mypy"
	@uv run --all-packages mypy
	@echo "🚀 Checking for obsolete dependencies with deptry"
	@uv run deptry .

.PHONY: test
test: ## Test the code with pytest.
	@echo "🚀 Testing code with pytest"
	@uv run pytest

.PHONY: test-cov
test-cov: ## Test the code coverage with pytest.
	@echo "🚀 Testing code coverage with pytest"
	@uv run pytest --cov --cov-config=pyproject.toml

.PHONY: test-docs
test-docs: sync-docs ## Test if documentation can be built without warnings or errors.
	@uvx zensical@0.1.7 build --strict

.PHONY: schema
schema: ## Generate the published JSON schemas for calkit.yaml and kits.
	@echo "🚀 Generating calkit.yaml JSON schema"
	@uv run calkit describe schema -o docs/schemas/calkit.json
	@cp docs/schemas/calkit.json vscode-ext/schemas/calkit.json
	@uv run calkit describe schema --kit -o docs/schemas/calkit-kit.json

.PHONY: sync-docs
sync-docs: schema ## Sync documentation content from docs/*.md into README.md and the hub.
	@echo "🚀 Generating docs references"
	@uv run python scripts/generate-docs-references.py
	@echo "🚀 Syncing documentation"
	@uv run calkit update markdown README.md hub/frontend/src/content/privacy.md

.PHONY: unreleased
unreleased: ## List each product's commits since its last release.
	@uv run python scripts/list-changes.py

.PHONY: sync-resources
sync-resources: ## Regenerate the dev container spec from the VS Code config.
	@echo "🚀 Syncing project resources"
	@uv run python scripts/sync-resources.py

.PHONY: devcontainer-image
devcontainer-image: ## Build the dev container image and smoke test it.
	@echo "🚀 Building the dev container image"
	@docker build -t calkit/devcontainer:dev calkit/resources/devcontainer
	@echo "🚀 Smoke testing the dev container image"
	@docker run --rm calkit/devcontainer:dev bash -c \
		"calkit --version && uv --version && pixi --version && conda --version"
	@docker run --rm --user vscode calkit/devcontainer:dev bash -lc \
		"calkit --version && dvc --version && conda --version"

.PHONY: docs
docs: sync-docs ## Build and serve the documentation.
	@uvx zensical@0.1.7 serve

.PHONY: import-profile
import-profile: ## Profile the import time of the CLI.
	uv run python -X importtime -m calkit --help 2> import.log && uvx tuna import.log

.PHONY: jlab-dev
jlab-dev: ## Develop the JupyterLab extension.
	cd jupyterlab-ext && uv run jlpm run watch

.PHONY: jlab
jlab: ## Build the JupyterLab extension.
	cd jupyterlab-ext && uv run jlpm run build:prod

.PHONY: test-jlab
test-jlab: ## Run JupyterLab extension unit tests with Jest.
	@echo "🚀 Running JupyterLab extension unit tests"
	@cd jupyterlab-ext && uv run jlpm test

.PHONY: test-jlab-ui
test-jlab-ui: ## Run the JupyterLab UI integration tests.
	@echo "🚀 Running JupyterLab UI tests with Playwright"
	@cd jupyterlab-ext && uv run jlpm run build:prod
	@uv run --directory=jupyterlab-ext/ui-tests jlpm install
	@uv run --directory=jupyterlab-ext/ui-tests jlpm playwright install
	@uv run --directory=jupyterlab-ext/ui-tests jlpm playwright test -u --reporter=list

.PHONY: browser-ext
browser-ext: ## Build and package the browser extension for Chrome and Firefox.
	@echo "🚀 Building the browser extension"
	@cd browser-ext && npm ci --no-audit --no-fund && npm run build
	@echo "📦 Packaging the browser extension ZIP"
	@mkdir -p browser-ext/zip
# Packaged from a staged copy, never from dist: dist is what gets loaded
# unpacked for development, and the published manifest drops the local
# hub's host permission, which development needs.
	@rm -rf browser-ext/zip/stage
	@mkdir -p browser-ext/zip/stage
	@cp -R browser-ext/dist/. browser-ext/zip/stage/
	@cd browser-ext && node scripts/package-manifest.mjs zip/stage/manifest.json
# Source maps are useful loading unpacked, but only bloat a store upload, so
# they stay in dist and are excluded from the archive.
# zip adds to an existing archive rather than replacing it, so a rebuild at
# the same commit would otherwise keep files the build no longer produces.
# $$ escapes the shell's expansion from Make's own.
	@rm -f "browser-ext/zip/calkit-browser-ext.zip"
	@cd browser-ext/zip/stage && zip -qr \
		"../calkit-browser-ext.zip" . \
		-x '.*' '*/.*' '*.map'
	@rm -rf browser-ext/zip/stage
# Firefox Add-ons reviews bundled code against its source, which includes
# the files it imports from the VS Code extension and the hub's frontend.
	@git archive --format=zip -o browser-ext/zip/calkit-browser-ext-source.zip \
		HEAD browser-ext vscode-ext/src/latex hub/frontend/src/lib

.PHONY: browser-ext-dev
browser-ext-dev: ## Rebuild the browser extension on every change.
	@echo "🚀 Watching the browser extension"
# Rebuilds on save. Chrome still needs the extension reloaded, since it
# reads a content script from disk when a page loads. Vite doesn't type
# check, so run 'cd browser-ext && npm run check' alongside this.
	@cd browser-ext && npm ci && npm run dev

.PHONY: browser-ext-clean-zips
browser-ext-clean-zips: ## Delete all built browser extension ZIPs.
	@rm -rf browser-ext/zip

.PHONY: assistant
assistant: ## Run the desktop assistant locally for development.
	@cd assistant && uv run main.py

.PHONY: test-assistant
test-assistant: ## Run the desktop assistant's offscreen smoke tests.
	@cd assistant && QT_QPA_PLATFORM=offscreen uv run pytest
