import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.run_local import load_settings


class ModelSettingsTest(unittest.TestCase):
    def test_load_provider_pair(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True):
            config = Path(tmp) / ".env"
            config.write_text("ADMIN_API_KEY=test\nLLM_API_KEY=sample\n"
                              "LLM_BASE_URL=https://example.org/v1\nUNUSED=value\n")
            load_settings(config)
            self.assertEqual(os.environ["LLM_API_KEY"], "sample")
            self.assertEqual(os.environ["LLM_BASE_URL"], "https://example.org/v1")
            self.assertNotIn("UNUSED", os.environ)

    def test_no_key_without_a_provider(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True):
            config = Path(tmp) / ".env"
            config.write_text("ADMIN_API_KEY=test\nLLM_API_KEY=sample\n")
            with self.assertRaises(SystemExit):
                load_settings(config)
            self.assertNotIn("LLM_API_KEY", os.environ)
