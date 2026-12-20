# Paper Trader MCP commands. Run `just` to list them.
# --locked fails on a stale uv.lock instead of updating it.
here := quote(source_directory())

# List all commands
default:
    @just --list

# Start the MCP server on stdio. The first run installs what it needs
run:
    @uv run --locked --project {{here}} paper-trader-mcp

# Run the unit and MCP protocol tests. No credentials or network
unit-test *options:
    @cd {{here}} && PYTHONPATH=src uv run --locked python -m unittest discover -s tests {{options}}

# Byte-compile and test all Python code, like CI
check-code: unit-test
    @cd {{here}} && uv run --locked python -m compileall -q src tests
