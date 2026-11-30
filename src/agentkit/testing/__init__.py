"""Test-time helpers shared across the repositories that run CI.

`hostguard` is the pytest plugin that fails a test which reaches a file or a
program the Ubuntu runner does not have. A repository loads it with
`pytest_plugins = ["agentkit.testing.hostguard"]` in its `tests/conftest.py`.
"""
