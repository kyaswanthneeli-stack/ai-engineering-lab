import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from repopilot.context import index_python
from repopilot.spec import IssueSpec
from repopilot.patches import validate_patch,UnsafePatch
from repopilot.engine import execute,VerificationError
from repopilot.sandbox import RunResult
from repopilot.planner import propose,ProposalError

PATCH="diff --git a/calculator.py b/calculator.py\n--- a/calculator.py\n+++ b/calculator.py\n@@ -1,4 +1,4 @@\n def divide(a, b):\n     if b == 0:\n-        return 0  # BUG: should raise ZeroDivisionError\n+        raise ZeroDivisionError\n     return a / b\n"
TEST="import unittest\nfrom calculator import divide\nclass TestDivide(unittest.TestCase):\n def test_zero(self):\n  with self.assertRaises(ZeroDivisionError):divide(1,0)\n"
RAW={"issue_id":"demo","summary":"divide by zero","test_path":"tests/test_reproduction.py","reproduction_test":TEST,"patch":PATCH,"test_command":["python","-m","unittest","discover","-s","tests","-v"]}

class Tests(unittest.TestCase):
    def test_index(self):
        with tempfile.TemporaryDirectory() as t:
            Path(t,"a.py").write_text("class A:\n def foo(self):pass\n")
            found=index_python(Path(t))
            self.assertEqual([s.name for s in found],["A","A.foo"])
    def test_spec(self):
        self.assertEqual(IssueSpec.from_dict(RAW).issue_id,"demo")
    def test_bad_path(self):
        with self.assertRaises(ValueError):IssueSpec.from_dict({**RAW,"test_path":"../oops.py"})
    def test_bad_command(self):
        with self.assertRaises(ValueError):IssueSpec.from_dict({**RAW,"test_command":["sh","-c","echo bad"]})
    def test_patch(self):validate_patch(PATCH)
    def test_patch_traversal(self):
        with self.assertRaises(UnsafePatch):validate_patch(PATCH.replace("a/calculator.py","a/../calculator.py"))
    def test_patch_binary(self):
        with self.assertRaises(UnsafePatch):validate_patch(PATCH+"GIT binary patch\n")
    def test_propose_missing_model(self):
        with self.assertRaises(ProposalError):propose(Path("."),"bug","", "http://127.0.0.1:11434/v1")
    def test_propose_mock(self):
        with tempfile.TemporaryDirectory() as t:
            Path(t,"calculator.py").write_text("def divide(a, b):\n    if b == 0:\n        return 0  # BUG: should raise ZeroDivisionError\n    return a / b\n")
            obj={"choices":[{"message":{"content":json.dumps(RAW)}}],"usage":{"total_tokens":5}}
            spec,meta=propose(Path(t),"fix bug","local","http://127.0.0.1:11434/v1",client=lambda *_:obj)
            self.assertEqual(spec.summary,"divide by zero")
            self.assertEqual(meta["provider_reported_usage_by_attempt"][0]["total_tokens"],5)
    def test_lossless_nested_diff_is_accepted(self):
        with tempfile.TemporaryDirectory() as t:
            Path(t,"calculator.py").write_text("def divide(a, b):\\n    if b == 0:\\n        return 0  # BUG: should raise ZeroDivisionError\\n    return a / b\\n".replace("\\n","\n"))
            body={**RAW,"patch":{"unified_diff":PATCH}}
            result={"choices":[{"message":{"content":json.dumps(body)}}]}
            spec,_=propose(Path(t),"fix divide bug","local","http://127.0.0.1:11434/v1",client=lambda *_:result)
            self.assertEqual(spec.patch,PATCH)
    def test_reject_arbitrary_patch_object(self):
        with tempfile.TemporaryDirectory() as t:
            Path(t,"calculator.py").write_text("def divide(a, b):\n    if b == 0:\n        return 0  # BUG: should raise ZeroDivisionError\n    return a / b\n")
            body={**RAW,"patch":{"files":[{"name":"calculator.py","code":"return 4"}]}}
            result={"choices":[{"message":{"content":json.dumps(body)}}]}
            with self.assertRaises(ProposalError):
                propose(Path(t),"fix divide bug","local","http://127.0.0.1:11434/v1",client=lambda *_:result)
    def test_model_structured_exact_edits_to_valid_patch(self):
        with tempfile.TemporaryDirectory() as t:
            Path(t,"calculator.py").write_text("def divide(a, b):\n    if b == 0:\n        return 0  # BUG: should raise ZeroDivisionError\n    return a / b\n")
            body={**RAW, "patch":{"edits":[{"path":"calculator.py",
                "old":"return 0  # BUG: should raise ZeroDivisionError",
                "new":"raise ZeroDivisionError"}]}}
            result={"choices":[{"message":{"content":json.dumps(body)}}]}
            spec,meta=propose(Path(t),"fix division by zero","local",
                "http://127.0.0.1:11434/v1",client=lambda *_:result)
            self.assertIn("diff --git a/calculator.py b/calculator.py",spec.patch)
            self.assertIn("+        raise ZeroDivisionError",spec.patch)
            self.assertEqual(meta["proposal_attempts"],1)

    def test_model_structured_edits_cannot_change_unindexed_file(self):
        with tempfile.TemporaryDirectory() as t:
            Path(t,"calculator.py").write_text("def divide(a,b):return 0\n")
            Path(t,"config.txt").write_text("API_TOKEN=abc\n")
            body={**RAW,"patch":{"edits":[{"path":"config.txt","old":"API_TOKEN","new":"EXPOSE"}]}}
            result={"choices":[{"message":{"content":json.dumps(body)}}]}
            with self.assertRaises(ProposalError):
                propose(Path(t),"fix bug","local","http://127.0.0.1:11434/v1",client=lambda *_:result)
    def test_patch_headers_must_match_declared_file(self):
        with self.assertRaisesRegex(UnsafePatch, "Diff paths must match"):
            validate_patch(PATCH.replace("--- a/calculator.py", "--- a/other.py"))

    def test_verify_mock(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t,"repo");root.mkdir()
            (root/"calculator.py").write_text("def divide(a, b):\n    if b == 0:\n        return 0  # BUG: should raise ZeroDivisionError\n    return a / b\n")
            calls=[]
            def runner(work,command,timeout):
                calls.append(1)
                outputs=[
                    "test_regular (test_existing.TestExisting.test_regular) ... ok\n----------------------------------------------------------------------\nRan 1 test in 0.001s\n\nOK\n",
                    "test_regular (test_existing.TestExisting.test_regular) ... ok\ntest_zero (test_reproduction.TestDivide.test_zero) ... FAIL\nFAIL: test_zero (test_reproduction.TestDivide.test_zero)\n----------------------------------------------------------------------\nRan 2 tests in 0.001s\n\nFAILED (failures=1)\n",
                    "test_regular (test_existing.TestExisting.test_regular) ... ok\ntest_zero (test_reproduction.TestDivide.test_zero) ... ok\n----------------------------------------------------------------------\nRan 2 tests in 0.001s\n\nOK\n"
                ]
                return RunResult(1 if len(calls)==2 else 0,4,outputs[len(calls)-1])
            result=execute(root,IssueSpec.from_dict(RAW),Path(t,"result.json"),runner=runner)
            self.assertEqual(result["outcome"],"verified_in_sandbox")
            self.assertEqual(len(calls),3)
    def test_verifier_rejects_patch_to_reproduction_even_with_same_test_name(self):
        from unittest.mock import Mock
        edit = ("diff --git a/tests/test_reproduction.py b/tests/test_reproduction.py\n"
                "--- a/tests/test_reproduction.py\n+++ b/tests/test_reproduction.py\n"
                "@@ -1 +1 @@\n-    self.assertTrue(False)\n+    self.assertTrue(True)\n")
        spec = IssueSpec.from_dict({**RAW, "patch": edit})
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "report.json"
            runner = Mock()
            with self.assertRaisesRegex(VerificationError, "cannot change files under tests"):
                execute(root, spec, output, runner=runner)
            runner.assert_not_called()
            self.assertEqual(json.loads(output.read_text())["failed_stage"], "patch_validation")

    def test_patch_timeout_retains_baseline_and_reproduction(self):
        from unittest.mock import patch
        baseline = "test_ok (test_existing.TestExisting.test_ok) ... ok\nRan 1 test in 0.001s\nOK"
        before = ("test_ok (test_existing.TestExisting.test_ok) ... ok\n"
                  "test_zero (test_reproduction.TestDivide.test_zero) ... FAIL\n"
                  "FAIL: test_zero (test_reproduction.TestDivide.test_zero)\n"
                  "AssertionError: ZeroDivisionError not raised\nRan 2 tests in 0.001s\nFAILED (failures=1)")
        results = iter([RunResult(0, 1, baseline), RunResult(1, 1, before)])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "source"
            root.mkdir()
            (root / "calculator.py").write_text("def divide(a, b): return 0\n")
            output = Path(directory) / "report.json"
            with patch("repopilot.engine.apply_patch", side_effect=subprocess.TimeoutExpired(["git", "apply"], 10)):
                with self.assertRaisesRegex(VerificationError, "Git timed out"):
                    execute(root, IssueSpec.from_dict(RAW), output, runner=lambda *a, **kw: next(results))
            report = json.loads(output.read_text())
            self.assertEqual(report["failed_stage"], "patch_application")
            self.assertEqual(report["failure_category"], "setup")
            self.assertEqual(report["baseline"]["output"], baseline)
            self.assertEqual(report["before"]["output"], before)

    def test_verify_rejects_false_repro(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t,"repo");root.mkdir()
            (root/"calculator.py").write_text("def divide(a, b):\n    if b == 0:\n        return 0  # BUG: should raise ZeroDivisionError\n    return a / b\n")
            with self.assertRaises(VerificationError):
                calls=[]
                def falsely_passing(work,command,timeout):
                    calls.append(1)
                    return RunResult(0,1,"passed")
                execute(root,IssueSpec.from_dict(RAW),Path(t,"r.json"),runner=falsely_passing)
            failure=json.loads(Path(t,"r.json").read_text())
            self.assertEqual(failure["failed_stage"],"reproduction_tests")
            self.assertEqual(failure["before"]["exit_code"],0)
            self.assertNotIn("after",failure)
    def test_nested_checkout_validates_relative_patch(self):
        from repopilot.patches import git_apply
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            fixture = root / "fixture"
            fixture.mkdir()
            (fixture / "a.py").write_text("x = 1\n")
            diff = ("diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n"
                    "@@ -1 +1 @@\n-x = 99\n+x = 2\n")
            self.assertNotEqual(git_apply(fixture, diff, check=True).returncode, 0)
            self.assertEqual(git_apply(fixture, diff.replace("99", "1"), check=True).returncode, 0)

    def test_verify_rejects_preexisting_failures(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t,"repo");root.mkdir()
            (root/"calculator.py").write_text("def divide(a, b):\n    if b == 0:\n        return 0  # BUG: should raise ZeroDivisionError\n    return a / b\n")
            with self.assertRaisesRegex(VerificationError,"Docker runtime"):
                execute(root,IssueSpec.from_dict(RAW),Path(t,"r.json"),runner=lambda *a,**kw:RunResult(124,1,"timed out",True))
            failure=json.loads(Path(t,"r.json").read_text())
            self.assertEqual(failure["failed_stage"],"baseline_tests")
            self.assertTrue(failure["baseline"]["timed_out"])
            self.assertNotIn("before",failure)
if __name__=="__main__":unittest.main()
