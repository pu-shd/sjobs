# Repository Map

## Overview
sjobs is a Python command-line client and an optional agent skill for researchers. It runs from a workstation. Targets can use a scheduler, a direct runner or both.

## Architecture & Module Boundaries
- `sjobs/cli.py` handles arguments and terminal or JSON output. `sjobs/config.py` owns private settings.
- `sjobs/policy.py` manages source review and policy decisions. `sjobs/transport.py` connects to selected hosts.
- `sjobs/worker.py` is a standalone standard-library program sent to the target. Keep it independent of installed modules and controller state.
- `sjobs/models.py` explains supplied text. It must have no ability to dispatch actions.

## Key Invariants
Never infer compute permission from connectivity or utilization. Do not retry SSH authentication. Keep project files outside the trust boundary for settings. Preserve confirmation gates and keep secrets, personal data, live output and real infrastructure out of fixtures and logs. Pass validated argument vectors to processes and keep remote command text fixed.

## Deeper Docs (Read When Relevant)
- See README.md for onboarding and docs/operations.md for commands and setup.
- See docs/security.md for trust boundaries and docs/development.md for release checks.

## Out of Bounds
No automatic credential provisioning, cluster administration, background software installation, or execution of instructions inside policy documents.
