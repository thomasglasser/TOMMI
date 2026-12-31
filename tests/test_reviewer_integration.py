import json
import unittest
from unittest.mock import patch, MagicMock
from google.genai import types
from src.config import TommiConfig
from src.reviewer import TommiReviewer, HighDemandException, QuotaExceededException, extract_retry_delay

class TestReviewerIntegration(unittest.TestCase):
    @patch("src.reviewer.requests.get")
    def test_review_pr_flow(self, mock_requests_get):
        # Mock PR diff response
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = """diff --git a/src/Test.java b/src/Test.java
index 1111111..2222222 100644
--- a/src/Test.java
+++ b/src/Test.java
@@ -1,3 +1,12 @@
 public class Test {
+    var x = 1;
+    int a = 2;
+    int b = 3;
+    int c = 4;
+    int d = 5;
+    int e = 6;
+    int f = 7;
+    int g = 8;
+    int h = 9;
+    int i = 10;
 }
"""
        mock_requests_get.return_value = mock_resp

        config = TommiConfig(
            github_token="ghp_fake",
            gemini_api_key="fake_key",
            github_repository="test/repo",
            pr_number=1,
            model_name="auto"
        )

        with patch("src.reviewer.genai.Client") as mock_client_cls, \
             patch("src.reviewer.resolve_candidate_models", return_value=["gemini-3.7-flash"]):
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client

            # Mock model response JSON with mixed severities returned in jumbled order
            mock_gen_response = MagicMock()
            mock_gen_response.text = json.dumps([
                {"path": "src/Test.java", "line": 10, "body": "Rename 'x' to 'counter' for clarity.", "severity": "SUGGESTION"},
                {"path": "src/Test.java", "line": 2, "body": "CRITICAL: Direct call to Minecraft.getInstance() in common code will crash dedicated server.", "severity": "CRITICAL"},
                {"path": "src/Test.java", "line": 5, "body": "Use ObjectArrayList instead of ArrayList.", "severity": "WARNING"}
            ])
            mock_client.models.generate_content.return_value = mock_gen_response

            reviewer = TommiReviewer(config)
            comments = reviewer.review_pr("Test PR", "Test description", "https://api.github.com/repos/test/repo/pulls/1")

            self.assertEqual(len(comments), 3)
            # CRITICAL should be first
            self.assertEqual(comments[0]["severity"], "CRITICAL")
            self.assertEqual(comments[0]["line"], 2)
            self.assertIn("crash dedicated server", comments[0]["body"])

            # WARNING should be second
            self.assertEqual(comments[1]["severity"], "WARNING")
            self.assertEqual(comments[1]["line"], 5)
            self.assertIn("ObjectArrayList", comments[1]["body"])

            # SUGGESTION should be last
            self.assertEqual(comments[2]["severity"], "SUGGESTION")
            self.assertEqual(comments[2]["line"], 10)
            self.assertIn("Rename 'x'", comments[2]["body"])

    @patch("src.reviewer.requests.get")
    def test_review_pr_high_demand_fallback(self, mock_requests_get):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = "diff --git a/src/Test.java b/src/Test.java\n+ var x = 1;\n"
        mock_requests_get.return_value = mock_resp

        config = TommiConfig(
            github_token="ghp_fake",
            gemini_api_key="fake_key",
            github_repository="test/repo",
            pr_number=1,
            model_name="auto"
        )

        with patch("src.reviewer.genai.Client") as mock_client_cls, \
             patch("src.reviewer.resolve_candidate_models", return_value=["gemini-3.7-flash", "gemini-3.6-flash"]), \
             patch("src.reviewer.time.sleep") as mock_sleep:
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client

            # First candidate throws 503 high demand (2 attempts with backoff), second succeeds
            mock_gen_response = MagicMock()
            mock_gen_response.text = '[]'
            mock_client.models.generate_content.side_effect = [
                Exception("503 UNAVAILABLE: This model is currently experiencing high demand."),
                Exception("503 UNAVAILABLE: This model is currently experiencing high demand."),
                mock_gen_response
            ]

            reviewer = TommiReviewer(config)
            comments = reviewer.review_pr("Test PR", "Test description", "https://api.github.com/repos/test/repo/pulls/1")
            self.assertEqual(comments, [])
            self.assertEqual(mock_client.models.generate_content.call_count, 3)
            self.assertTrue(mock_sleep.called)

    @patch("src.reviewer.requests.get")
    def test_review_pr_all_high_demand(self, mock_requests_get):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = "diff --git a/src/Test.java b/src/Test.java\n+ var x = 1;\n"
        mock_requests_get.return_value = mock_resp

        config = TommiConfig(
            github_token="ghp_fake",
            gemini_api_key="fake_key",
            github_repository="test/repo",
            pr_number=1,
            model_name="auto"
        )

        with patch("src.reviewer.genai.Client") as mock_client_cls, \
             patch("src.reviewer.resolve_candidate_models", return_value=["gemini-3.7-flash"]), \
             patch("src.reviewer.time.sleep"):
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client

            mock_client.models.generate_content.side_effect = Exception("503 UNAVAILABLE: high demand")

            reviewer = TommiReviewer(config)
            with self.assertRaises(HighDemandException):
                reviewer.review_pr("Test PR", "Test description", "https://api.github.com/repos/test/repo/pulls/1")

    @patch("src.reviewer.requests.get")
    def test_review_pr_quota_exceeded(self, mock_requests_get):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = "diff --git a/src/Test.java b/src/Test.java\n+ var x = 1;\n"
        mock_requests_get.return_value = mock_resp

        config = TommiConfig(
            github_token="ghp_fake",
            gemini_api_key="fake_key",
            github_repository="test/repo",
            pr_number=1,
            model_name="auto"
        )

        with patch("src.reviewer.genai.Client") as mock_client_cls, \
             patch("src.reviewer.resolve_candidate_models", return_value=["gemini-3.7-flash"]), \
             patch("src.reviewer.time.sleep"):
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client

            mock_client.models.generate_content.side_effect = Exception("429 ResourceExhausted: Quota exceeded")

            reviewer = TommiReviewer(config)
            with self.assertRaises(QuotaExceededException):
                reviewer.review_pr("Test PR", "Test description", "https://api.github.com/repos/test/repo/pulls/1")

    def test_validate_comments_sorting(self):
        from src.diff_parser import parse_unified_diff
        diff = parse_unified_diff("diff --git a/Test.java b/Test.java\n@@ -1,5 +1,5 @@\n+line1\n+line2\n+line3\n+line4\n+line5\n")
        config = TommiConfig(gemini_api_key="key", github_repository="owner/repo", pr_number=1)
        with patch("src.reviewer.genai.Client"):
            reviewer = TommiReviewer(config)

        raw = [
            {"path": "Test.java", "line": 5, "body": "nitpick 1", "severity": "SUGGESTION"},
            {"path": "Test.java", "line": 1, "body": "critical crash", "severity": "CRITICAL"},
            {"path": "Test.java", "line": 3, "body": "warning api", "severity": "WARNING"},
            {"path": "Test.java", "line": 2, "body": "warning unstated severity"},
            {"path": "Test.java", "line": 4, "body": "nitpick 2", "severity": "SUGGESTION"},
        ]
        validated = reviewer._validate_comments(raw, diff)
        self.assertEqual(len(validated), 5)
        self.assertEqual(validated[0]["severity"], "CRITICAL")
        self.assertEqual(validated[0]["body"], "critical crash")
        self.assertEqual(validated[1]["severity"], "WARNING")
        self.assertEqual(validated[1]["body"], "warning api")
        self.assertEqual(validated[2]["severity"], "WARNING")
        self.assertEqual(validated[2]["body"], "warning unstated severity")
        self.assertEqual(validated[3]["severity"], "SUGGESTION")
        self.assertEqual(validated[3]["body"], "nitpick 1")
        self.assertEqual(validated[4]["severity"], "SUGGESTION")
        self.assertEqual(validated[4]["body"], "nitpick 2")

    def test_parse_and_repair_json_clean(self):
        config = TommiConfig(gemini_api_key="key", github_repository="owner/repo", pr_number=1)
        with patch("src.reviewer.genai.Client"):
            reviewer = TommiReviewer(config)

        res = reviewer._parse_and_repair_json('[{"path": "Test.java", "line": 1, "body": "ok", "severity": "WARNING"}]')
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["path"], "Test.java")

    def test_parse_and_repair_json_fences_and_wrappers(self):
        config = TommiConfig(gemini_api_key="key", github_repository="owner/repo", pr_number=1)
        with patch("src.reviewer.genai.Client"):
            reviewer = TommiReviewer(config)

        # Markdown fences
        res = reviewer._parse_and_repair_json('```json\n[{"path": "Test.java", "line": 1, "body": "ok"}]\n```')
        self.assertEqual(len(res), 1)

        # Dict with 'comments' key
        res = reviewer._parse_and_repair_json('{"comments": [{"path": "Test.java", "line": 1, "body": "ok"}]}')
        self.assertEqual(len(res), 1)

        # Single dict
        res = reviewer._parse_and_repair_json('{"path": "Test.java", "line": 1, "body": "ok"}')
        self.assertEqual(len(res), 1)

    def test_parse_and_repair_json_truncated_salvage(self):
        config = TommiConfig(gemini_api_key="key", github_repository="owner/repo", pr_number=1)
        with patch("src.reviewer.genai.Client"):
            reviewer = TommiReviewer(config)

        # Truncated JSON array where 2nd object is cut off mid-string
        truncated_json = """[
          {"path": "Test.java", "line": 1, "body": "First issue", "severity": "CRITICAL"},
          {"path": "Test2.java", "line": 5, "body": "Unterminated string starting at line 18 colu"""
        res = reviewer._parse_and_repair_json(truncated_json)
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["path"], "Test.java")
        self.assertEqual(res[0]["body"], "First issue")

    def test_parse_and_repair_json_with_conversational_preamble_and_brackets(self):
        config = TommiConfig(gemini_api_key="key", github_repository="owner/repo", pr_number=1)
        with patch("src.reviewer.genai.Client"):
            reviewer = TommiReviewer(config)

        # Gemini output with preamble mentioning [Foo.java] and code before fenced JSON block
        text = """I reviewed the diff. In [Foo.java] I noticed you changed `someMethod()` and moved onShouldTrackEntity down to line 213.
Here are the review comments:
```json
[
  {"path": "src/Foo.java", "line": 213, "body": "Check method placement.", "severity": "WARNING"}
]
```
Hope this helps!"""
        res = reviewer._parse_and_repair_json(text)
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["path"], "src/Foo.java")
        self.assertEqual(res[0]["line"], 213)
        self.assertEqual(res[0]["body"], "Check method placement.")

    def test_parse_and_repair_json_with_preamble_no_fences(self):
        config = TommiConfig(gemini_api_key="key", github_repository="owner/repo", pr_number=1)
        with patch("src.reviewer.genai.Client"):
            reviewer = TommiReviewer(config)

        text = """I reviewed [Foo.java] and [Bar.java]:
[
  {"path": "src/Bar.java", "line": 42, "body": "Use Holder<Block>.", "severity": "CRITICAL"}
]
End of review."""
        res = reviewer._parse_and_repair_json(text)
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["path"], "src/Bar.java")
        self.assertEqual(res[0]["line"], 42)
        self.assertEqual(res[0]["severity"], "CRITICAL")

    def test_parse_and_repair_json_fenced_dict_with_preamble(self):
        config = TommiConfig(gemini_api_key="key", github_repository="owner/repo", pr_number=1)
        with patch("src.reviewer.genai.Client"):
            reviewer = TommiReviewer(config)

        text = """Here is the structured review:
```json
{
  "comments": [
    {"path": "src/Baz.java", "line": 15, "body": "Fix typo.", "severity": "SUGGESTION"}
  ]
}
```"""
        res = reviewer._parse_and_repair_json(text)
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["path"], "src/Baz.java")
        self.assertEqual(res[0]["body"], "Fix typo.")

    def test_parse_and_repair_json_truncated_with_preamble(self):
        config = TommiConfig(gemini_api_key="key", github_repository="owner/repo", pr_number=1)
        with patch("src.reviewer.genai.Client"):
            reviewer = TommiReviewer(config)

        text = """Analyzing [Foo.java]...
```json
[
  {"path": "src/Foo.java", "line": 10, "body": "Valid comment", "severity": "WARNING"},
  {"path": "src/Foo.java", "line": 20, "body": "Cut off mid-sent"""
        res = reviewer._parse_and_repair_json(text)
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["path"], "src/Foo.java")
        self.assertEqual(res[0]["body"], "Valid comment")

    def test_parse_and_repair_json_with_thoughts_code_and_trailing_brackets_braces(self):
        config = TommiConfig(gemini_api_key="key", github_repository="owner/repo", pr_number=1)
        with patch("src.reviewer.genai.Client"):
            reviewer = TommiReviewer(config)

        # Simulates Gemini returning thoughts/Java code before the array and Markdown links/braces after the array
        text = """Checking the method .findAllBlockEntities(level)) {
    Level blockLevel = blockEntity.getLevel();
    if (blockLevel != null) {
        BlockPos pos = blockEntity.getBlockPos();
    }
}
Now here is the review:
[
  {
    "path": "src/Foo.java",
    "line": 10,
    "body": "Fix this issue",
    "severity": "WARNING"
  }
]
Hope this helps! See [guidelines] {docs}."""
        res = reviewer._parse_and_repair_json(text)
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["path"], "src/Foo.java")
        self.assertEqual(res[0]["line"], 10)
        self.assertEqual(res[0]["body"], "Fix this issue")

    def test_extract_response_text_filters_thought_parts(self):
        config = TommiConfig(gemini_api_key="key", github_repository="owner/repo", pr_number=1)
        with patch("src.reviewer.genai.Client"):
            reviewer = TommiReviewer(config)

        mock_resp = MagicMock()
        thought_part = MagicMock()
        thought_part.thought = True
        thought_part.text = "Thinking about .findAllBlockEntities()..."

        content_part = MagicMock()
        content_part.thought = False
        content_part.text = '[{"path": "Test.java", "line": 1, "body": "OK", "severity": "WARNING"}]'

        candidate = MagicMock()
        candidate.finish_reason = "STOP"
        candidate.content.parts = [thought_part, content_part]
        mock_resp.candidates = [candidate]

        extracted = reviewer._extract_response_text(mock_resp)
        self.assertEqual(extracted, '[{"path": "Test.java", "line": 1, "body": "OK", "severity": "WARNING"}]')
        self.assertNotIn("Thinking about", extracted)

    def test_execute_review_generation_uses_application_json_mime_type(self):
        config = TommiConfig(gemini_api_key="key", github_repository="owner/repo", pr_number=1)
        with patch("src.reviewer.genai.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client

            mock_resp = MagicMock()
            mock_resp.function_calls = None
            mock_resp.candidates = []
            mock_resp.text = "[]"
            mock_client.models.generate_content.return_value = mock_resp

            reviewer = TommiReviewer(config)
            reviewer._execute_review_generation("gemini-3.8-flash", "test prompt", enable_tools=False)

            call_args = mock_client.models.generate_content.call_args
            gen_config = call_args.kwargs.get("config")
            self.assertIsNotNone(gen_config)
            self.assertEqual(gen_config.response_mime_type, "application/json")
            self.assertIsNotNone(getattr(gen_config, "thinking_config", None))
            self.assertEqual(gen_config.thinking_config.thinking_level.value, "HIGH")

    @patch("src.reviewer.requests.get")
    @patch("src.reviewer.time.sleep")
    def test_review_pr_fallback_on_parse_error(self, mock_sleep, mock_requests_get):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = "diff --git a/src/Test.java b/src/Test.java\n@@ -1,3 +1,3 @@\n+line1\n"
        mock_requests_get.return_value = mock_resp

        config = TommiConfig(
            github_token="ghp_fake",
            gemini_api_key="fake_key",
            github_repository="test/repo",
            pr_number=1,
            model_name="auto",
            enable_secondary_validation=False,
        )

        with patch("src.reviewer.genai.Client") as mock_client_cls, \
             patch("src.reviewer.resolve_candidate_models", return_value=["gemini-3.7-flash", "gemini-3.6-flash"]):
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client

            # First candidate returns unparseable garbage on both attempts, second returns valid JSON
            resp1 = MagicMock()
            resp1.text = "This is total garbage not JSON at all."
            resp2 = MagicMock()
            resp2.text = '[{"path": "src/Test.java", "line": 1, "body": "Fixed", "severity": "WARNING"}]'

            mock_client.models.generate_content.side_effect = [resp1, resp1, resp2]

            reviewer = TommiReviewer(config)
            comments = reviewer.review_pr("Test PR", "Test description", "https://api.github.com/repos/test/repo/pulls/1")
            self.assertEqual(len(comments), 1)
            self.assertEqual(comments[0]["body"], "Fixed")
            self.assertEqual(mock_client.models.generate_content.call_count, 3)

    @patch("src.reviewer.requests.get")
    def test_review_pr_fallback_on_schema_error(self, mock_requests_get):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = "diff --git a/src/Test.java b/src/Test.java\n@@ -1,3 +1,3 @@\n+line1\n"
        mock_requests_get.return_value = mock_resp

        config = TommiConfig(
            github_token="ghp_fake",
            gemini_api_key="fake_key",
            github_repository="test/repo",
            pr_number=1,
            model_name="auto",
            enable_secondary_validation=False,
        )

        with patch("src.reviewer.genai.Client") as mock_client_cls, \
             patch("src.reviewer.resolve_candidate_models", return_value=["gemini-3.7-flash", "gemini-3.6-flash"]):
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client

            # First attempt throws Unsupported schema type, retries on same model and succeeds
            resp2 = MagicMock()
            resp2.text = '[{"path": "src/Test.java", "line": 1, "body": "Fixed after schema fallback", "severity": "WARNING"}]'

            mock_client.models.generate_content.side_effect = [
                ValueError("Unsupported schema type"),
                resp2
            ]
            reviewer = TommiReviewer(config)
            comments = reviewer.review_pr("Test PR", "Test description", "https://api.github.com/repos/test/repo/pulls/1")
            self.assertEqual(len(comments), 1)
            self.assertEqual(comments[0]["body"], "Fixed after schema fallback")
            self.assertEqual(mock_client.models.generate_content.call_count, 2)

    def test_real_genai_schema_serialization(self):
        """
        Validates that ReviewCommentItem produces a valid schema object
        when processed by google.genai's real transformer without mocking.
        """
        from google import genai
        from google.genai import types
        from google.genai.models import _GenerateContentConfig_to_mldev
        from src.reviewer import ReviewCommentItem

        real_client = genai.Client(api_key="fake_key")
        cfg = types.GenerateContentConfig(
            temperature=0.15,
            response_mime_type="application/json",
            response_schema=list[ReviewCommentItem],
            max_output_tokens=65536,
        )

        transformed = _GenerateContentConfig_to_mldev(real_client._api_client, cfg)
        self.assertIn("responseSchema", transformed)
        self.assertEqual(transformed["responseSchema"].type.value, "ARRAY")
        self.assertIn("path", transformed["responseSchema"].items.properties)
        self.assertIn("line", transformed["responseSchema"].items.properties)
        self.assertIn("body", transformed["responseSchema"].items.properties)


    @patch("src.reviewer.requests.get")
    @patch("src.reviewer.time.sleep")
    def test_review_pr_with_workspace_tool_call(self, mock_sleep, mock_requests_get):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = "diff --git a/src/Test.java b/src/Test.java\n+ var x = MyManager.get(player);\n"
        mock_requests_get.return_value = mock_resp

        config = TommiConfig(
            github_token="ghp_fake",
            gemini_api_key="fake_key",
            github_repository="test/repo",
            pr_number=1,
            model_name="auto",
            enable_secondary_validation=False,
        )

        with patch("src.reviewer.genai.Client") as mock_client_cls, \
             patch("src.reviewer.resolve_candidate_models", return_value=["gemini-3.7-flash"]):
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client

            # Turn 1: Model calls search_codebase tool
            fc = MagicMock()
            fc.name = "search_codebase"
            fc.args = {"query": "MyManager"}

            part = MagicMock()
            part.function_call = fc

            candidate = MagicMock()
            candidate.content.parts = [part]

            resp_turn1 = MagicMock()
            resp_turn1.function_calls = [fc]
            resp_turn1.candidates = [candidate]

            # Turn 2: Model returns final review after receiving tool response
            resp_turn2 = MagicMock()
            resp_turn2.function_calls = None
            resp_turn2.candidates = []
            resp_turn2.text = '[{"path": "src/Test.java", "line": 1, "body": "Do not use var", "severity": "WARNING"}]'

            mock_client.models.generate_content.side_effect = [resp_turn1, resp_turn2]

            reviewer = TommiReviewer(config)
            comments = reviewer.review_pr("Test PR", "Test description", "https://api.github.com/repos/test/repo/pulls/1", enable_tools=True)

            self.assertEqual(len(comments), 1)
            self.assertEqual(comments[0]["body"], "Do not use var")
            self.assertEqual(mock_client.models.generate_content.call_count, 2)

    @patch("src.reviewer.requests.get")
    def test_tool_error_503_raises_high_demand_and_never_claims_zero_violations(self, mock_requests_get):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = "diff --git a/src/Test.java b/src/Test.java\n+ var x = MyManager.get(player);\n"
        mock_requests_get.return_value = mock_resp

        config = TommiConfig(
            github_token="ghp_fake",
            gemini_api_key="fake_key",
            github_repository="test/repo",
            pr_number=1,
            model_name="auto"
        )

        with patch("src.reviewer.genai.Client") as mock_client_cls, \
             patch("src.reviewer.resolve_candidate_models", return_value=["gemini-3.7-flash"]), \
             patch("src.reviewer.time.sleep"):
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client

            # Turn 1: Model requests a tool
            fc = MagicMock()
            fc.name = "search_codebase"
            fc.args = {"query": "MyManager"}
            part = MagicMock()
            part.function_call = fc
            candidate = MagicMock()
            candidate.content.parts = [part]
            resp_turn1 = MagicMock()
            resp_turn1.function_calls = [fc]
            resp_turn1.candidates = [candidate]

            # Turn 2: Attempting to send tool response throws 503 UNAVAILABLE
            mock_client.models.generate_content.side_effect = [
                resp_turn1,
                Exception("503 UNAVAILABLE: This model is currently experiencing high demand."),
                Exception("503 UNAVAILABLE: This model is currently experiencing high demand.")
            ]

            reviewer = TommiReviewer(config)
            # MUST raise HighDemandException rather than returning [] or masking the error
            with self.assertRaises(HighDemandException):
                reviewer.review_pr("Test PR", "Test description", "https://api.github.com/repos/test/repo/pulls/1", enable_tools=True)

    @patch("src.reviewer.requests.get")
    @patch("src.reviewer.time.sleep")
    def test_tool_budget_exhaustion_synthesizes_final_turn(self, mock_sleep, mock_requests_get):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = "diff --git a/src/Test.java b/src/Test.java\n+ int x = 1;\n"
        mock_requests_get.return_value = mock_resp

        config = TommiConfig(
            github_token="ghp_fake",
            gemini_api_key="fake_key",
            github_repository="test/repo",
            pr_number=1,
            model_name="auto",
            enable_secondary_validation=False,
        )

        with patch("src.reviewer.genai.Client") as mock_client_cls, \
             patch("src.reviewer.resolve_candidate_models", return_value=["gemini-3.7-flash"]):
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client

            fc = MagicMock()
            fc.name = "find_files"
            fc.args = {"pattern": "*.java"}
            part = MagicMock()
            part.function_call = fc
            candidate = MagicMock()
            candidate.content.parts = [part]
            resp_tool_turn = MagicMock()
            resp_tool_turn.function_calls = [fc]
            resp_tool_turn.candidates = [candidate]

            final_resp = MagicMock()
            final_resp.function_calls = None
            final_resp.candidates = []
            final_resp.text = '[{"path": "src/Test.java", "line": 1, "body": "Synthesized after 3 tool turns", "severity": "SUGGESTION"}]'

            # 3 tool turns + 1 final synthesis turn = 4 generate_content calls
            mock_client.models.generate_content.side_effect = [
                resp_tool_turn,
                resp_tool_turn,
                resp_tool_turn,
                final_resp
            ]

            reviewer = TommiReviewer(config)
            comments = reviewer.review_pr("Test PR", "Test description", "https://api.github.com/repos/test/repo/pulls/1", enable_tools=True)
            self.assertEqual(len(comments), 1)
            self.assertEqual(comments[0]["body"], "Synthesized after 3 tool turns")
            self.assertEqual(mock_client.models.generate_content.call_count, 4)

    def test_validate_comments_realigns_drifted_line_and_indents_suggestion(self):
        from src.diff_parser import parse_unified_diff
        diff_text = """diff --git a/src/KwamiUtils.java b/src/KwamiUtils.java
index 1111111..2222222 100644
--- a/src/KwamiUtils.java
+++ b/src/KwamiUtils.java
@@ -185,15 +185,15 @@
      public static void discardKwami(ServerLevel level, @Nullable ItemStack miraculousStack, @Nullable UUID miraculousIdFallback) {
          UUID kwamiId = miraculousStack != null ? KwamiBond.get(miraculousStack).kwamiIdOrNull() : null;
+        UUID miraculousId = Optional.ofNullable(miraculousStack).map(stack -> stack.get(MineraculousDataComponents.MIRACULOUS_ID)).orElse(miraculousIdFallback);
          severBond(level, miraculousStack, miraculousId, kwamiId, findKwamiLike(level, kwamiId, miraculousId));
      }
 
      /**
       * Finds a kwami sitting on a shoulder, where it is out of the world and so cannot be searched for like any other.
       * <p>
+     * Shoulders belong to anything shaped like a player, so {@link PlayerLike}s are looked over along with the players
       * themselves.
       */
"""
        parsed_diff = parse_unified_diff(diff_text)
        config = TommiConfig(
            github_token="ghp_fake",
            gemini_api_key="fake_key",
            github_repository="test/repo",
            pr_number=1,
            model_name="auto"
        )
        reviewer = TommiReviewer(config)

        raw_comments = [
            {
                "path": "src/KwamiUtils.java",
                "line": 194, # Drifted line number (Javadoc line instead of line 187)
                "target_code": "UUID miraculousId = Optional.ofNullable(miraculousStack)",
                "body": (
                    "[SUGGESTION] Avoid allocating an Optional wrapper here; use a ternary check consistent with the line above.\n"
                    "```suggestion\n"
                    "UUID miraculousId = miraculousStack != null ? miraculousStack.get(MineraculousDataComponents.MIRACULOUS_ID) : miraculousIdFallback;\n"
                    "```"
                ),
                "severity": "SUGGESTION"
            }
        ]

        validated = reviewer._validate_comments(raw_comments, parsed_diff)
        self.assertEqual(len(validated), 1)
        # Verify the line was realigned to line 187 where Optional.ofNullable actually resides in this diff
        self.assertEqual(validated[0]["line"], 187)
        # Verify indentation was aligned to the 8 leading spaces of the target line
        self.assertIn("        UUID miraculousId = miraculousStack != null", validated[0]["body"])

    def test_validate_comments_converts_suggestion_to_code_block_if_outside_diff(self):
        from src.diff_parser import parse_unified_diff
        diff_text = """diff --git a/src/Test.java b/src/Test.java
@@ -1,3 +1,3 @@
+int x = 1;
"""
        parsed_diff = parse_unified_diff(diff_text)
        config = TommiConfig(
            github_token="ghp_fake",
            gemini_api_key="fake_key",
            github_repository="test/repo",
            pr_number=1,
            model_name="auto"
        )
        reviewer = TommiReviewer(config)

        raw_comments = [
            {
                "path": "src/Test.java",
                "line": 250, # Far outside diff range
                "target_code": None,
                "body": "```suggestion\nint x = 2;\n```",
                "severity": "SUGGESTION"
            }
        ]

        validated = reviewer._validate_comments(raw_comments, parsed_diff)
        self.assertEqual(len(validated), 1)
        # Suggestion block must be converted to java code block to prevent corrupting unrelated line
        self.assertNotIn("```suggestion", validated[0]["body"])
        self.assertIn("```java", validated[0]["body"])
        self.assertFalse(validated[0]["is_valid_line"])

    def test_validate_comments_converts_suggestion_when_line_content_mismatches(self):
        from src.diff_parser import parse_unified_diff
        diff_text = """diff --git a/src/Test.java b/src/Test.java
@@ -10,3 +10,3 @@
+    return false;
"""
        parsed_diff = parse_unified_diff(diff_text)
        config = TommiConfig(gemini_api_key="fake", github_repository="test/repo", pr_number=1)
        reviewer = TommiReviewer(config)

        raw_comments = [
            {
                "path": "src/Test.java",
                "line": 10,
                "target_code": "int counter = 0;", # Mismatched target code
                "body": "```suggestion\nint counter = 1;\n```",
                "severity": "SUGGESTION"
            }
        ]

        validated = reviewer._validate_comments(raw_comments, parsed_diff)
        self.assertEqual(len(validated), 1)
        # Because target code 'int counter = 0;' does not match 'return false;', suggestion is downgraded to ```java
        self.assertNotIn("```suggestion", validated[0]["body"])
        self.assertIn("```java", validated[0]["body"])

    def test_validate_comments_converts_suggestion_when_targeting_lone_brace(self):
        from src.diff_parser import parse_unified_diff
        diff_text = """diff --git a/src/Test.java b/src/Test.java
@@ -20,3 +20,3 @@
+    }
"""
        parsed_diff = parse_unified_diff(diff_text)
        config = TommiConfig(gemini_api_key="fake", github_repository="test/repo", pr_number=1)
        reviewer = TommiReviewer(config)

        raw_comments = [
            {
                "path": "src/Test.java",
                "line": 20,
                "target_code": None,
                "body": "```suggestion\n    doSomethingElse();\n```",
                "severity": "SUGGESTION"
            }
        ]

        validated = reviewer._validate_comments(raw_comments, parsed_diff)
        self.assertEqual(len(validated), 1)
        # Overwriting a lone closing brace is unsafe; suggestion block converted to ```java
        self.assertNotIn("```suggestion", validated[0]["body"])
        self.assertIn("```java", validated[0]["body"])

    def test_validate_comments_preserves_valid_suggestion_matching_line(self):
        from src.diff_parser import parse_unified_diff
        diff_text = """diff --git a/src/Test.java b/src/Test.java
@@ -30,3 +30,3 @@
+    List<String> list = new ArrayList<>();
"""
        parsed_diff = parse_unified_diff(diff_text)
        config = TommiConfig(gemini_api_key="fake", github_repository="test/repo", pr_number=1)
        reviewer = TommiReviewer(config)

        raw_comments = [
            {
                "path": "src/Test.java",
                "line": 30,
                "target_code": "List<String> list = new ArrayList<>();",
                "body": "```suggestion\nList<String> list = new ObjectArrayList<>();\n```",
                "severity": "SUGGESTION"
            }
        ]

        validated = reviewer._validate_comments(raw_comments, parsed_diff)
        self.assertEqual(len(validated), 1)
        self.assertTrue(validated[0]["is_valid_line"])
        # Matches target line, so 1-click suggestion is preserved and indented
        self.assertIn("```suggestion", validated[0]["body"])
        self.assertIn("    List<String> list = new ObjectArrayList<>();", validated[0]["body"])

    @patch("src.reviewer.time.sleep")
    @patch("src.reviewer.requests.get")
    def test_review_pr_multi_batch(self, mock_requests_get, mock_sleep):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = (
            "diff --git a/src/File1.java b/src/File1.java\n"
            "--- a/src/File1.java\n"
            "+++ b/src/File1.java\n"
            "@@ -1,2 +1,3 @@\n"
            " public class File1 {\n"
            "+    int a = 1;\n"
            " }\n"
            "diff --git a/src/File2.java b/src/File2.java\n"
            "--- a/src/File2.java\n"
            "+++ b/src/File2.java\n"
            "@@ -1,2 +1,3 @@\n"
            " public class File2 {\n"
            "+    int b = 2;\n"
            " }\n"
        )
        mock_requests_get.return_value = mock_resp

        config = TommiConfig(
            github_token="ghp_fake",
            gemini_api_key="fake_key",
            github_repository="test/repo",
            pr_number=1,
            model_name="auto"
        )

        with patch("src.reviewer.split_diff_into_batches") as mock_split, \
             patch("src.reviewer.genai.Client") as mock_client_cls, \
             patch("src.reviewer.resolve_candidate_models", return_value=["gemini-3.7-flash"]):
            mock_split.return_value = [
                "diff --git a/src/File1.java b/src/File1.java\n--- a/src/File1.java\n+++ b/src/File1.java\n@@ -1,2 +1,3 @@\n public class File1 {\n+    int a = 1;\n }\n",
                "diff --git a/src/File2.java b/src/File2.java\n--- a/src/File2.java\n+++ b/src/File2.java\n@@ -1,2 +1,3 @@\n public class File2 {\n+    int b = 2;\n }\n"
            ]

            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client

            resp1 = MagicMock()
            resp1.text = json.dumps([{"path": "src/File1.java", "line": 2, "body": "Issue in File1", "severity": "WARNING"}])
            resp2 = MagicMock()
            resp2.text = json.dumps([{"path": "src/File2.java", "line": 2, "body": "Critical issue in File2", "severity": "CRITICAL"}])
            mock_client.models.generate_content.side_effect = [resp1, resp2]

            reviewer = TommiReviewer(config)
            comments = reviewer.review_pr("Test PR", "Test description", "https://api.github.com/repos/test/repo/pulls/1")

            self.assertEqual(len(comments), 2)
            # CRITICAL from File2 should be prioritized first
            self.assertEqual(comments[0]["path"], "src/File2.java")
            self.assertEqual(comments[0]["severity"], "CRITICAL")
            self.assertEqual(comments[1]["path"], "src/File1.java")
            self.assertEqual(comments[1]["severity"], "WARNING")

    @patch("src.reviewer.requests.get")
    def test_thinking_budget_passed_to_generate_content(self, mock_requests_get):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = "diff --git a/src/Test.java b/src/Test.java\n--- a/src/Test.java\n+++ b/src/Test.java\n@@ -1,1 +1,2 @@\n+ int x = 1;\n"
        mock_requests_get.return_value = mock_resp

        config = TommiConfig(
            github_token="ghp_fake",
            gemini_api_key="fake_key",
            github_repository="test/repo",
            pr_number=1,
            model_name="auto",
            thinking_level="high",
        )

        with patch("src.reviewer.genai.Client") as mock_client_cls, \
             patch("src.reviewer.resolve_candidate_models", return_value=["gemini-3.7-flash"]):
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client

            mock_gen_response = MagicMock()
            mock_gen_response.text = '[]'
            mock_client.models.generate_content.return_value = mock_gen_response

            reviewer = TommiReviewer(config)
            reviewer.review_pr("Test PR", "Test description", "https://api.github.com/repos/test/repo/pulls/1")

            self.assertTrue(mock_client.models.generate_content.called)
            called_config = mock_client.models.generate_content.call_args[1]["config"]
            self.assertIsNotNone(called_config.thinking_config)
            self.assertEqual(called_config.thinking_config.thinking_level.value, "HIGH")

    @patch("src.reviewer.requests.get")
    def test_thinking_unsupported_fallback(self, mock_requests_get):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = "diff --git a/src/Test.java b/src/Test.java\n--- a/src/Test.java\n+++ b/src/Test.java\n@@ -1,1 +1,2 @@\n+ int x = 1;\n"
        mock_requests_get.return_value = mock_resp

        config = TommiConfig(
            github_token="ghp_fake",
            gemini_api_key="fake_key",
            github_repository="test/repo",
            pr_number=1,
            model_name="auto",
            thinking_level="high",
        )

        with patch("src.reviewer.genai.Client") as mock_client_cls, \
             patch("src.reviewer.resolve_candidate_models", return_value=["gemini-3.7-flash"]):
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client

            mock_gen_response = MagicMock()
            mock_gen_response.text = '[]'
            # First call fails because model doesn't support thinking_config
            mock_client.models.generate_content.side_effect = [
                Exception("400 Bad Request: thinking_config is unsupported for this model."),
                mock_gen_response,
            ]

            reviewer = TommiReviewer(config)
            comments = reviewer.review_pr("Test PR", "Test description", "https://api.github.com/repos/test/repo/pulls/1")

            self.assertEqual(comments, [])
            self.assertEqual(mock_client.models.generate_content.call_count, 2)
            # Second call should have retried with thinking_config=None
            retry_config = mock_client.models.generate_content.call_args_list[1][1]["config"]
            self.assertIsNone(retry_config.thinking_config)

    def test_extract_retry_delay(self):
        # 1. From dictionary details
        class MockErrorWithDetails(Exception):
            def __init__(self):
                self.details = [{"@type": "RetryInfo", "retryDelay": "33s"}]

        self.assertEqual(extract_retry_delay(MockErrorWithDetails()), 33.0)

        # 2. From string representation with retryDelay
        err_str = "429 RESOURCE_EXHAUSTED. {'details': [{'retryDelay': '42.5s'}]}"
        self.assertEqual(extract_retry_delay(Exception(err_str)), 42.5)

        # 3. From string representation with 'Please retry in X s'
        err_str2 = "Resource has been exhausted. Please retry in 15.2s"
        self.assertEqual(extract_retry_delay(Exception(err_str2)), 15.2)

        # 4. None when no retry delay present
        self.assertIsNone(extract_retry_delay(Exception("Generic 500 internal error")))

    @patch("src.reviewer.time.sleep")
    @patch("src.reviewer.requests.get")
    def test_review_pr_multi_batch_partial_preservation_on_quota_failure(self, mock_requests_get, mock_sleep):
        """
        Critical test: Verifies that if batch 1 succeeds with comments and batch 2 fails with 429 quota exhaustion,
        the successful comments from batch 1 are NOT discarded, QuotaExceededException is NOT raised,
        and unreviewed files are tracked.
        """
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = (
            "diff --git a/src/File1.java b/src/File1.java\n"
            "--- a/src/File1.java\n"
            "+++ b/src/File1.java\n"
            "@@ -1,2 +1,3 @@\n"
            " public class File1 {\n"
            "+    int a = 1;\n"
            " }\n"
            "diff --git a/src/File2.java b/src/File2.java\n"
            "--- a/src/File2.java\n"
            "+++ b/src/File2.java\n"
            "@@ -1,2 +1,3 @@\n"
            " public class File2 {\n"
            "+    int b = 2;\n"
            " }\n"
        )
        mock_requests_get.return_value = mock_resp

        config = TommiConfig(
            github_token="ghp_fake",
            gemini_api_key="fake_key",
            github_repository="test/repo",
            pr_number=1,
            model_name="auto"
        )

        with patch("src.reviewer.split_diff_into_batches") as mock_split, \
             patch("src.reviewer.genai.Client") as mock_client_cls, \
             patch("src.reviewer.resolve_candidate_models", return_value=["gemini-3.8-flash"]):
            mock_split.return_value = [
                "diff --git a/src/File1.java b/src/File1.java\n--- a/src/File1.java\n+++ b/src/File1.java\n@@ -1,2 +1,3 @@\n public class File1 {\n+    int a = 1;\n }\n",
                "diff --git a/src/File2.java b/src/File2.java\n--- a/src/File2.java\n+++ b/src/File2.java\n@@ -1,2 +1,3 @@\n public class File2 {\n+    int b = 2;\n }\n"
            ]

            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client

            # Batch 1 succeeds with comment
            resp1 = MagicMock()
            resp1.text = json.dumps([{"path": "src/File1.java", "line": 2, "body": "Issue in File1", "severity": "WARNING"}])

            # Batch 2 fails with 429 quota exhaustion on both attempts
            quota_err = Exception("429 RESOURCE_EXHAUSTED: quota exceeded. retryDelay: '30s'")
            mock_client.models.generate_content.side_effect = [resp1, quota_err, quota_err]

            reviewer = TommiReviewer(config)
            # Review should NOT raise QuotaExceededException because Batch 1 succeeded!
            comments = reviewer.review_pr("Test PR", "Test description", "https://api.github.com/repos/test/repo/pulls/1")

            self.assertEqual(len(comments), 1)
            self.assertEqual(comments[0]["path"], "src/File1.java")
            self.assertEqual(comments[0]["body"], "Issue in File1")
            # Verify File2 was captured in unreviewed_files
            self.assertEqual(reviewer.unreviewed_files, ["src/File2.java"])

    @patch("src.reviewer.time.sleep")
    @patch("src.reviewer.requests.get")
    def test_review_pr_fast_failover_on_long_retry_delay(self, mock_requests_get, mock_sleep):
        """
        Verifies that when a candidate model hits a 429 with retryDelay > 15s,
        it does not waste 5s retrying attempt 2 on the same model, but fails over to the next candidate model immediately.
        """
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = "diff --git a/src/Test.java b/src/Test.java\n+ int x = 1;\n"
        mock_requests_get.return_value = mock_resp

        config = TommiConfig(
            github_token="ghp_fake",
            gemini_api_key="fake_key",
            github_repository="test/repo",
            pr_number=1,
            model_name="auto",
            enable_secondary_validation=False,
        )

        with patch("src.reviewer.genai.Client") as mock_client_cls, \
             patch("src.reviewer.resolve_candidate_models", return_value=["gemini-3.8-flash", "gemini-3.7-flash"]):
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client

            # Model 1 fails on attempt 1 with retryDelay of 35s
            long_delay_err = Exception("429 RESOURCE_EXHAUSTED: retryDelay: '35s'")
            # Model 2 succeeds immediately
            success_resp = MagicMock()
            success_resp.text = json.dumps([{"path": "src/Test.java", "line": 1, "body": "Clean comment", "severity": "WARNING"}])

            mock_client.models.generate_content.side_effect = [long_delay_err, success_resp]

            reviewer = TommiReviewer(config)
            comments = reviewer.review_pr("Test PR", "Test description", "https://api.github.com/repos/test/repo/pulls/1")

            self.assertEqual(len(comments), 1)
            # Model 1 was only called once (did not waste a 2nd attempt due to long delay)
            self.assertEqual(mock_client.models.generate_content.call_count, 2)

    @patch("src.reviewer.time.sleep")
    @patch("src.reviewer.requests.get")
    def test_review_pr_multi_batch_second_pass_recovers_failed_batch(self, mock_requests_get, mock_sleep):
        """
        Verifies that if Batch 2 fails on Pass 1 due to 429 quota exhaustion,
        the second pass retries Batch 2, recovers its comments, and produces
        100% review coverage with zero unreviewed files!
        """
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = (
            "diff --git a/src/File1.java b/src/File1.java\n"
            "--- a/src/File1.java\n"
            "+++ b/src/File1.java\n"
            "@@ -1,2 +1,3 @@\n"
            " public class File1 {\n"
            "+    int a = 1;\n"
            " }\n"
            "diff --git a/src/File2.java b/src/File2.java\n"
            "--- a/src/File2.java\n"
            "+++ b/src/File2.java\n"
            "@@ -1,2 +1,3 @@\n"
            " public class File2 {\n"
            "+    int b = 2;\n"
            " }\n"
        )
        mock_requests_get.return_value = mock_resp

        config = TommiConfig(
            github_token="ghp_fake",
            gemini_api_key="fake_key",
            github_repository="test/repo",
            pr_number=1,
            model_name="auto"
        )

        with patch("src.reviewer.split_diff_into_batches") as mock_split, \
             patch("src.reviewer.genai.Client") as mock_client_cls, \
             patch("src.reviewer.resolve_candidate_models", return_value=["gemini-3.8-flash"]):
            mock_split.return_value = [
                "diff --git a/src/File1.java b/src/File1.java\n--- a/src/File1.java\n+++ b/src/File1.java\n@@ -1,2 +1,3 @@\n public class File1 {\n+    int a = 1;\n }\n",
                "diff --git a/src/File2.java b/src/File2.java\n--- a/src/File2.java\n+++ b/src/File2.java\n@@ -1,2 +1,3 @@\n public class File2 {\n+    int b = 2;\n }\n"
            ]

            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client

            # Batch 1 response (Pass 1)
            resp1 = MagicMock()
            resp1.text = json.dumps([{"path": "src/File1.java", "line": 2, "body": "Issue in File1", "severity": "WARNING"}])

            # Batch 2 fails on Pass 1 with 429
            quota_err = Exception("429 RESOURCE_EXHAUSTED: quota exceeded. retryDelay: '30s'")

            # Batch 2 succeeds on Pass 2!
            resp2 = MagicMock()
            resp2.text = json.dumps([{"path": "src/File2.java", "line": 2, "body": "Issue in File2", "severity": "CRITICAL"}])

            mock_client.models.generate_content.side_effect = [resp1, quota_err, resp2]

            reviewer = TommiReviewer(config)
            comments = reviewer.review_pr("Test PR", "Test description", "https://api.github.com/repos/test/repo/pulls/1")

            # Both Batch 1 and Batch 2 comments should be returned!
            self.assertEqual(len(comments), 2)
            # CRITICAL from File2 should be prioritized first
            self.assertEqual(comments[0]["path"], "src/File2.java")
            self.assertEqual(comments[0]["severity"], "CRITICAL")
            self.assertEqual(comments[1]["path"], "src/File1.java")
            self.assertEqual(comments[1]["severity"], "WARNING")

            # Zero unreviewed files because Pass 2 recovered Batch 2!
            self.assertEqual(reviewer.unreviewed_files, [])

    @patch("src.reviewer.time.sleep")
    @patch("src.reviewer.requests.get")
    def test_review_pr_aborts_immediately_on_batch_1_all_model_failure(self, mock_requests_get, mock_sleep):
        """
        Verifies that if Batch 1 fails across all candidate models (e.g. 503 high demand),
        review_pr aborts immediately without trying Batch 2, Batch 3, or running Pass 2.
        """
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = "diff --git a/src/File1.java b/src/File1.java\n+ int a = 1;\n"
        mock_requests_get.return_value = mock_resp

        config = TommiConfig(
            github_token="ghp_fake",
            gemini_api_key="fake_key",
            github_repository="test/repo",
            pr_number=1,
            model_name="auto"
        )

        with patch("src.reviewer.split_diff_into_batches") as mock_split, \
             patch("src.reviewer.genai.Client") as mock_client_cls, \
             patch("src.reviewer.resolve_candidate_models", return_value=["gemini-3.8-flash"]):
            mock_split.return_value = [
                "diff --git a/src/File1.java b/src/File1.java\n+ int a = 1;\n",
                "diff --git a/src/File2.java b/src/File2.java\n+ int b = 2;\n",
                "diff --git a/src/File3.java b/src/File3.java\n+ int c = 3;\n",
            ]

            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client

            # Batch 1 fails with 503 on both attempts
            demand_err = Exception("503 UNAVAILABLE: high demand")
            mock_client.models.generate_content.side_effect = [demand_err, demand_err]

            from src.reviewer import HighDemandException
            reviewer = TommiReviewer(config)
            with self.assertRaises(HighDemandException):
                reviewer.review_pr("Test PR", "Test description", "https://api.github.com/repos/test/repo/pulls/1")

            # Must have aborted after Batch 1 (only 2 calls for Batch 1 attempts, never tried Batch 2 or 3)
            self.assertEqual(mock_client.models.generate_content.call_count, 2)

    @patch("src.reviewer.time.sleep")
    @patch("src.reviewer.requests.get")
    def test_review_pr_mid_review_consecutive_failures_returns_partial_findings(self, mock_requests_get, mock_sleep):
        """
        Verifies that if Batch 1 succeeds, but subsequent batches encounter persistent failures,
        it cuts review short, returns Batch 1 findings, and marks the remaining files unreviewed.
        """
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = "diff --git a/src/File1.java b/src/File1.java\n+ int a = 1;\n"
        mock_requests_get.return_value = mock_resp

        config = TommiConfig(
            github_token="ghp_fake",
            gemini_api_key="fake_key",
            github_repository="test/repo",
            pr_number=1,
            model_name="auto"
        )

        with patch("src.reviewer.split_diff_into_batches") as mock_split, \
             patch("src.reviewer.genai.Client") as mock_client_cls, \
             patch("src.reviewer.resolve_candidate_models", return_value=["gemini-3.8-flash"]):
            mock_split.return_value = [
                "diff --git a/src/File1.java b/src/File1.java\n--- a/src/File1.java\n+++ b/src/File1.java\n@@ -1,1 +1,2 @@\n+ int a = 1;\n",
                "diff --git a/src/File2.java b/src/File2.java\n--- a/src/File2.java\n+++ b/src/File2.java\n@@ -1,1 +1,2 @@\n+ int b = 2;\n",
                "diff --git a/src/File3.java b/src/File3.java\n--- a/src/File3.java\n+++ b/src/File3.java\n@@ -1,1 +1,2 @@\n+ int c = 3;\n",
                "diff --git a/src/File4.java b/src/File4.java\n--- a/src/File4.java\n+++ b/src/File4.java\n@@ -1,1 +1,2 @@\n+ int d = 4;\n",
            ]

            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client

            # Batch 1 succeeds
            resp1 = MagicMock()
            resp1.text = json.dumps([{"path": "src/File1.java", "line": 2, "body": "Issue 1", "severity": "WARNING"}])

            # Batch 2 and 3 fail with 503
            err = Exception("503 UNAVAILABLE: high demand")
            mock_client.models.generate_content.side_effect = [resp1, err, err, err, err]

            reviewer = TommiReviewer(config)
            comments = reviewer.review_pr("Test PR", "Test description", "https://api.github.com/repos/test/repo/pulls/1")

            self.assertEqual(len(comments), 1)
            self.assertEqual(comments[0]["path"], "src/File1.java")
            # Files 2, 3, and 4 should be in unreviewed_files
            self.assertIn("src/File2.java", reviewer.unreviewed_files)
            self.assertIn("src/File3.java", reviewer.unreviewed_files)
            self.assertIn("src/File4.java", reviewer.unreviewed_files)


if __name__ == "__main__":
    unittest.main()


class TestFetchPrDiffFallback(unittest.TestCase):
    """Tests for the 406 diff-too-large -> paginated /files fallback."""

    def _make_reviewer(self):
        config = TommiConfig(
            github_token="ghp_fake",
            gemini_api_key="fake_key",
            github_repository="test/repo",
            pr_number=1,
            model_name="auto",
        )
        return TommiReviewer(config)

    @patch("src.reviewer.requests.get")
    def test_fetch_pr_diff_success(self, mock_get):
        """Normal 200 path returns the diff text directly."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = "diff --git a/A.java b/A.java\n+int x = 1;\n"
        mock_get.return_value = mock_resp

        reviewer = self._make_reviewer()
        diff = reviewer.fetch_pr_diff("https://api.github.com/repos/test/repo/pulls/1")
        self.assertIn("A.java", diff)
        mock_get.assert_called_once()

    @patch("src.reviewer.requests.get")
    def test_fetch_pr_diff_406_falls_back_to_files(self, mock_get):
        """When the diff endpoint returns 406, assembles diff from /files patches."""
        # First call: 406 from the diff endpoint
        resp_406 = MagicMock()
        resp_406.status_code = 406
        resp_406.text = '{"message":"diff too large"}'

        # Second call: paginated /files page 1 (fewer than 100 entries = last page)
        resp_files = MagicMock()
        resp_files.status_code = 200
        resp_files.json.return_value = [
            {
                "filename": "src/Foo.java",
                "status": "modified",
                "patch": "@@ -1,3 +1,4 @@\n public class Foo {\n+    int x = 1;\n }",
            },
            {
                "filename": "assets/icon.png",
                "status": "modified",
                "patch": None,  # Binary — should be skipped
            },
            {
                "filename": "src/Bar.java",
                "status": "added",
                "patch": "@@ -0,0 +1,2 @@\n+public class Bar {}",
            },
        ]
        mock_get.side_effect = [resp_406, resp_files]

        reviewer = self._make_reviewer()
        diff = reviewer.fetch_pr_diff("https://api.github.com/repos/test/repo/pulls/1")

        # Both Java files should appear, PNG should be absent
        self.assertIn("diff --git a/src/Foo.java b/src/Foo.java", diff)
        self.assertIn("diff --git a/src/Bar.java b/src/Bar.java", diff)
        self.assertNotIn("icon.png", diff)

        # Added file should use /dev/null as the --- header
        self.assertIn("--- /dev/null", diff)
        self.assertIn("+++ b/src/Bar.java", diff)

        # /files should have been called once (only 3 entries < 100, so single page)
        self.assertEqual(mock_get.call_count, 2)

    @patch("src.reviewer.requests.get")
    def test_fetch_pr_diff_406_paginates_files(self, mock_get):
        """Pagination: fetches subsequent pages until fewer than 100 entries returned."""
        resp_406 = MagicMock()
        resp_406.status_code = 406
        resp_406.text = '{"message":"diff too large"}'

        # Page 1: exactly 100 entries
        page1_entries = [
            {"filename": f"src/File{i}.java", "status": "modified",
             "patch": f"@@ -1,1 +1,2 @@\n+int x{i} = {i};"}
            for i in range(100)
        ]
        resp_page1 = MagicMock()
        resp_page1.status_code = 200
        resp_page1.json.return_value = page1_entries

        # Page 2: 2 entries (< 100 → last page)
        page2_entries = [
            {"filename": "src/Extra.java", "status": "modified",
             "patch": "@@ -1,1 +1,2 @@\n+int extra = 1;"},
        ]
        resp_page2 = MagicMock()
        resp_page2.status_code = 200
        resp_page2.json.return_value = page2_entries

        mock_get.side_effect = [resp_406, resp_page1, resp_page2]

        reviewer = self._make_reviewer()
        diff = reviewer.fetch_pr_diff("https://api.github.com/repos/test/repo/pulls/1")

        self.assertIn("src/File0.java", diff)
        self.assertIn("src/File99.java", diff)
        self.assertIn("src/Extra.java", diff)
        # 1 (diff endpoint) + 2 (files pages) = 3 total requests
        self.assertEqual(mock_get.call_count, 3)

    @patch("src.reviewer.requests.get")
    def test_fetch_pr_diff_non_406_error_raises(self, mock_get):
        """Non-406 error status codes still raise RuntimeError immediately."""
        resp_500 = MagicMock()
        resp_500.status_code = 500
        resp_500.text = "Internal Server Error"
        mock_get.return_value = resp_500

        reviewer = self._make_reviewer()
        with self.assertRaises(RuntimeError) as ctx:
            reviewer.fetch_pr_diff("https://api.github.com/repos/test/repo/pulls/1")
        self.assertIn("HTTP 500", str(ctx.exception))

    @patch("src.reviewer.requests.get")
    def test_fetch_pr_diff_renamed_file_uses_previous_filename(self, mock_get):
        """Renamed files use previous_filename in the --- a/ header."""
        resp_406 = MagicMock()
        resp_406.status_code = 406
        resp_406.text = '{"message":"diff too large"}'

        resp_files = MagicMock()
        resp_files.status_code = 200
        resp_files.json.return_value = [
            {
                "filename": "src/NewName.java",
                "previous_filename": "src/OldName.java",
                "status": "renamed",
                "patch": "@@ -1,1 +1,1 @@\n public class NewName {}",
            }
        ]
        mock_get.side_effect = [resp_406, resp_files]

        reviewer = self._make_reviewer()
        diff = reviewer.fetch_pr_diff("https://api.github.com/repos/test/repo/pulls/1")

        self.assertIn("diff --git a/src/OldName.java b/src/NewName.java", diff)
        self.assertIn("--- a/src/OldName.java", diff)
        self.assertIn("+++ b/src/NewName.java", diff)

    def test_suggestion_safety_rejects_this_stripping_self_referential_call(self):
        from src.diff_parser import parse_unified_diff
        config = TommiConfig(github_token="fake", gemini_api_key="fake", github_repository="owner/repo", pr_number=1)
        reviewer = TommiReviewer(config)

        diff_text = """diff --git a/src/ExtendedHolder.java b/src/ExtendedHolder.java
--- a/src/ExtendedHolder.java
+++ b/src/ExtendedHolder.java
@@ -190,3 +190,3 @@ public class ExtendedHolder {
     public boolean is(Holder<R> holder) {
-        return false;
+        return this.holder != null && this.holder.is(holder);
     }
"""
        parsed = parse_unified_diff(diff_text)
        raw_comment = {
            "path": "src/ExtendedHolder.java",
            "line": 192,
            "target_code": "return this.holder != null && this.holder.is(holder);",
            "body": "Avoid redundant `this.` qualifiers.\n\n```suggestion\n        return holder != null && holder.is(holder);\n```",
            "severity": "SUGGESTION"
        }
        validated = reviewer._validate_comments([raw_comment], parsed)
        self.assertEqual(len(validated), 1)
        self.assertNotIn("```suggestion", validated[0]["body"])
        self.assertIn("```java", validated[0]["body"])

    def test_validate_comments_discards_self_retracted_and_no_issue_comments(self):
        from src.diff_parser import parse_unified_diff
        config = TommiConfig(github_token="fake", gemini_api_key="fake", github_repository="owner/repo", pr_number=1)
        reviewer = TommiReviewer(config)

        diff_text = """diff --git a/src/ExtendedHolder.java b/src/ExtendedHolder.java
--- a/src/ExtendedHolder.java
+++ b/src/ExtendedHolder.java
@@ -190,3 +190,3 @@ public class ExtendedHolder {
     public boolean is(Holder<R> holder) {
-        return false;
+        return this.holder != null && this.holder.is(holder);
     }
"""
        parsed = parse_unified_diff(diff_text)
        self_retracted_body = (
            "Unnecessary `this.` qualification on `this.holder`... wait, the parameter shadows the field `holder`! "
            "Rule: 'ALWAYS verify parameter and local variable names in the method before suggesting the removal of this.. "
            "If a parameter or local variable shadows a field, this. is MANDATORY.' So this. is mandatory here! No issue."
        )
        raw_comment = {
            "path": "src/ExtendedHolder.java",
            "line": 192,
            "body": self_retracted_body,
            "severity": "SUGGESTION"
        }
        validated = reviewer._validate_comments([raw_comment], parsed)
        self.assertEqual(len(validated), 0, "Self-retracted comment concluding with 'No issue' must be discarded")

        # Test [DISMISSED] marker
        raw_dismissed = {
            "path": "src/ExtendedHolder.java",
            "line": 192,
            "body": "Checked this.holder vs holder param. Intentional shadowing. [DISMISSED]",
            "severity": "SUGGESTION"
        }
        validated_dismissed = reviewer._validate_comments([raw_dismissed], parsed)
        self.assertEqual(len(validated_dismissed), 0, "Comment ending with [DISMISSED] must be discarded")

        # Test actionable: False
        raw_not_actionable = {
            "path": "src/ExtendedHolder.java",
            "line": 192,
            "body": "Some observation that turned out not to be an issue",
            "severity": "SUGGESTION",
            "actionable": False
        }
        validated_not_actionable = reviewer._validate_comments([raw_not_actionable], parsed)
        self.assertEqual(len(validated_not_actionable), 0, "Comment with actionable: False must be discarded")

    def test_validate_comments_discards_identical_no_op_suggestions(self):
        from src.diff_parser import parse_unified_diff

        reviewer = TommiReviewer.__new__(TommiReviewer)
        reviewer.inspector = None

        diff_text = (
            "diff --git a/TommyLibServices.java b/TommyLibServices.java\n"
            "--- a/TommyLibServices.java\n"
            "+++ b/TommyLibServices.java\n"
            "@@ -10,4 +10,4 @@\n"
            "+        final T loadedService = ServiceLoader.load(clazz)\n"
            "+                .findFirst()\n"
            "+                .orElseThrow(() -> new IllegalStateException(\"Failed to load service for \" + clazz.getName()));\n"
            "+        return loadedService;\n"
        )
        parsed = parse_unified_diff(diff_text)

        # Comment proposing identical replacement to what line 12 already contains
        noop_comment = {
            "path": "TommyLibServices.java",
            "line": 12,
            "body": (
                "Throw an `IllegalStateException` rather than a `NullPointerException`.\n\n"
                "```suggestion\n"
                "                .orElseThrow(() -> new IllegalStateException(\"Failed to load service for \" + clazz.getName()));\n"
                "```"
            ),
            "severity": "WARNING",
        }

        validated = reviewer._validate_comments([noop_comment], parsed)
        self.assertEqual(
            len(validated), 0,
            "Comment proposing identical suggestion to target code must be discarded as no-op"
        )

        # Valid comment proposing different code
        diff_comment = {
            "path": "TommyLibServices.java",
            "line": 12,
            "body": (
                "Throw custom exception.\n\n"
                "```suggestion\n"
                "                .orElseThrow(() -> new ServiceLoadException(\"Failed to load service for \" + clazz.getName()));\n"
                "```"
            ),
            "severity": "WARNING",
        }
        validated_diff = reviewer._validate_comments([diff_comment], parsed)
        self.assertEqual(
            len(validated_diff), 1,
            "Comment proposing actual changes must NOT be discarded"
        )

    def test_verify_candidate_comments_filters_false_positives(self):
        from src.diff_parser import parse_unified_diff
        from src.rules_loader import LoadedRules

        config = TommiConfig(github_token="fake", gemini_api_key="fake", github_repository="owner/repo", pr_number=1)
        reviewer = TommiReviewer(config)

        candidate_comments = [
            {
                "path": "ExtendedHolder.java",
                "line": 197,
                "severity": "SUGGESTION",
                "body": "Unnecessary `this.` qualifiers on `this.holder`.",
                "is_valid_line": True,
            },
            {
                "path": "ItemHolder.java",
                "line": 42,
                "severity": "SUGGESTION",
                "body": "Constructor should be placed above static factories.",
                "is_valid_line": True,
            },
            {
                "path": "TommyLib.java",
                "line": 4,
                "severity": "WARNING",
                "body": "Method bodies, even when empty, should not be collapsed into a single line.",
                "is_valid_line": True,
            },
            {
                "path": "RegistrationService.java",
                "line": 15,
                "severity": "WARNING",
                "body": "createDataComponents should be simplified to only take String namespace.",
                "is_valid_line": True,
            },
            {
                "path": "FabricRegistrationService.java",
                "line": 41,
                "severity": "WARNING",
                "body": "Consider composing or delegating to FabricRegistrar.",
                "is_valid_line": True,
            },
            {
                "path": "TommyLibConstants.java",
                "line": 7,
                "severity": "SUGGESTION",
                "body": "Utility and constants classes should have a private constructor to prevent unintentional instantiation.",
                "is_valid_line": True,
            },
            {
                "path": "Registrar.java",
                "line": 158,
                "severity": "SUGGESTION",
                "body": "Unused lambda parameter `key`. In Java, when a lambda parameter is intentionally discarded or unused, name it `_` (unnamed variable in Java 21+).",
                "is_valid_line": True,
            },
            {
                "path": "BlockHolder.java",
                "line": 33,
                "severity": "SUGGESTION",
                "body": "Following our class layout conventions, static constructing helpers (such as `createBlock`) must be placed directly below the constructors (around line 25) and before instance methods like `toStack`.",
                "is_valid_line": True,
            },
            {
                "path": "RealBug.java",
                "line": 10,
                "severity": "CRITICAL",
                "body": "NullPointerException: player can be null on dedicated server.",
                "is_valid_line": True,
            },
        ]

        mock_verdicts = [
            {"index": 0, "keep": False, "reason": "Parameter shadows field, this. is mandatory"},
            {"index": 1, "keep": False, "reason": "Constructor is already above static factories"},
            {"index": 2, "keep": False, "reason": "Empty method on single line is enforced by Spotless"},
            {"index": 3, "keep": False, "reason": "SPI interface must retain ResourceKey parameter"},
            {"index": 4, "keep": False, "reason": "Delegation would break covariant return types"},
            {"index": 5, "keep": False, "reason": "Utility/constants classes have all-static members and do not need private constructors"},
            {"index": 6, "keep": False, "reason": "Java 21 does not support unnamed variables (_)"},
            {"index": 7, "keep": False, "reason": "createBlock is already directly below constructor; Javadoc and blank lines are not intervening members"},
            {"index": 8, "keep": True, "reason": "Genuine null safety bug"},
        ]

        with patch.object(reviewer, "_execute_review_generation", return_value=json.dumps(mock_verdicts)):
            rules = LoadedRules(base_rules={}, local_rules={})
            parsed = parse_unified_diff("diff --git a/RealBug.java b/RealBug.java\n+int x = 1;\n")
            verified = reviewer._verify_candidate_comments(
                candidate_comments,
                rules=rules,
                parsed_diff=parsed,
                preferred_model="gemini-2.5-flash",
            )

        self.assertEqual(len(verified), 1)
        self.assertEqual(verified[0]["path"], "RealBug.java")
        self.assertEqual(verified[0]["severity"], "CRITICAL")

    def test_verify_candidate_comments_fallback_on_model_error(self):
        from src.rules_loader import LoadedRules

        config = TommiConfig(github_token="fake", gemini_api_key="fake", github_repository="owner/repo", pr_number=1)
        reviewer = TommiReviewer(config)

        candidates = [
            {"path": "Test.java", "line": 5, "body": "Possible bug", "severity": "WARNING"}
        ]

        with patch.object(reviewer, "_execute_review_generation", side_effect=RuntimeError("API quota exhausted")):
            rules = LoadedRules(base_rules={}, local_rules={})
            verified = reviewer._verify_candidate_comments(candidates, rules=rules, parsed_diff=None)

        # Falls back gracefully to preserving candidate comments
        self.assertEqual(len(verified), 1)
        self.assertEqual(verified[0]["body"], "Possible bug")

    def test_verify_candidate_comments_disabled_via_config(self):
        from src.rules_loader import LoadedRules

        config = TommiConfig(
            github_token="fake",
            gemini_api_key="fake",
            github_repository="owner/repo",
            pr_number=1,
            enable_secondary_validation=False,
        )
        reviewer = TommiReviewer(config)

        candidates = [
            {"path": "Test.java", "line": 5, "body": "Issue", "severity": "WARNING"}
        ]

        with patch.object(reviewer, "_execute_review_generation") as mock_exec:
            rules = LoadedRules(base_rules={}, local_rules={})
            verified = reviewer._verify_candidate_comments(candidates, rules=rules, parsed_diff=None)
            mock_exec.assert_not_called()

        self.assertEqual(len(verified), 1)

    def test_verify_candidate_comments_empty_candidates(self):
        from src.rules_loader import LoadedRules

        config = TommiConfig(github_token="fake", gemini_api_key="fake", github_repository="owner/repo", pr_number=1)
        reviewer = TommiReviewer(config)

        with patch.object(reviewer, "_execute_review_generation") as mock_exec:
            rules = LoadedRules(base_rules={}, local_rules={})
            verified = reviewer._verify_candidate_comments([], rules=rules, parsed_diff=None)
            mock_exec.assert_not_called()

        self.assertEqual(verified, [])

    def test_review_diff_end_to_end_with_secondary_validation(self):
        config = TommiConfig(
            github_token="fake",
            gemini_api_key="fake",
            github_repository="owner/repo",
            pr_number=1,
            enable_secondary_validation=True,
        )
        reviewer = TommiReviewer(config)
        diff = "diff --git a/src/Foo.java b/src/Foo.java\n@@ -1,3 +1,3 @@\n+int a = 1;\n"

        primary_comments = [
            {"path": "src/Foo.java", "line": 1, "body": "Valid critical issue", "severity": "CRITICAL"},
            {"path": "src/Foo.java", "line": 1, "body": "False positive observation", "severity": "SUGGESTION"},
        ]
        audit_verdicts = [
            {"index": 0, "keep": True, "reason": "Confirmed bug"},
            {"index": 1, "keep": False, "reason": "False positive"},
        ]

        with patch.object(reviewer, "_execute_review_generation", side_effect=[
            json.dumps(primary_comments),
            json.dumps(audit_verdicts),
        ]), patch("src.reviewer.resolve_candidate_models", return_value=["gemini-2.5-flash"]):
            comments = reviewer.review_diff(diff)

        self.assertEqual(len(comments), 1)
        self.assertEqual(comments[0]["body"], "Valid critical issue")
        self.assertEqual(comments[0]["severity"], "CRITICAL")

    def test_secondary_validation_filters_unverified_return_type_hallucination(self):
        config = TommiConfig(
            github_token="fake",
            gemini_api_key="fake",
            github_repository="owner/repo",
            pr_number=1,
            enable_secondary_validation=True,
        )
        reviewer = TommiReviewer(config)
        diff = "diff --git a/src/Action.java b/src/Action.java\n@@ -1,3 +1,3 @@\n+Player p = context.level().getServer().getPlayerList().getPlayer(uuid);\n"

        primary_comments = [
            {
                "path": "src/Action.java",
                "line": 1,
                "body": "context.level() returns a Level where getServer() returns null on client side. Potential NullPointerException.",
                "severity": "CRITICAL",
            }
        ]
        audit_verdicts = [
            {
                "index": 0,
                "keep": False,
                "reason": "Reviewer assumed context.level() returns Level without verifying return type from class definition. Speculative NPE warning rejected.",
            }
        ]

        with patch.object(reviewer, "_execute_review_generation", side_effect=[
            json.dumps(primary_comments),
            json.dumps(audit_verdicts),
        ]), patch("src.reviewer.resolve_candidate_models", return_value=["gemini-2.5-flash"]):
            comments = reviewer.review_diff(diff)

        self.assertEqual(len(comments), 0)

    def test_secondary_validation_filters_get_or_create_npe_hallucination(self):
        config = TommiConfig(
            github_token="fake",
            gemini_api_key="fake",
            github_repository="owner/repo",
            pr_number=1,
            enable_secondary_validation=True,
        )
        reviewer = TommiReviewer(config)
        diff = "diff --git a/src/Action.java b/src/Action.java\n@@ -1,3 +1,3 @@\n+CustomizationData data = player.getData(MIRACULOUSES).get(miraculous).customizationData();\n"

        primary_comments = [
            {
                "path": "src/Action.java",
                "line": 1,
                "body": "Calling .customizationData() directly on the result of get(miraculous) is unsafe because get(miraculous) can return null, leading to a NullPointerException.",
                "severity": "CRITICAL",
            }
        ]
        audit_verdicts = [
            {
                "index": 0,
                "keep": False,
                "reason": "Reviewer assumed .get(miraculous) returns null without verifying contract; container get methods often implement getOrCreate (computeIfAbsent). Speculative NPE warning rejected.",
            }
        ]

        with patch.object(reviewer, "_execute_review_generation", side_effect=[
            json.dumps(primary_comments),
            json.dumps(audit_verdicts),
        ]), patch("src.reviewer.resolve_candidate_models", return_value=["gemini-2.5-flash"]):
            comments = reviewer.review_diff(diff)

        self.assertEqual(len(comments), 0)

    def test_secondary_validation_filters_mutually_exclusive_calls_hallucination(self):
        config = TommiConfig(
            github_token="fake",
            gemini_api_key="fake",
            github_repository="owner/repo",
            pr_number=1,
            enable_secondary_validation=True,
        )
        reviewer = TommiReviewer(config)
        diff = "diff --git a/src/Holder.java b/src/Holder.java\n@@ -1,10 +1,10 @@\n+if (!stack.isStackable()) {\n+    for (BoundInventorySlot slot : getDirectSlots()) return true;\n+    return false;\n+}\n+for (BoundInventorySlot slot : getDirectSlots()) {\n"

        primary_comments = [
            {
                "path": "src/Holder.java",
                "line": 5,
                "body": "Calling getDirectSlots() repeatedly triggers redundant allocations. Extract getDirectSlots() into a local variable.",
                "severity": "WARNING",
            }
        ]
        audit_verdicts = [
            {
                "index": 0,
                "keep": False,
                "reason": "getDirectSlots() is called in mutually exclusive branches separated by an early return; only one call can ever execute per invocation. Speculative redundant call warning rejected.",
            }
        ]

        with patch.object(reviewer, "_execute_review_generation", side_effect=[
            json.dumps(primary_comments),
            json.dumps(audit_verdicts),
        ]), patch("src.reviewer.resolve_candidate_models", return_value=["gemini-2.5-flash"]):
            comments = reviewer.review_diff(diff)

        self.assertEqual(len(comments), 0)

    def test_secondary_validation_retries_transient_503_error(self):
        config = TommiConfig(
            github_token="fake",
            gemini_api_key="fake",
            github_repository="owner/repo",
            pr_number=1,
            enable_secondary_validation=True,
        )
        reviewer = TommiReviewer(config)
        diff = "diff --git a/src/Test.java b/src/Test.java\n@@ -1,2 +1,2 @@\n+int x = 1;\n"

        primary_comments = [
            {
                "path": "src/Test.java",
                "line": 1,
                "body": "Valid critical bug",
                "severity": "CRITICAL",
            }
        ]
        audit_verdicts = [
            {
                "index": 0,
                "keep": True,
                "reason": "Legitimate bug",
            }
        ]

        with patch.object(reviewer, "_execute_review_generation", side_effect=[
            json.dumps(primary_comments),
            Exception("503 UNAVAILABLE: This model is currently experiencing high demand."),
            json.dumps(audit_verdicts),
        ]), patch("src.reviewer.resolve_candidate_models", return_value=["gemini-2.5-flash"]), patch("src.reviewer.time.sleep"):
            comments = reviewer.review_diff(diff)

        self.assertEqual(len(comments), 1)
        self.assertEqual(comments[0]["body"], "Valid critical bug")

    def test_parse_and_repair_json_malformed_suggestion_key(self):
        """
        Verifies that when a model outputs malformed GitHub suggestions treating
        ```suggestion": " as a JSON pseudo-key inside the body property,
        _parse_and_repair_json repairs the syntax and parses the comments cleanly.
        """
        config = TommiConfig(github_token="fake", gemini_api_key="fake", github_repository="owner/repo", pr_number=1)
        reviewer = TommiReviewer(config)

        raw_malformed = (
            '[\n'
            '  {\n'
            '    "path": "src/main/java/dev/thomasglasser/mineraculous/api/world/level/storage/loot/MineraculousLootContextParamSets.java",\n'
            '    "line": 15,\n'
            '    "severity": "SUGGESTION",\n'
            '    "target_code": "    /**",\n'
            '    "body": "In Java 23+ (Minecraft 26.1+), markdown documentation comments (///) are the new standard conventions instead of legacy block comments (/** */). Please use markdown documentation comments here to adhere to the project style guide.\\n\\n```suggestion": "    /// The static registry of loot context parameter sets defined by Mineraculous.\\n```",\n'
            '    "actionable": true\n'
            '  }\n'
            ']'
        )

        parsed = reviewer._parse_and_repair_json(raw_malformed)
        self.assertEqual(len(parsed), 1)
        comment = parsed[0]
        self.assertEqual(comment["line"], 15)
        self.assertEqual(comment["severity"], "SUGGESTION")
        self.assertIn("```suggestion", comment["body"])
        self.assertIn("/// The static registry", comment["body"])
        self.assertTrue(comment["body"].endswith("```"))
        self.assertTrue(comment["actionable"])

    def test_parse_and_repair_json_separate_suggestion_keys(self):
        """
        Verifies that if an AI model outputs 'suggestion' or '```suggestion' as a separate JSON key,
        _parse_and_repair_json normalizes and appends it to 'body'.
        """
        config = TommiConfig(github_token="fake", gemini_api_key="fake", github_repository="owner/repo", pr_number=1)
        reviewer = TommiReviewer(config)

        raw_json = json.dumps([
            {
                "path": "src/Foo.java",
                "line": 10,
                "severity": "SUGGESTION",
                "body": "Prefer fastutil collection.",
                "suggestion": "ObjectArrayList<String> list = new ObjectArrayList<>();"
            },
            {
                "path": "src/Bar.java",
                "line": 20,
                "severity": "SUGGESTION",
                "body": "Use new Javadoc syntax.",
                "```suggestion": "/// Static constant."
            }
        ])

        parsed = reviewer._parse_and_repair_json(raw_json)
        self.assertEqual(len(parsed), 2)

        self.assertIn("```suggestion\nObjectArrayList<String>", parsed[0]["body"])
        self.assertNotIn("suggestion", parsed[0])

        self.assertIn("```suggestion\n/// Static constant.", parsed[1]["body"])
        self.assertNotIn("```suggestion", parsed[1])

    def test_parse_and_repair_json_unclosed_suggestion_block(self):
        """
        Verifies that if an AI model outputs an unclosed suggestion block,
        _parse_and_repair_json cleanly appends closing backticks.
        """
        config = TommiConfig(github_token="fake", gemini_api_key="fake", github_repository="owner/repo", pr_number=1)
        reviewer = TommiReviewer(config)

        raw_json = json.dumps([
            {
                "path": "src/Foo.java",
                "line": 10,
                "severity": "SUGGESTION",
                "body": "Improve code style.\n\n```suggestion\nint x = 2;"
            }
        ])

        parsed = reviewer._parse_and_repair_json(raw_json)
        self.assertEqual(len(parsed), 1)
        self.assertTrue(parsed[0]["body"].endswith("\n```"))

    @patch("src.reviewer.time.sleep")
    @patch("src.reviewer.requests.get")
    def test_review_pr_fast_failover_on_504_timeout(self, mock_requests_get, mock_sleep):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = "diff --git a/src/Test.java b/src/Test.java\n@@ -1,1 +1,2 @@\n+int x = 1;\n"
        mock_requests_get.return_value = mock_resp

        config = TommiConfig(
            github_token="ghp_fake",
            gemini_api_key="fake_key",
            github_repository="test/repo",
            pr_number=1,
            model_name="auto",
            enable_secondary_validation=False,
        )

        with patch("src.reviewer.genai.Client") as mock_client_cls, \
             patch("src.reviewer.resolve_candidate_models", return_value=["gemini-4-hydrogen", "gemini-3.8-flash"]):
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client

            timeout_err = Exception("504 DEADLINE_EXCEEDED: Deadline expired before operation could complete.")
            success_resp = MagicMock()
            success_resp.text = json.dumps([{"path": "src/Test.java", "line": 1, "body": "Recovered", "severity": "WARNING"}])
            mock_client.models.generate_content.side_effect = [timeout_err, success_resp]

            reviewer = TommiReviewer(config)
            comments = reviewer.review_pr("Test PR", "Desc", "https://api.github.com/repos/test/repo/pulls/1")

            self.assertEqual(len(comments), 1)
            self.assertEqual(comments[0]["body"], "Recovered")
            # Model 1 timed out once and failed over immediately to Model 2
            self.assertEqual(mock_client.models.generate_content.call_count, 2)

    @patch("src.reviewer.time.sleep")
    @patch("src.reviewer.requests.get")
    def test_review_pr_all_504_timeout_on_batch_1_raises_high_demand(self, mock_requests_get, mock_sleep):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = "diff --git a/src/Test.java b/src/Test.java\n@@ -1,1 +1,2 @@\n+int x = 1;\n"
        mock_requests_get.return_value = mock_resp

        config = TommiConfig(
            github_token="ghp_fake",
            gemini_api_key="fake_key",
            github_repository="test/repo",
            pr_number=1,
            model_name="auto",
        )

        with patch("src.reviewer.genai.Client") as mock_client_cls, \
             patch("src.reviewer.resolve_candidate_models", return_value=["gemini-4-hydrogen", "gemini-3.8-flash"]):
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client
            mock_client.models.generate_content.side_effect = Exception(
                "504 DEADLINE_EXCEEDED: Deadline expired before operation could complete."
            )

            reviewer = TommiReviewer(config)
            with self.assertRaises(HighDemandException):
                reviewer.review_pr("Test PR", "Desc", "https://api.github.com/repos/test/repo/pulls/1")

    @patch("src.reviewer.time.sleep")
    @patch("src.reviewer.time.monotonic")
    def test_review_diff_wall_clock_budget_skips_pass_2_and_preserves_partial(self, mock_monotonic, mock_sleep):
        config = TommiConfig(
            github_token="ghp_fake",
            gemini_api_key="fake_key",
            github_repository="test/repo",
            pr_number=1,
            model_name="auto",
            max_review_seconds=660,
            enable_secondary_validation=True,
        )

        with patch("src.reviewer.split_diff_into_batches") as mock_split, \
             patch("src.reviewer.genai.Client") as mock_client_cls, \
             patch("src.reviewer.resolve_candidate_models", return_value=["gemini-4-hydrogen"]):
            mock_split.return_value = [
                "diff --git a/src/File1.java b/src/File1.java\n--- a/src/File1.java\n+++ b/src/File1.java\n@@ -1,2 +1,3 @@\n public class File1 {\n+    int a = 1;\n }\n",
                "diff --git a/src/File2.java b/src/File2.java\n--- a/src/File2.java\n+++ b/src/File2.java\n@@ -1,2 +1,3 @@\n public class File2 {\n+    int b = 2;\n }\n",
                "diff --git a/src/File3.java b/src/File3.java\n--- a/src/File3.java\n+++ b/src/File3.java\n@@ -1,2 +1,3 @@\n public class File3 {\n+    int c = 3;\n }\n",
            ]

            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client

            # Start at t=0.0 (deadline=660.0); once 2 generate_content calls happen, jump to t=645.0 (15s left)
            mock_monotonic.side_effect = lambda: 645.0 if mock_client.models.generate_content.call_count >= 2 else 0.0

            resp1 = MagicMock()
            resp1.text = json.dumps([{"path": "src/File1.java", "line": 2, "body": "Issue 1", "severity": "WARNING"}])
            timeout_err = Exception("504 DEADLINE_EXCEEDED: Deadline expired before operation could complete.")
            mock_client.models.generate_content.side_effect = [resp1, timeout_err]

            reviewer = TommiReviewer(config)
            comments = reviewer.review_diff("dummy")

            self.assertEqual(len(comments), 1)
            self.assertEqual(comments[0]["path"], "src/File1.java")
            self.assertIn("src/File2.java", reviewer.unreviewed_files)
            self.assertIn("src/File3.java", reviewer.unreviewed_files)
            # Only Batch 1 + Batch 2 attempt 0 were called; Batch 3, Pass 2, and verification were skipped
            self.assertEqual(mock_client.models.generate_content.call_count, 2)

    @patch("src.reviewer.time.sleep")
    def test_review_diff_emits_progress_only_for_multi_batch(self, mock_sleep):
        config = TommiConfig(
            github_token="ghp_fake",
            gemini_api_key="fake_key",
            github_repository="test/repo",
            pr_number=1,
            model_name="auto",
            enable_secondary_validation=True,
        )

        # 1. Single-batch diff should NOT emit progress comments
        single_updates = []
        with patch("src.reviewer.split_diff_into_batches") as mock_split, \
             patch("src.reviewer.genai.Client") as mock_client_cls, \
             patch("src.reviewer.resolve_candidate_models", return_value=["gemini-4-hydrogen"]):
            mock_split.return_value = [
                "diff --git a/src/File1.java b/src/File1.java\n--- a/src/File1.java\n+++ b/src/File1.java\n@@ -1,2 +1,3 @@\n public class File1 {\n+    int a = 1;\n }\n",
            ]
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client
            resp = MagicMock()
            resp.text = "[]"
            mock_client.models.generate_content.return_value = resp

            reviewer = TommiReviewer(config)
            reviewer.review_diff("dummy", progress_callback=single_updates.append)
            self.assertEqual(single_updates, [])

        # 2. Multi-batch diff emits Batch 1, Batch 2, and Final Verification progress updates
        multi_updates = []
        with patch("src.reviewer.split_diff_into_batches") as mock_split, \
             patch("src.reviewer.genai.Client") as mock_client_cls, \
             patch("src.reviewer.resolve_candidate_models", return_value=["gemini-4-hydrogen"]):
            mock_split.return_value = [
                "diff --git a/src/File1.java b/src/File1.java\n--- a/src/File1.java\n+++ b/src/File1.java\n@@ -1,2 +1,3 @@\n public class File1 {\n+    int a = 1;\n }\n",
                "diff --git a/src/File2.java b/src/File2.java\n--- a/src/File2.java\n+++ b/src/File2.java\n@@ -1,2 +1,3 @@\n public class File2 {\n+    int b = 2;\n }\n",
            ]
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client
            resp1 = MagicMock()
            resp1.text = json.dumps([{"path": "src/File1.java", "line": 2, "body": "Issue 1", "severity": "WARNING"}])
            resp2 = MagicMock()
            resp2.text = "[]"
            verdict = MagicMock()
            verdict.text = json.dumps([{"index": 0, "keep": True, "reason": "Valid"}])
            mock_client.models.generate_content.side_effect = [resp1, resp2, verdict]

            reviewer = TommiReviewer(config)
            reviewer.review_diff("dummy", progress_callback=multi_updates.append)

            self.assertEqual(len(multi_updates), 3)
            self.assertEqual(multi_updates[0]["phase"], "Pass 1")
            self.assertIn("Batch 1/2", multi_updates[0]["detail"])
            self.assertEqual(multi_updates[0]["progress_ratio"], 0.0)
            self.assertEqual(multi_updates[1]["phase"], "Pass 1")
            self.assertIn("Batch 2/2", multi_updates[1]["detail"])
            self.assertGreater(multi_updates[1]["progress_ratio"], 0.0)
            self.assertEqual(multi_updates[2]["phase"], "Final Verification")
            self.assertEqual(multi_updates[2]["progress_ratio"], 0.92)

    def test_verify_candidate_comments_uses_verdict_schema_and_respects_cooldowns(self):
        import time
        from src.reviewer import VerificationVerdictItem
        from src.rules_loader import LoadedRules
        from src.diff_parser import parse_unified_diff

        config = TommiConfig(
            github_token="fake",
            gemini_api_key="fake",
            github_repository="owner/repo",
            pr_number=1,
            enable_secondary_validation=True,
        )
        reviewer = TommiReviewer(config)
        diff = (
            "diff --git a/src/Touched.java b/src/Touched.java\n"
            "@@ -1,2 +1,3 @@\n+int a = 1;\n"
            "diff --git a/src/Untouched.java b/src/Untouched.java\n"
            "@@ -1,2 +1,3 @@\n+int b = 2;\n"
        )
        parsed = parse_unified_diff(diff)
        candidates = [{"path": "src/Touched.java", "line": 1, "severity": "WARNING", "body": "Check a"}]
        rules = LoadedRules(base_rules={"core": "core rule", "java": "java rule"}, local_rules={})

        with patch.object(reviewer, "_execute_review_generation", return_value=json.dumps([
            {"index": 0, "keep": False, "reason": "Rejected"}
        ])) as mock_exec:
            verified = reviewer._verify_candidate_comments(
                candidates,
                rules=rules,
                parsed_diff=parsed,
                preferred_model="gemini-4-hydrogen",
                candidate_models=["gemini-helium", "gemini-4-hydrogen", "gemini-3.8-flash"],
                model_cooldowns={"gemini-helium": time.time() + 120},
            )

        self.assertEqual(verified, [])
        mock_exec.assert_called_once()
        # Preferred non-cooling model must be chosen over cooled-down gemini-helium
        self.assertEqual(mock_exec.call_args.args[0], "gemini-4-hydrogen")
        # Must use VerificationVerdictItem schema and pass rules via system_instruction
        self.assertEqual(mock_exec.call_args.kwargs["response_schema"], list[VerificationVerdictItem])
        self.assertIn("core rule", mock_exec.call_args.kwargs["system_instruction"])
        # Fallback diff context must only include touched files
        prompt_arg = mock_exec.call_args.args[1]
        self.assertIn("src/Touched.java", prompt_arg)
        self.assertNotIn("src/Untouched.java", prompt_arg)

    @patch("src.reviewer.genai.Client")
    def test_execute_review_generation_sets_thinking_level_and_system_instruction(self, mock_client_cls):
        from src.reviewer import VerificationVerdictItem

        mock_client = MagicMock()
        mock_client_cls.return_value = mock_client
        mock_resp = MagicMock()
        mock_resp.candidates = []
        mock_resp.text = "[]"
        mock_client.models.generate_content.return_value = mock_resp

        config = TommiConfig(
            github_token="fake",
            gemini_api_key="fake",
            github_repository="owner/repo",
            pr_number=1,
            thinking_level="high",
        )
        reviewer = TommiReviewer(config)
        reviewer._execute_review_generation(
            "gemini-helium",
            "audit prompt",
            enable_tools=False,
            system_instruction="sys rules",
            response_schema=list[VerificationVerdictItem],
        )
        cfg = mock_client.models.generate_content.call_args.kwargs["config"]
        self.assertEqual(cfg.system_instruction, "sys rules")
        self.assertEqual(cfg.response_schema, list[VerificationVerdictItem])
        self.assertEqual(cfg.thinking_config.thinking_level.value, "HIGH")
