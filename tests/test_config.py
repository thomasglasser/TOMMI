import os
import unittest
from unittest.mock import patch
from src.config import TommiConfig

class TestConfig(unittest.TestCase):
    @patch.dict(os.environ, {
        "GITHUB_TOKEN": "ghp_test123",
        "GEMINI_API_KEY": "gemini_test456",
        "GITHUB_REPOSITORY": "thomasglasser/Mineraculous",
        "PR_NUMBER": "42",
        "COMMENT_ID": "1001",
        "COMMENT_BODY": "/tommi review",
    })
    def test_valid_config_from_env_defaults(self):
        cfg = TommiConfig.from_env()
        self.assertEqual(cfg.github_token, "ghp_test123")
        self.assertEqual(cfg.gemini_api_key, "gemini_test456")
        self.assertEqual(cfg.github_repository, "thomasglasser/Mineraculous")
        self.assertEqual(cfg.pr_number, 42)
        self.assertEqual(cfg.comment_id, 1001)
        self.assertEqual(cfg.comment_body, "/tommi review")
        self.assertEqual(cfg.model_name, "auto")
        self.assertEqual(cfg.tommi_repo.lower(), "thomasglasser/tommi")
        self.assertEqual(cfg.thinking_level, "high")
        self.assertIsNone(cfg.max_inline_comments)

    @patch.dict(os.environ, {
        "GITHUB_TOKEN": "ghp_test123",
        "TOMMI_REVIEW_API_KEY": "review_key_1",
        "TOMMI_FEEDBACK_API_KEY": "feedback_key_2",
        "TOMMI_MERGE_API_KEY": "merge_key_3",
        "GITHUB_REPOSITORY": "thomasglasser/Mineraculous",
        "PR_NUMBER": "42",
    })
    def test_dedicated_operation_keys(self):
        cfg = TommiConfig.from_env()
        self.assertEqual(cfg.get_key_for_operation("review"), "review_key_1")
        self.assertEqual(cfg.get_key_for_operation("feedback"), "feedback_key_2")
        self.assertEqual(cfg.get_key_for_operation("merge"), "merge_key_3")

    @patch.dict(os.environ, {
        "GITHUB_TOKEN": "ghp_test123",
        "GEMINI_API_KEY": "gemini_test456",
        "GITHUB_REPOSITORY": "thomasglasser/Mineraculous",
        "PR_NUMBER": "42",
        "MAX_INLINE_COMMENTS": "50",
    })
    def test_custom_max_inline_comments(self):
        cfg = TommiConfig.from_env()
        self.assertEqual(cfg.max_inline_comments, 50)

    @patch.dict(os.environ, {
        "GITHUB_TOKEN": "ghp_test123",
        "GEMINI_API_KEY": "gemini_test456",
        "GITHUB_REPOSITORY": "thomasglasser/Mineraculous",
        "PR_NUMBER": "42",
        "THINKING_LEVEL": "medium",
    })
    def test_custom_thinking_level(self):
        cfg = TommiConfig.from_env()
        self.assertEqual(cfg.thinking_level, "medium")

    @patch.dict(os.environ, {
        "GITHUB_TOKEN": "ghp_test123",
        "GEMINI_API_KEY": "gemini_test456",
        "GITHUB_REPOSITORY": "thomasglasser/Mineraculous",
        "PR_NUMBER": "42",
        "THINKING_LEVEL": "invalid-level",
    })
    def test_invalid_thinking_level_defaults_to_high(self):
        cfg = TommiConfig.from_env()
        self.assertEqual(cfg.thinking_level, "high")

    @patch.dict(os.environ, {
        "APP_ID": "123456",
        "PRIVATE_KEY": "fake_pem_key",
        "GEMINI_API_KEY": "gemini_test456",
        "GITHUB_REPOSITORY": "thomasglasser/Mineraculous",
        "PR_NUMBER": "42",
    })
    def test_valid_config_with_app_auth(self):
        cfg = TommiConfig.from_env()
        self.assertEqual(cfg.app_id, "123456")
        self.assertEqual(cfg.private_key, "fake_pem_key")
        self.assertIsNone(cfg.github_token)

    @patch.dict(os.environ, {}, clear=True)
    def test_missing_config_raises(self):
        with self.assertRaises(ValueError):
            TommiConfig.from_env()

if __name__ == "__main__":
    unittest.main()
