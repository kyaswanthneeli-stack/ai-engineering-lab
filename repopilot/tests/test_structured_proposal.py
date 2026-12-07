"""Check validated exact edits and redacted provider diagnostics."""
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from repopilot.planner import ProviderError, ProposalError, request_provider
from repopilot.structured_proposal import propose_ollama


class StructuredProposalTests(unittest.TestCase):
    def test_requires_unique_original_text_and_builds_diff(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "demo.py"
            source.write_text("def value():\n    return 1\n")
            data = {"summary": "Fix the value", "reproduction_test":
                    "import unittest\nfrom demo import value\nclass Check(unittest.TestCase):\n"
                    "    def test_value(self): self.assertEqual(value(), 2)\n",
                    "edits": [{"path": "demo.py", "old": "    return 1", "new": "    return 2"}]}

            def transport(endpoint, body, headers, timeout):
                self.assertEqual(endpoint, "http://127.0.0.1:11434/api/chat")
                item = json.loads(body)["format"]["properties"]["edits"]["items"]
                self.assertEqual(item["properties"]["path"]["enum"], ["demo.py"])
                return {"message": {"content": json.dumps(data)}}

            args = (root, "Incorrect return from value()", "test-model", "http://127.0.0.1:11434/v1", None)
            spec, _ = propose_ollama(*args, transport=transport)
            self.assertIn("+    return 2", spec.patch)
            self.assertIn("return 1", source.read_text())
            source.write_text(source.read_text() + "\ndef other():\n    return 1\n")
            with self.assertRaisesRegex(ProposalError, "Exact old text must occur once"):
                propose_ollama(*args, transport=transport)

    def test_transport_retains_status_and_removes_secret_and_url(self):
        class Opener:
            def open(self, *_args, **_kwargs):
                reason = {"error": {"message": "runner out of memory token-value https://example.test/private"}}
                raise HTTPError("http://localhost", 500, "server error", {}, io.BytesIO(json.dumps(reason).encode()))

        with patch("repopilot.planner.build_safe_opener", return_value=Opener()):
            with self.assertRaisesRegex(ProviderError, "HTTP 500: runner out of memory") as caught:
                request_provider("http://localhost", b"{}", {}, 10, token="token-value")
        self.assertNotIn("token-value", str(caught.exception))
        self.assertNotIn("example.test", str(caught.exception))
