"""Offline repository and stable-feed transitions for SSS 0.5.1.0, sequence 10."""

import base64
from pathlib import Path
import unittest
from unittest.mock import patch

import sss_ui_release_publisher as publisher
from test_sss_ui_release_publisher import MemoryGitHub


COMMIT = "a" * 40


class ReleaseGitHub(MemoryGitHub):
    """Expose draft discovery and Git tag reads at the fake HTTP boundary."""

    tag_override = None

    def fetch(self, url, limit, method="GET", body=None, authenticated=False,
              content_type=None, binary=False, public_redirect=False):
        base = publisher.API + "/repos/" + publisher.REPOSITORY
        tag = publisher.VERSION_TAG_051
        version = next((r for r in self.releases.values() if r["tag_name"] == tag), None)
        if method == "GET" and url.startswith(base + "/releases?per_page=100&page="):
            self.calls.append((url, method))
            if not authenticated:
                raise AssertionError("Draft discovery requires an authenticated request")
            page = int(url.rsplit("=", 1)[1])
            return publisher.canonical(list(self.releases.values())[(page - 1) * 100:page * 100])
        if method == "GET" and url == base + "/git/ref/tags/" + tag:
            self.calls.append((url, method))
            target = self.tag_override
            if target is None and version and not version["draft"]:
                target = version["target_commitish"]
            if target is None:
                raise publisher.PublishError("github-http-404")
            return publisher.canonical({
                "ref": "refs/tags/" + tag, "object": {"type": "commit", "sha": target},
            })
        if (method == "GET" and url == base + "/releases/tags/" + tag
                and version and version["draft"]):
            self.calls.append((url, method))
            raise publisher.PublishError("github-http-404")
        return super().fetch(url, limit, method, body, authenticated,
                             content_type, binary, public_redirect)


class Release0510Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parents[1] / "updates" / "sss-ui"
        cls.baseline = (root / "renewal050-seq9" / publisher.ENVELOPE_NAME).read_bytes()
        cls.stale = (root / "renewal050-seq8" / publisher.ENVELOPE_NAME).read_bytes()
        cls.previous = publisher.verify_envelope(cls.baseline, current=False)
        # Reuse an existing eleven-file fixture without adding a second distribution ZIP.
        cls.package = (root / "payload050" / publisher.PACKAGE_NAME_050).read_bytes()

    def setUp(self):
        pin = (len(self.package), publisher.sha(self.package))
        pin_override = patch.object(publisher, "RELEASE0510_PACKAGE_PIN", pin)
        pin_override.start()
        self.addCleanup(pin_override.stop)
        self.catalog = dict(
            self.previous, version=publisher.VERSION_051, sequence=10,
            packageUrl=publisher.PUBLIC + publisher.VERSION_TAG_051 + "/" + publisher.PACKAGE_NAME_051,
            publishedUtcTicks=self.previous["publishedUtcTicks"] + 1,
            expiresUtcTicks=self.previous["expiresUtcTicks"] + 1,
        )
        payload = publisher.canonical(self.catalog)
        # Deliberately invalid. Only the exact new candidate is mocked in positive cases.
        self.candidate = publisher.canonical({
            "payloadBase64": base64.b64encode(payload).decode("ascii"),
            "signatureBase64": base64.b64encode(bytes(256)).decode("ascii"),
        })
        receipt = publisher.canonical({
            "schema": 1, "product": self.catalog["product"], "purpose": self.catalog["purpose"],
            "keyId": self.catalog["keyId"], "version": self.catalog["version"], "sequence": 10,
            "packageSha256": pin[1], "payloadSha256": publisher.sha(payload),
            "envelopeSha256": publisher.sha(self.candidate), "nativeMaintenanceAuthorityEnrolled": False,
        })
        self.request = {
            "schema": 1, "product": "SolarSystemShield", "purpose": publisher.RELEASE0510_PURPOSE,
            "publicationGuard": publisher.RELEASE0510_GUARD, "version": publisher.VERSION_051,
            "sequence": 10, "packageBytes": pin[0], "packageSha256": pin[1],
            "envelopeSha256": publisher.sha(self.candidate), "issuedReceiptSha256": publisher.sha(receipt),
            "expectedStableEnvelopeSha256": publisher.sha(self.baseline),
        }
        self.members = {
            publisher.PACKAGE_NAME_051: self.package, publisher.ENVELOPE_NAME: self.candidate,
            publisher.RELEASE0510_RECEIPT_NAME: receipt, publisher.RELEASE0510_BASELINE_NAME: self.baseline,
        }
        self.github = ReleaseGitHub()
        stable = self.github.create_draft(publisher.STABLE_TAG, "b" * 40)
        self.github.ensure_asset(stable, publisher.ENVELOPE_NAME, self.baseline)
        self.stable = self.github.publish_draft(stable)
        self.github.mutations.clear()
        self.github.calls.clear()

    def publish(self):
        real_verify = publisher.verify_envelope

        def verify(data, current=True):
            if data == self.candidate:
                return self.catalog
            return real_verify(data, current=current)

        with patch.object(publisher, "verify_envelope", side_effect=verify):
            publisher.publish(self.github, self.request, self.catalog, self.members, COMMIT)

    def seed_version(self, package):
        version = self.github.create_draft(publisher.VERSION_TAG_051, COMMIT)
        self.github.ensure_asset(version, publisher.PACKAGE_NAME_051, package)
        self.github.ensure_asset(version, publisher.ENVELOPE_NAME, self.candidate)
        self.github.publish_draft(version)
        self.github.releases[version["id"]]["immutable"] = True
        self.github.mutations.clear()

    def test_publishes_two_assets_before_rotating_stable_and_retries_without_writes(self):
        self.publish()
        release = self.github.fixed(publisher.VERSION_TAG_051)
        self.assertFalse(release["draft"])
        assets = self.github.assets(release)
        self.assertEqual(set(assets), {publisher.PACKAGE_NAME_051, publisher.ENVELOPE_NAME})
        for name, asset in assets.items():
            self.github.asset_matches(asset, self.members[name])
        stable_assets = self.github.assets(self.stable)
        archive = publisher.archived_name(self.previous, self.baseline)
        self.assertEqual(set(stable_assets), {publisher.ENVELOPE_NAME, archive})
        self.github.asset_matches(stable_assets[publisher.ENVELOPE_NAME], self.candidate)
        self.github.asset_matches(stable_assets[archive], self.baseline)
        mutations = self.github.mutations
        self.assertEqual(mutations[0], ("create", publisher.VERSION_TAG_051))
        self.assertEqual(mutations[3], ("publish", publisher.VERSION_TAG_051))
        pending = publisher.pending_name(self.catalog, self.candidate)
        self.assertEqual(mutations[4:], [
            ("upload", pending), ("rename", publisher.ENVELOPE_NAME, archive),
            ("rename", pending, publisher.ENVELOPE_NAME),
        ])
        self.github.mutations.clear()
        self.publish()
        self.assertEqual(self.github.mutations, [])

    def test_unsigned_candidate_fails_before_github(self):
        with self.assertRaisesRegex(publisher.PublishError, "signed-catalog-invalid"):
            publisher.publish(self.github, self.request, self.catalog, self.members, COMMIT)
        self.assertEqual(self.github.calls, [])
        self.assertEqual(self.github.mutations, [])

    def test_wrong_zip_or_receipt_fails_before_github(self):
        wrong_zip = self.package[:-1] + bytes([self.package[-1] ^ 1])
        with patch.dict(self.members, {publisher.PACKAGE_NAME_051: wrong_zip}):
            with self.assertRaisesRegex(publisher.PublishError, "0510-package-pin"):
                self.publish()
        # Bind the request to the corrupted receipt so validation must inspect its contents.
        receipt = publisher.parse_json(self.members[publisher.RELEASE0510_RECEIPT_NAME], 4096)
        wrong_receipt = publisher.canonical(dict(receipt, sequence=9))
        self.members[publisher.RELEASE0510_RECEIPT_NAME] = wrong_receipt
        self.request["issuedReceiptSha256"] = publisher.sha(wrong_receipt)
        with self.assertRaisesRegex(publisher.PublishError, "0510-issued-receipt-binding"):
            self.publish()
        self.assertEqual(self.github.calls, [])
        self.assertEqual(self.github.mutations, [])

    def test_stale_or_unsupported_stable_cannot_create_a_version(self):
        fixed = self.github.assets(self.stable)[publisher.ENVELOPE_NAME]
        for data, reason in (
            (self.stale, "stable-old-request-pin"),
            (self.candidate, "0510-promoted-without-version-release"),
        ):
            with self.subTest(digest=publisher.sha(data)):
                self.github.data[fixed["id"]] = data
                self.github.assets_by_release[self.stable["id"]][publisher.ENVELOPE_NAME]["size"] = len(data)
                with self.assertRaisesRegex(publisher.PublishError, reason):
                    self.publish()
                self.assertEqual(self.github.mutations, [])

    def test_published_bytes_conflict_and_wrong_git_target_are_read_only(self):
        self.github.tag_override = "f" * 40
        with self.assertRaisesRegex(publisher.PublishError, "0510-version-ref-conflict"):
            self.publish()
        self.assertEqual(self.github.mutations, [])
        self.github.tag_override = None
        self.seed_version(b"wrong previously published bytes")
        with self.assertRaisesRegex(publisher.PublishError, "existing-asset-bytes-conflict"):
            self.publish()
        self.assertEqual(self.github.mutations, [])

    def test_foreign_or_conflicting_draft_fails_before_uploading_missing_zip(self):
        version = self.github.create_draft(publisher.VERSION_TAG_051, "b" * 40)
        self.github.ensure_asset(version, publisher.ENVELOPE_NAME, b"conflicting catalog")
        self.github.mutations.clear()
        with self.assertRaisesRegex(publisher.PublishError, "0510-version-release-target-conflict"):
            self.publish()
        self.github.releases[version["id"]]["target_commitish"] = COMMIT
        with self.assertRaisesRegex(publisher.PublishError, "existing-asset-bytes-conflict"):
            self.publish()
        self.assertEqual(self.github.mutations, [])

    def test_failed_version_readback_leaves_stable_intact(self):
        self.seed_version(self.package)
        self.github.bad_public = True
        with self.assertRaisesRegex(publisher.PublishError, "public-get-bytes-mismatch"):
            self.publish()
        self.assertEqual(self.github.mutations, [])
        self.github.asset_matches(self.github.assets(self.stable)[publisher.ENVELOPE_NAME], self.baseline)

    def test_recovers_owned_draft_without_creating_a_duplicate(self):
        version = self.github.create_draft(publisher.VERSION_TAG_051, COMMIT)
        self.github.ensure_asset(version, publisher.PACKAGE_NAME_051, self.package)
        self.github.mutations.clear()
        self.publish()
        self.assertEqual(self.github.fixed(publisher.VERSION_TAG_051)["id"], version["id"])
        self.assertEqual(self.github.mutations[:2], [
            ("upload", publisher.ENVELOPE_NAME), ("publish", publisher.VERSION_TAG_051),
        ])
        self.assertNotIn(("create", publisher.VERSION_TAG_051), self.github.mutations)

    def test_resumes_after_archive_rename_without_touching_published_version(self):
        self.seed_version(self.package)
        archive = publisher.archived_name(self.previous, self.baseline)
        pending = publisher.pending_name(self.catalog, self.candidate)
        self.github.ensure_asset(self.stable, pending, self.candidate)
        old = self.github.assets(self.stable)[publisher.ENVELOPE_NAME]
        self.github.rename(self.stable, old, publisher.ENVELOPE_NAME, archive, self.baseline)
        self.github.mutations.clear()
        self.publish()
        self.assertEqual(self.github.mutations, [("rename", pending, publisher.ENVELOPE_NAME)])


if __name__ == "__main__":
    unittest.main()
