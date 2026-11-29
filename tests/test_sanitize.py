"""Tests for the outbound GitHub query privacy firewall."""

from __future__ import annotations

import unittest

from hubbahubba.sanitize import normalize_language, sanitize_queries


class TestSanitize(unittest.TestCase):
    def test_blocks_private_paths_secrets_hosts_and_private_repos(self) -> None:
        local_ids = {
            "/Users/alice/work/acme-billing-v2",
            "acme-billing-v2",
            "/Users/alice/git/oss/mlx-serve",
            "mlx-serve",
        }
        raw_queries = [
            {"query": "mlx kv cache prefix", "language": "py", "reason_id": "prob-1"},
            {"query": "react virtual grid drag", "language": "TypeScript", "reason_id": "prob-2"},
            {"query": "/Users/alice/work/secret", "language": "python"},
            {"query": "acme-billing-v2 webhook retry", "language": "python"},
            {"query": "acme billing v2 webhook retry", "language": "python"},
            {"query": "box.tail00000.ts.net inference", "language": "python"},
            {"query": "debug user@example.com auth", "language": "python"},
            {"query": "ghp_1234567890abcdef1234567890", "language": "python"},
            {"query": "user:exampleuser autodream", "language": "shell"},
            {"query": "https://internal.corp/docs", "language": "python"},
            {"query": "alice dotfiles", "language": "shell"},
            {"query": "192.168.1.42 metrics", "language": "go"},
            {"query": "a1b2c3d4e5f6 session crash", "language": "python"},
            {"query": "secretclient webhook retry", "language": "python"},
            # Duplicate of first query (case-insensitive)
            {"query": "MLX KV Cache Prefix", "language": "python"},
        ]

        result = sanitize_queries(
            raw_queries,
            local_ids,
            extra_blocked={"alice", "secretclient"},
            max_queries=8,
        )

        self.assertEqual(len(result.accepted), 2)
        self.assertEqual(result.accepted[0].query, "mlx kv cache prefix")
        self.assertEqual(result.accepted[0].language, "python")
        self.assertEqual(result.accepted[1].query, "react virtual grid drag")
        self.assertEqual(result.accepted[1].language, "typescript")
        self.assertEqual(len(result.rejected), 12)

    def test_common_words_and_public_vendors_not_overblocked(self) -> None:
        local_ids = {
            "/Users/dev/work/acme-catalog-portal",
            "/Users/dev/git/nginx",
            "/Users/dev/git/nginx-configs",
            "/Users/dev/git/oss/mlx-serve",
            "/Users/dev/git/oss/react-grid-layout",
        }
        result = sanitize_queries(
            [
                {"query": "postgres faceted catalog search index", "language": "sql"},
                {"query": "nginx reverse proxy cache tuning", "language": "shell"},
                {"query": "mlx speculative decoding", "language": "python"},
                {"query": "react grid layout virtualization", "language": "typescript"},
                # Exact local compound repo slug itself is still blocked
                {"query": "mlx-serve benchmark", "language": "python"},
                {"query": "acme-catalog-portal search", "language": "sql"},
            ],
            local_ids,
        )
        accepted_queries = [q.query for q in result.accepted]
        self.assertIn("postgres faceted catalog search index", accepted_queries)
        self.assertIn("nginx reverse proxy cache tuning", accepted_queries)
        self.assertIn("mlx speculative decoding", accepted_queries)
        self.assertIn("react grid layout virtualization", accepted_queries)
        self.assertNotIn("mlx-serve benchmark", accepted_queries)
        self.assertNotIn("acme-catalog-portal search", accepted_queries)

    def test_normalize_language(self) -> None:
        self.assertEqual(normalize_language("ts"), "typescript")
        self.assertEqual(normalize_language("C++"), "c++")
        self.assertIsNone(normalize_language("my-private-dsl"))


if __name__ == "__main__":
    unittest.main()
