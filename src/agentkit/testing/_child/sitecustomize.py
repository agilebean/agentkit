"""Install the host guard inside a child Python.

The parent pytest puts this directory on `PYTHONPATH` and passes the allowed
roots and a log in `AGENTKIT_HOSTGUARD_ROOTS` and `AGENTKIT_HOSTGUARD_LOG`.
Python imports `sitecustomize` at startup, before the child's own code runs, so
an open or a program the child reaches is recorded with the parent's test id.
A test that passes its own `env=` without those variables starts a child this
file never sees.
"""
import sys
from pathlib import Path

try:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from agentkit.testing._hook import install_from_env

    install_from_env()
except Exception:
    # A child must always start; a guard failure here would be a fake test
    # failure, and the parent's own reads still cover this test.
    pass
