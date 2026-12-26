import os
import subprocess
import sys
import unittest


class ApplicationLoggingTests(unittest.TestCase):
    def test_application_info_logs_respect_log_level_with_uvicorn(self):
        script = """
import logging
import logging.config
import os
import uvicorn.config
logging.config.dictConfig(uvicorn.config.LOGGING_CONFIG)
if os.environ["PRECONFIGURED_ROOT"] == "1":
    logging.basicConfig(format="%(levelname)s: %(name)s: %(message)s")
    handler = logging.getLogger().handlers[0]
import app
if os.environ["PRECONFIGURED_ROOT"] == "1":
    assert handler in logging.getLogger().handlers
logging.getLogger("autoposter").info("Starting optimization for poster %s", 136)
"""
        for level, visible, preconfigured in (
            ("info", True, False),
            ("warning", False, False),
            ("info", True, True),
            ("warning", False, True),
        ):
            with self.subTest(level=level, preconfigured=preconfigured):
                result = subprocess.run(
                    [sys.executable, "-c", script],
                    env={
                        **os.environ,
                        "LOG_LEVEL": level,
                        "PRECONFIGURED_ROOT": "1" if preconfigured else "0",
                    },
                    capture_output=True,
                    text=True,
                    check=True,
                )
                self.assertEqual("Starting optimization for poster 136" in result.stderr, visible)
                if visible:
                    self.assertRegex(
                        result.stderr,
                        r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} INFO: autoposter: "
                        r"Starting optimization for poster 136",
                    )


if __name__ == "__main__":
    unittest.main()
