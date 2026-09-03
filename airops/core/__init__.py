"""Pure algorithms. No I/O, no database, no network, no clock.

Everything here takes data and returns data, so it is unit-testable in
milliseconds and explainable without reference to any infrastructure.

The boundary is enforced mechanically by the import-linter contract in
pyproject.toml: this package may not import airops.storage, airops.adapters,
airops.cli, clickhouse_connect or httpx. Day 2 fills it with geodesy, identity
and trajectory code.
"""
