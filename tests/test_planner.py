import os
import tempfile
import unittest
from unittest.mock import patch

from brain.memory import Memory
from brain.planner import Planner, load_env_file


class PlannerFallbackTests(unittest.TestCase):
    def test_missing_gemini_key_uses_fallback_response(self):
        with tempfile.NamedTemporaryFile(delete=False) as handle:
            path = handle.name

        try:
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("GEMINI_API_KEY", None)
                with patch("brain.planner.load_env_file", return_value={}):
                    planner = Planner(Memory(path=path))

            self.assertIsNone(planner.client)
            self.assertTrue(planner.uses_fallback)
            # Scripted intents still work offline...
            self.assertIn("hello", planner.respond("hello").lower())
            # ...and anything else gets an honest offline notice.
            reply = planner.respond("what is the capital of France?")
            self.assertIn("gemini_api_key", reply.lower())
            self.assertEqual(planner.last_route["source"], "offline")
        finally:
            if os.path.exists(path):
                os.remove(path)

    def test_load_env_file_populates_api_key(self):
        with tempfile.NamedTemporaryFile("w", delete=False, suffix=".env") as handle:
            handle.write("GEMINI_API_KEY=test-key\n")
            path = handle.name

        try:
            os.environ.pop("GEMINI_API_KEY", None)
            loaded = load_env_file(path)
            self.assertEqual(loaded["GEMINI_API_KEY"], "test-key")
            self.assertEqual(os.environ["GEMINI_API_KEY"], "test-key")
        finally:
            if os.path.exists(path):
                os.remove(path)
            os.environ.pop("GEMINI_API_KEY", None)


if __name__ == "__main__":
    unittest.main()
