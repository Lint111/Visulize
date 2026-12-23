"""Keep the test suite away from real job data.

Importing visulize.server marks interrupted jobs in its data directory as failed and
writes a PID file there, so the directory must be set before any test imports it.
"""

import os
import tempfile

os.environ["VISULIZE_DATA_DIR"] = tempfile.mkdtemp(prefix="visulize-tests-")
