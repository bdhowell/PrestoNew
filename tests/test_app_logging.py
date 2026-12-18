import os
import subprocess
import sys
import unittest


class ApplicationLoggingTests(unittest.TestCase):
    def test_application_info_logs_respect_log_level_with_uvicorn(self):
        script = """
import logging
import logging.config
import uvicorn.config
logging.config.dictConfig(uvicorn.config.LOGGING_CONFIG)
import app
logging.getLogger("routers.content").info("Starting optimization for poster %s", 136)
"""
        for level, visible in (("info", True), ("warning", False)):
            with self.subTest(level=level):
                result = subprocess.run(
                    [sys.executable, "-c", script],
                    env={**os.environ, "LOG_LEVEL": level},
                    capture_output=True,
                    text=True,
                    check=True,
                )
                self.assertEqual("Starting optimization for poster 136" in result.stderr, visible)


if __name__ == "__main__":
    unittest.main()
