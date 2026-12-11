import json
import unittest
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

import release_gate
from release_gate import (
    GateError,
    GitHubAPI,
    REQUIRED_RELEASE_JOBS,
    TransientGitHubAPIError,
    validate_release,
)


SOURCE_SHA = "a" * 40
PR_HEAD_SHA = "b" * 40
RELEASE_PATH = ".github/workflows/release-ci.yml"
MAIN_RUN_ID = 110
PR_RUN_ID = 210
CANONICAL_WORKFLOW_ID = 1
SPOOF_WORKFLOW_ID = 2
OWNER_LOGIN = "hiroyuki9614"
SOLO_REVIEW_MARKER = "BELIB-SOLO-REVIEW v1"
SOLO_RELEASE_MARKER = "BELIB-SOLO-RELEASE v1"
SOLO_REVOKE_MARKER = "BELIB-SOLO-REVOKE v1"


def structured_comment(
    marker,
    payload,
    comment_id,
    *,
    created_at="2026-11-02T00:00:00Z",
    updated_at=None,
    user=None,
    author_association="OWNER",
):
    return {
        "id": comment_id,
        "body": f"{marker}\n{json.dumps(payload, sort_keys=True, separators=(',', ':'))}",
        "created_at": created_at,
        "updated_at": updated_at if updated_at is not None else created_at,
        "user": user or {"login": OWNER_LOGIN, "type": "User"},
        "author_association": author_association,
    }


def solo_comments(*, head_sha=PR_HEAD_SHA, review_comment_id=501, release_comment_id=502):
    review_payload = {
        "evidence_sha256": "c" * 64,
        "head_sha": head_sha,
        "pr": 70,
        "repository": "hiroyuki9614/book_library",
        "result": "PASS",
        "review_session": "independent-session-20261103",
        "review_type": "independent-ai",
        "unresolved_high_findings": 0,
    }
    release_payload = {
        "decision": "RELEASE",
        "head_sha": head_sha,
        "pr": 70,
        "repository": "hiroyuki9614/book_library",
        "review_comment_id": review_comment_id,
    }
    return [
        structured_comment(
            SOLO_REVIEW_MARKER,
            review_payload,
            review_comment_id,
            created_at="2026-11-01T23:58:00Z",
        ),
        structured_comment(
            SOLO_RELEASE_MARKER,
            release_payload,
            release_comment_id,
            created_at="2026-11-01T23:59:00Z",
        ),
    ]


class FakeAPI:
    repository = "hiroyuki9614/book_library"

    def __init__(self):
        self.main_run = {
            "id": MAIN_RUN_ID,
            "workflow_id": 1,
            "path": RELEASE_PATH,
            "event": "push",
            "head_branch": "main",
            "head_sha": SOURCE_SHA,
            "status": "completed",
            "conclusion": "success",
            "run_number": 11,
            "run_attempt": 1,
        }
        self.pr_run = {
            "id": PR_RUN_ID,
            "workflow_id": 1,
            "path": RELEASE_PATH,
            "event": "pull_request",
            "head_branch": "codex/cd-test",
            "head_sha": PR_HEAD_SHA,
            "status": "completed",
            "conclusion": "success",
            "run_number": 21,
            "run_attempt": 1,
        }
        self.canonical_workflow = {
            "id": CANONICAL_WORKFLOW_ID,
            "path": RELEASE_PATH,
        }
        self.repository_info = {
            "full_name": self.repository,
            "owner": {"login": OWNER_LOGIN, "type": "User"},
        }
        self.main_runs = [self.main_run]
        self.pr_runs = [self.pr_run]
        self.pull_summary = {
            "number": 70,
            "state": "closed",
            "merged_at": "2026-11-02T00:00:00Z",
            "merge_commit_sha": SOURCE_SHA,
            "base": {"ref": "main", "repo": {"full_name": self.repository}},
            "head": {"ref": "codex/cd-test", "sha": PR_HEAD_SHA},
            "user": {"login": "author", "type": "User"},
            "author_association": "CONTRIBUTOR",
        }
        self.pull = {
            "number": 70,
            "state": "closed",
            "merged_at": "2026-11-02T00:00:00Z",
            "merge_commit_sha": SOURCE_SHA,
            "base": {"ref": "main", "repo": {"full_name": self.repository}},
            "head": {"ref": "codex/cd-test", "sha": PR_HEAD_SHA},
            "user": {"login": "author", "type": "User"},
            "author_association": "CONTRIBUTOR",
            "merged_by": {"login": OWNER_LOGIN, "type": "User"},
        }
        self.detail_requests = []
        self.reviews = [
            {
                "user": {"login": "reviewer"},
                "state": "APPROVED",
                "commit_id": PR_HEAD_SHA,
                "submitted_at": "2026-11-01T23:00:00Z",
                "author_association": "COLLABORATOR",
            }
        ]
        self.main_jobs = {name: "success" for name in REQUIRED_RELEASE_JOBS}
        self.pr_jobs = {name: "success" for name in REQUIRED_RELEASE_JOBS}
        self.run_jobs = {MAIN_RUN_ID: self.main_jobs, PR_RUN_ID: self.pr_jobs}
        self.comments = []

    def get(self, path):
        if path == f"/repos/{self.repository}":
            return self.repository_info
        if path == f"/repos/{self.repository}/actions/workflows/release-ci.yml":
            return self.canonical_workflow
        if path == f"/repos/{self.repository}/git/ref/heads/main":
            return {"object": {"sha": SOURCE_SHA}}
        if "/actions/runs?" in path and "event=push" in path:
            return {"workflow_runs": self.main_runs}
        if "/actions/runs/" in path and path.endswith("/jobs?per_page=100"):
            run_id = int(path.split("/actions/runs/", 1)[1].split("/", 1)[0])
            jobs = self.run_jobs.get(run_id, {})
            return {"jobs": [{"name": name, "conclusion": result} for name, result in jobs.items()]}
        if f"/commits/{SOURCE_SHA}/pulls?" in path:
            return [self.pull_summary]
        if path == f"/repos/{self.repository}/pulls/70":
            self.detail_requests.append(path)
            return self.pull
        if f"/pulls/70/reviews?" in path:
            page = int(parse_qs(urlsplit(path).query).get("page", ["1"])[0])
            start = (page - 1) * 100
            return self.reviews[start : start + 100]
        if f"/issues/70/comments?" in path:
            page = int(parse_qs(urlsplit(path).query).get("page", ["1"])[0])
            start = (page - 1) * 100
            return self.comments[start : start + 100]
        if "/actions/runs?" in path and "event=pull_request" in path:
            return {"workflow_runs": self.pr_runs}
        raise AssertionError(f"Unexpected API request: {path}")


class ReleaseGateTests(unittest.TestCase):
    def test_github_api_classifies_only_supported_transient_failures(self):
        failures = [
            HTTPError("https://api.github.com", 429, "synthetic", {}, None),
            HTTPError("https://api.github.com", 503, "synthetic", {}, None),
            URLError("synthetic connection failure"),
        ]
        for failure in failures:
            with self.subTest(failure=type(failure).__name__):
                with patch.object(release_gate, "urlopen", side_effect=failure):
                    with self.assertRaises(TransientGitHubAPIError):
                        GitHubAPI(token="synthetic").get("/synthetic")

    def test_github_api_keeps_permanent_http_failure_terminal(self):
        failure = HTTPError("https://api.github.com", 403, "synthetic", {}, None)
        with patch.object(release_gate, "urlopen", side_effect=failure):
            with self.assertRaises(GateError) as raised:
                GitHubAPI(token="synthetic").get("/synthetic")
        self.assertNotIsInstance(raised.exception, TransientGitHubAPIError)

    def test_accepts_exact_main_sha_with_green_pr_and_merge_gates(self):
        api = FakeAPI()
        proof = validate_release(api, SOURCE_SHA, expected_main_run_id=MAIN_RUN_ID)
        self.assertEqual(
            proof,
            {
                "source_sha": SOURCE_SHA,
                "main_run_id": MAIN_RUN_ID,
                "pr_number": 70,
                "pr_head_sha": PR_HEAD_SHA,
            },
        )
        self.assertNotIn("merged_by", api.pull_summary)
        self.assertEqual(api.detail_requests, [f"/repos/{api.repository}/pulls/70"])

    def test_rejects_non_positive_or_non_integer_summary_pr_number_before_detail_fetch(self):
        for number in (0, -1, True, "70", "70/other"):
            with self.subTest(number=number):
                api = FakeAPI()
                api.pull_summary["number"] = number
                with self.assertRaisesRegex(GateError, "merged PR identity"):
                    validate_release(api, SOURCE_SHA)
                self.assertEqual(api.detail_requests, [])

    def test_rejects_missing_pull_request_detail(self):
        api = FakeAPI()
        api.pull = None

        with self.assertRaisesRegex(GateError, "pull-request detail"):
            validate_release(api, SOURCE_SHA)

    def test_rejects_inconsistent_pull_request_detail(self):
        cases = (
            ("number", 71, "pull-request detail PR number"),
            ("merge_commit_sha", "c" * 40, "merge commit"),
            ("head", {"ref": "codex/cd-test", "sha": "c" * 40}, "head SHA"),
            ("base", {"ref": "release", "repo": {"full_name": FakeAPI.repository}}, "base ref"),
            ("user", {"login": "different-author", "type": "User"}, "author identity"),
        )
        for field, value, message in cases:
            with self.subTest(field=field):
                api = FakeAPI()
                api.pull[field] = value
                with self.assertRaisesRegex(GateError, message):
                    validate_release(api, SOURCE_SHA)

    def test_rejects_unmerged_or_invalidly_timestamped_pull_request_detail(self):
        for field, value in (
            ("state", "open"),
            ("merged_at", None),
            ("merged_at", "not-a-github-timestamp"),
        ):
            with self.subTest(field=field, value=value):
                api = FakeAPI()
                api.pull[field] = value
                with self.assertRaisesRegex(GateError, "merged PR detail"):
                    validate_release(api, SOURCE_SHA)

    def test_rejects_detail_merger_without_inventing_owner_identity(self):
        api = FakeAPI()
        api.reviews = []
        api.comments = solo_comments()
        del api.pull["merged_by"]

        with self.assertRaisesRegex(GateError, "actual merger"):
            validate_release(api, SOURCE_SHA)

    def test_accepts_documented_workflow_path_ref_suffix_for_main_and_pr_runs(self):
        api = FakeAPI()
        api.main_run["path"] = f"{RELEASE_PATH}@refs/heads/main"
        api.pr_run["path"] = f"{RELEASE_PATH}@refs/pull/70/merge"

        proof = validate_release(api, SOURCE_SHA, expected_main_run_id=MAIN_RUN_ID)

        self.assertEqual(proof["source_sha"], SOURCE_SHA)

    def test_rejects_spoof_main_run_with_matching_jobs_and_workflow_path_prefix(self):
        api = FakeAPI()
        api.main_run["workflow_id"] = SPOOF_WORKFLOW_ID
        api.main_run["path"] = f"{RELEASE_PATH}@spoof.yml@refs/heads/main"

        with self.assertRaisesRegex(GateError, "No matching Release candidate gates run"):
            validate_release(api, SOURCE_SHA)

    def test_rejects_spoof_pr_run_with_matching_jobs_and_workflow_path_prefix(self):
        api = FakeAPI()
        api.pr_run["workflow_id"] = SPOOF_WORKFLOW_ID
        api.pr_run["path"] = f"{RELEASE_PATH}@spoof.yml@refs/pull/70/merge"

        with self.assertRaisesRegex(GateError, "no Release candidate gates run"):
            validate_release(api, SOURCE_SHA)

    def test_spoof_release_path_remains_gated_as_an_unrelated_pr_workflow(self):
        api = FakeAPI()
        spoof_run = {
            **api.pr_run,
            "id": PR_RUN_ID + 1,
            "workflow_id": SPOOF_WORKFLOW_ID,
            "path": f"{RELEASE_PATH}@spoof.yml@refs/pull/70/merge",
            "status": "completed",
            "conclusion": "failure",
            "run_number": api.pr_run["run_number"] + 1,
        }
        api.pr_runs.append(spoof_run)

        with self.assertRaisesRegex(GateError, "path-focused PR workflow"):
            validate_release(api, SOURCE_SHA)

    def test_rejects_missing_or_malformed_canonical_workflow_id(self):
        for invalid_workflow in (
            {"path": RELEASE_PATH},
            {"id": 0, "path": RELEASE_PATH},
            {"id": "1", "path": RELEASE_PATH},
            {"id": True, "path": RELEASE_PATH},
            {"id": CANONICAL_WORKFLOW_ID, "path": f"{RELEASE_PATH}@spoof.yml"},
        ):
            with self.subTest(workflow=invalid_workflow):
                api = FakeAPI()
                api.canonical_workflow = invalid_workflow
                with self.assertRaisesRegex(GateError, "canonical release workflow identity"):
                    validate_release(api, SOURCE_SHA)

    def test_latest_main_run_selection_ignores_spoof_and_checks_expected_run_id(self):
        api = FakeAPI()
        spoof_run = {
            **api.main_run,
            "id": 111,
            "workflow_id": SPOOF_WORKFLOW_ID,
            "path": f"{RELEASE_PATH}@spoof.yml@refs/heads/main",
            "run_number": api.main_run["run_number"] + 1,
        }
        api.main_runs.append(spoof_run)

        proof = validate_release(api, SOURCE_SHA, expected_main_run_id=MAIN_RUN_ID)

        self.assertEqual(proof["main_run_id"], MAIN_RUN_ID)
        with self.assertRaisesRegex(GateError, "does not match the requested source SHA"):
            validate_release(api, SOURCE_SHA, expected_main_run_id=spoof_run["id"])

    def test_rejects_workflow_path_lookalike_with_ref_suffix(self):
        api = FakeAPI()
        api.main_run["path"] = f"{RELEASE_PATH}-untrusted.yml@refs/heads/main"

        with self.assertRaisesRegex(GateError, "No matching Release candidate gates run"):
            validate_release(api, SOURCE_SHA)

    def test_rejects_stale_sha_before_checking_any_run(self):
        api = FakeAPI()
        original_get = api.get

        def stale_main(path):
            result = original_get(path)
            if path.endswith("/git/ref/heads/main"):
                return {"object": {"sha": "c" * 40}}
            return result

        api.get = stale_main
        with self.assertRaisesRegex(GateError, "Stale or out-of-order"):
            validate_release(api, SOURCE_SHA)

    def test_rejects_missing_mandatory_main_job(self):
        api = FakeAPI()
        api.main_jobs[REQUIRED_RELEASE_JOBS[-1]] = "failure"
        with self.assertRaisesRegex(GateError, "mandatory release jobs"):
            validate_release(api, SOURCE_SHA)

    def test_rejects_review_approval_on_an_older_head(self):
        api = FakeAPI()
        api.reviews[0]["commit_id"] = "c" * 40
        with self.assertRaisesRegex(GateError, "exact merged PR head SHA"):
            validate_release(api, SOURCE_SHA)

    def test_rejects_exact_head_approval_from_public_noncollaborator(self):
        api = FakeAPI()
        api.reviews[0]["author_association"] = "NONE"
        with self.assertRaisesRegex(GateError, "No non-author approval applies"):
            validate_release(api, SOURCE_SHA, expected_main_run_id=MAIN_RUN_ID)

    def test_rejects_author_approval_even_on_exact_head(self):
        api = FakeAPI()
        api.pull["user"]["login"] = "reviewer"
        api.pull_summary["user"]["login"] = "reviewer"
        with self.assertRaisesRegex(GateError, "No non-author approval applies"):
            validate_release(api, SOURCE_SHA, expected_main_run_id=MAIN_RUN_ID)

    def test_ignores_changes_request_from_public_noncollaborator(self):
        api = FakeAPI()
        api.reviews.append(
            {
                "user": {"login": "outside-reviewer"},
                "state": "CHANGES_REQUESTED",
                "commit_id": PR_HEAD_SHA,
                "submitted_at": "2026-11-02T00:30:00Z",
                "author_association": "NONE",
            }
        )
        proof = validate_release(api, SOURCE_SHA, expected_main_run_id=MAIN_RUN_ID)
        self.assertEqual(proof["pr_head_sha"], PR_HEAD_SHA)

    def test_rejects_latest_changes_requested_review(self):
        api = FakeAPI()
        api.reviews.append(
            {
                "user": {"login": "reviewer"},
                "state": "CHANGES_REQUESTED",
                "commit_id": PR_HEAD_SHA,
                "submitted_at": "2026-11-02T00:30:00Z",
                "author_association": "COLLABORATOR",
            }
        )
        with self.assertRaisesRegex(GateError, "remain unresolved"):
            validate_release(api, SOURCE_SHA)

    def test_post_merge_approval_does_not_clear_pre_merge_changes_request(self):
        api = FakeAPI()
        api.reviews[0]["state"] = "CHANGES_REQUESTED"
        api.reviews.append(
            {
                "user": {"login": "reviewer"},
                "state": "APPROVED",
                "commit_id": PR_HEAD_SHA,
                "submitted_at": "2026-11-02T00:30:00Z",
                "author_association": "COLLABORATOR",
            }
        )

        with self.assertRaisesRegex(GateError, "remain unresolved"):
            validate_release(api, SOURCE_SHA)

    def test_post_merge_approval_cannot_hide_changes_request_with_valid_solo_evidence(self):
        api = FakeAPI()
        api.reviews = [
            {
                "user": {"login": "reviewer"},
                "state": "CHANGES_REQUESTED",
                "commit_id": PR_HEAD_SHA,
                "submitted_at": "2026-11-01T23:30:00Z",
                "author_association": "COLLABORATOR",
            },
            {
                "user": {"login": "reviewer"},
                "state": "APPROVED",
                "commit_id": PR_HEAD_SHA,
                "submitted_at": "2026-11-02T00:30:00Z",
                "author_association": "COLLABORATOR",
            },
        ]
        api.comments = solo_comments()

        with self.assertRaisesRegex(GateError, "remain unresolved"):
            validate_release(api, SOURCE_SHA)

    def test_rejects_changes_requested_by_another_reviewer(self):
        api = FakeAPI()
        api.reviews.append(
            {
                "user": {"login": "second-reviewer"},
                "state": "CHANGES_REQUESTED",
                "commit_id": PR_HEAD_SHA,
                "submitted_at": "2026-11-02T00:30:00Z",
                "author_association": "COLLABORATOR",
            }
        )
        with self.assertRaisesRegex(GateError, "remain unresolved"):
            validate_release(api, SOURCE_SHA)

    def test_rejects_outstanding_changes_request_on_an_older_head(self):
        api = FakeAPI()
        api.reviews.append(
            {
                "user": {"login": "second-reviewer"},
                "state": "CHANGES_REQUESTED",
                "commit_id": "c" * 40,
                "submitted_at": "2026-11-02T00:30:00Z",
                "author_association": "COLLABORATOR",
            }
        )
        with self.assertRaisesRegex(GateError, "remain unresolved"):
            validate_release(api, SOURCE_SHA)

    def test_comment_does_not_clear_a_changes_request(self):
        api = FakeAPI()
        api.reviews.extend(
            [
                {
                    "user": {"login": "reviewer"},
                    "state": "CHANGES_REQUESTED",
                    "commit_id": PR_HEAD_SHA,
                    "submitted_at": "2026-11-02T00:30:00Z",
                    "author_association": "COLLABORATOR",
                },
                {
                    "user": {"login": "reviewer"},
                    "state": "COMMENTED",
                    "commit_id": PR_HEAD_SHA,
                    "submitted_at": "2026-11-02T00:40:00Z",
                    "author_association": "COLLABORATOR",
                },
            ]
        )
        with self.assertRaisesRegex(GateError, "remain unresolved"):
            validate_release(api, SOURCE_SHA)

    def test_rejects_changes_requested_review_on_a_later_history_page(self):
        api = FakeAPI()
        api.reviews = [
            {
                "user": {"login": "reviewer"},
                "state": "APPROVED",
                "commit_id": PR_HEAD_SHA,
                "submitted_at": "2026-11-01T23:00:00Z",
                "author_association": "COLLABORATOR",
            }
        ]
        api.reviews.extend(
            {
                "user": {"login": f"commenter-{index}"},
                "state": "COMMENTED",
                "commit_id": PR_HEAD_SHA,
                "submitted_at": f"2026-11-02T00:{index:02d}:00Z",
                "author_association": "COLLABORATOR",
            }
            for index in range(99)
        )
        api.reviews.append(
            {
                "user": {"login": "reviewer"},
                "state": "CHANGES_REQUESTED",
                "commit_id": PR_HEAD_SHA,
                "submitted_at": "2026-11-02T02:00:00Z",
                "author_association": "COLLABORATOR",
            }
        )
        with self.assertRaisesRegex(GateError, "remain unresolved"):
            validate_release(api, SOURCE_SHA)

    def test_rejects_unexpected_completed_pr_workflow_failure(self):
        api = FakeAPI()
        api.pr_run["conclusion"] = "failure"
        with self.assertRaisesRegex(GateError, "Release candidate gates"):
            validate_release(api, SOURCE_SHA)

    def test_accepts_solo_owner_policy_with_exact_immutable_comments(self):
        api = FakeAPI()
        api.reviews = []
        api.comments = solo_comments()

        proof = validate_release(api, SOURCE_SHA, expected_main_run_id=MAIN_RUN_ID)

        self.assertEqual(proof["pr_head_sha"], PR_HEAD_SHA)

    def test_rejects_solo_review_comment_after_merge(self):
        api = FakeAPI()
        api.reviews = []
        api.comments = solo_comments()
        api.comments[0]["created_at"] = "2026-11-02T00:00:01Z"
        api.comments[0]["updated_at"] = api.comments[0]["created_at"]

        with self.assertRaisesRegex(GateError, "must predate the PR merge"):
            validate_release(api, SOURCE_SHA)

    def test_rejects_solo_release_comment_after_merge(self):
        api = FakeAPI()
        api.reviews = []
        api.comments = solo_comments()
        api.comments[1]["created_at"] = "2026-11-02T00:00:01Z"
        api.comments[1]["updated_at"] = api.comments[1]["created_at"]

        with self.assertRaisesRegex(GateError, "must predate the PR merge"):
            validate_release(api, SOURCE_SHA)

    def test_rejects_solo_review_and_release_comments_both_after_merge(self):
        api = FakeAPI()
        api.reviews = []
        api.comments = solo_comments()
        for comment, timestamp in zip(
            api.comments,
            ("2026-11-02T00:00:01Z", "2026-11-02T00:00:02Z"),
        ):
            comment["created_at"] = timestamp
            comment["updated_at"] = timestamp

        with self.assertRaisesRegex(GateError, "must predate the PR merge"):
            validate_release(api, SOURCE_SHA)

    def test_rejects_same_second_solo_review_and_release_as_ambiguous(self):
        api = FakeAPI()
        api.reviews = []
        api.comments = solo_comments()
        api.comments[0]["created_at"] = "2026-11-01T23:58:01.100Z"
        api.comments[0]["updated_at"] = api.comments[0]["created_at"]
        api.comments[1]["created_at"] = "2026-11-01T23:58:01.900Z"
        api.comments[1]["updated_at"] = api.comments[1]["created_at"]

        with self.assertRaisesRegex(GateError, "ambiguous within one second"):
            validate_release(api, SOURCE_SHA)

    def test_rejects_non_author_approval_after_merge(self):
        api = FakeAPI()
        api.reviews[0]["submitted_at"] = "2026-11-02T00:00:01Z"

        with self.assertRaisesRegex(GateError, "exact merged PR head SHA"):
            validate_release(api, SOURCE_SHA)

    def test_post_merge_approval_cannot_grant_merge_time_approval(self):
        api = FakeAPI()
        api.reviews = [
            {
                "user": {"login": "reviewer"},
                "state": "APPROVED",
                "commit_id": PR_HEAD_SHA,
                "submitted_at": "2026-11-02T00:00:01Z",
                "author_association": "COLLABORATOR",
            }
        ]

        with self.assertRaisesRegex(GateError, "No non-author approval applies"):
            validate_release(api, SOURCE_SHA)

    def test_post_merge_dismissal_invalidates_pre_merge_approval(self):
        api = FakeAPI()
        api.reviews = [
            {
                "user": {"login": "reviewer"},
                "state": "APPROVED",
                "commit_id": PR_HEAD_SHA,
                "submitted_at": "2026-11-01T23:00:00Z",
                "author_association": "COLLABORATOR",
            },
            {
                "user": {"login": "reviewer"},
                "state": "DISMISSED",
                "commit_id": PR_HEAD_SHA,
                "submitted_at": "2026-11-02T00:30:00Z",
                "author_association": "COLLABORATOR",
            },
        ]

        with self.assertRaisesRegex(GateError, "No non-author approval applies"):
            validate_release(api, SOURCE_SHA)

    def test_rejects_missing_or_malformed_non_author_review_timestamps(self):
        for timestamp in (None, "not-a-github-timestamp"):
            with self.subTest(timestamp=timestamp):
                api = FakeAPI()
                api.reviews[0]["submitted_at"] = timestamp

                with self.assertRaisesRegex(GateError, "missing or invalid timestamp"):
                    validate_release(api, SOURCE_SHA)

    def test_rejects_missing_or_malformed_solo_comment_timestamps(self):
        for timestamp in (None, "not-a-github-timestamp"):
            with self.subTest(timestamp=timestamp):
                api = FakeAPI()
                api.reviews = []
                api.comments = solo_comments()
                api.comments[0]["created_at"] = timestamp
                api.comments[0]["updated_at"] = timestamp

                with self.assertRaisesRegex(GateError, "invalid comment timestamp"):
                    validate_release(api, SOURCE_SHA)

    def test_accepts_solo_owner_policy_with_github_crlf_comment_separator(self):
        api = FakeAPI()
        api.reviews = []
        api.comments = solo_comments()
        for comment in api.comments:
            comment["body"] = comment["body"].replace("\n", "\r\n", 1)

        proof = validate_release(api, SOURCE_SHA, expected_main_run_id=MAIN_RUN_ID)

        self.assertEqual(proof["pr_head_sha"], PR_HEAD_SHA)

    def test_accepts_solo_owner_policy_with_one_trailing_crlf_after_json(self):
        api = FakeAPI()
        api.reviews = []
        api.comments = solo_comments()
        # Exact GitHub owner-review body shape from PR #95.
        api.comments[0]["body"] = api.comments[0]["body"].replace(
            "\n", "\r\n", 1
        ) + "\r\n"
        api.comments[1]["body"] = api.comments[1]["body"].replace(
            "\n", "\r\n", 1
        )

        proof = validate_release(api, SOURCE_SHA, expected_main_run_id=MAIN_RUN_ID)
        self.assertEqual(proof["pr_head_sha"], PR_HEAD_SHA)

    def test_accepts_solo_owner_policy_with_one_trailing_lf_after_json(self):
        api = FakeAPI()
        api.reviews = []
        api.comments = solo_comments()
        api.comments[0]["body"] += "\n"

        proof = validate_release(api, SOURCE_SHA, expected_main_run_id=MAIN_RUN_ID)
        self.assertEqual(proof["pr_head_sha"], PR_HEAD_SHA)

    def test_rejects_solo_owner_policy_with_multiple_trailing_newlines(self):
        for suffix in ("\r\n\r\n", "\n\n", "\r\n\n"):
            with self.subTest(suffix=repr(suffix)):
                api = FakeAPI()
                api.reviews = []
                api.comments = solo_comments()
                api.comments[0]["body"] += suffix

                with self.assertRaisesRegex(GateError, "invalid structure"):
                    validate_release(api, SOURCE_SHA)

    def test_rejects_solo_owner_policy_with_embedded_json_linebreaks(self):
        for newline in ("\n", "\r\n"):
            with self.subTest(newline=repr(newline)):
                api = FakeAPI()
                api.reviews = []
                api.comments = solo_comments()
                api.comments[0]["body"] = api.comments[0]["body"].replace(
                    ',"head_sha"', ',' + newline + '"head_sha"', 1
                )

                with self.assertRaisesRegex(GateError, "invalid structure"):
                    validate_release(api, SOURCE_SHA)

    def test_rejects_solo_owner_policy_with_carriage_return_inside_json(self):
        api = FakeAPI()
        api.reviews = []
        api.comments = solo_comments()
        api.comments[0]["body"] += "\r"

        with self.assertRaisesRegex(GateError, "invalid structure"):
            validate_release(api, SOURCE_SHA)

    def test_rejects_nonstandard_json_constants_in_solo_comments(self):
        for constant in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(constant=constant):
                body = f'{SOLO_REVIEW_MARKER}\n{{"example":{constant}}}'
                with self.assertRaisesRegex(GateError, "invalid JSON"):
                    release_gate._parse_structured_comment_body(
                        body, SOLO_REVIEW_MARKER
                    )

    def test_rejects_solo_policy_when_review_comment_was_edited(self):
        api = FakeAPI()
        api.reviews = []
        api.comments = solo_comments()
        api.comments[0]["updated_at"] = "2026-11-02T00:02:00Z"

        with self.assertRaisesRegex(GateError, "edited"):
            validate_release(api, SOURCE_SHA)

    def test_rejects_solo_policy_when_release_references_the_wrong_review(self):
        api = FakeAPI()
        api.reviews = []
        api.comments = solo_comments(review_comment_id=501, release_comment_id=502)
        release_payload = json.loads(api.comments[1]["body"].split("\n", 1)[1])
        release_payload["review_comment_id"] = 999
        api.comments[1]["body"] = (
            f"{SOLO_RELEASE_MARKER}\n"
            f"{json.dumps(release_payload, sort_keys=True, separators=(',', ':'))}"
        )

        with self.assertRaisesRegex(GateError, "reference"):
            validate_release(api, SOURCE_SHA)

    def test_rejects_solo_policy_from_public_lookalike_comment(self):
        api = FakeAPI()
        api.reviews = []
        api.comments = solo_comments()
        api.comments[0]["user"] = {"login": "public-user", "type": "User"}
        api.comments[0]["author_association"] = "NONE"

        with self.assertRaisesRegex(GateError, "repository owner"):
            validate_release(api, SOURCE_SHA)

    def test_rejects_solo_policy_when_owner_is_not_the_actual_merger(self):
        api = FakeAPI()
        api.reviews = []
        api.comments = solo_comments()
        api.pull["merged_by"] = {"login": "different-user", "type": "User"}

        with self.assertRaisesRegex(GateError, "actual merger"):
            validate_release(api, SOURCE_SHA)

    def test_rejects_self_github_approval_in_solo_mode(self):
        api = FakeAPI()
        api.pull["user"] = {"login": OWNER_LOGIN}
        api.pull_summary["user"] = {"login": OWNER_LOGIN, "type": "User"}
        api.reviews = [
            {
                "user": {"login": OWNER_LOGIN},
                "state": "APPROVED",
                "commit_id": PR_HEAD_SHA,
                "submitted_at": "2026-11-01T23:00:00Z",
                "author_association": "OWNER",
            }
        ]
        api.comments = solo_comments()

        with self.assertRaisesRegex(GateError, "self GitHub approval"):
            validate_release(api, SOURCE_SHA)

    def test_rejects_revoked_solo_policy(self):
        api = FakeAPI()
        api.reviews = []
        api.comments = solo_comments()
        api.comments.append(
            structured_comment(
                SOLO_REVOKE_MARKER,
                {
                    "comment_id": 501,
                    "head_sha": PR_HEAD_SHA,
                    "pr": 70,
                    "repository": "hiroyuki9614/book_library",
                },
                503,
                created_at="2026-11-02T00:02:00Z",
            )
        )

        with self.assertRaisesRegex(GateError, "revoked"):
            validate_release(api, SOURCE_SHA)

    def test_rejects_contradictory_multiple_current_review_comments(self):
        api = FakeAPI()
        api.reviews = []
        api.comments = solo_comments()
        duplicate = solo_comments(review_comment_id=504, release_comment_id=505)[0]
        api.comments.insert(1, duplicate)

        with self.assertRaisesRegex(GateError, "multiple"):
            validate_release(api, SOURCE_SHA)

    def test_rejects_stale_solo_policy_for_an_older_pr_head(self):
        api = FakeAPI()
        api.reviews = []
        api.comments = solo_comments(head_sha="c" * 40)

        with self.assertRaisesRegex(GateError, "exact PR head"):
            validate_release(api, SOURCE_SHA)


if __name__ == "__main__":
    unittest.main()
