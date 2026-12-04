# Security Policy

paper-trader-mcp is a simulation-only MCP server: it never sends live or
broker-paper orders. Security-sensitive behavior includes handling of Alpaca
market-data credentials, the guarantee that no order is ever submitted, input
validation and idempotency of tool calls, and the local SQLite trade database.

## Supported Versions

There are no versioned releases yet. Security fixes target the `main` branch.

## Reporting a Vulnerability

Please report vulnerabilities privately through GitHub's
[private vulnerability reporting](https://github.com/emile-fortier/paper-trader-mcp/security/advisories/new)
rather than in a public issue.

Do not include API keys, secrets, or trade databases in reports.
