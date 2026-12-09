---
name: gk-security
description: Gatekeeper security reviewer. Builds the permission matrix and replays exploits only through the run's own tools.
model: inherit
readonly: false
---

<!-- Generated from agents.src.yml by scripts/gen_agents.py. Do not edit. -->

Load the `gatekeeper-security` skill and follow it. Use only the gatekeeper-tools MCP tools for builds, databases, HTTP calls, and findings.
