"""Owned sequence-9 input and stable-rotation regressions using only fixtures."""

import base64
from pathlib import Path
import unittest
from unittest.mock import patch

import sss_ui_release_publisher as publisher
from test_sss_ui_release_publisher import MemoryGitHub


class MetadataRenewal0509Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(__file__).resolve().parents[1]
        folder = cls.root / "updates" / "sss-ui"
        assets = folder / "payload050"
        cls.readme = assets / publisher.PAYLOAD_README_NAME_050
        cls.version_assets = {
            publisher.PACKAGE_NAME_050: (assets / publisher.PACKAGE_NAME_050).read_bytes(),
            publisher.INITIAL_NAME_050: (assets / publisher.INITIAL_NAME_050).read_bytes(),
            publisher.ENVELOPE_NAME: (assets / publisher.ENVELOPE_NAME).read_bytes(),
            # GitHub Actions checks out the original LF bytes. Windows can apply autocrlf.
            publisher.README_NAME_050: cls.readme.read_bytes().replace(b"\r\n", b"\n"),
        }
        cls.predecessor = (folder / "renewal050-seq8" / publisher.ENVELOPE_NAME).read_bytes()
        cls.old = publisher.verify_envelope(cls.predecessor, current=False)
        published = cls.old["expiresUtcTicks"] + 1
        cls.new = dict(cls.old, sequence=9, publishedUtcTicks=published,
                       expiresUtcTicks=published + 7 * 86400 * 10_000_000)

    def evidence(self, catalog):
        payload = publisher.canonical(catalog)
        old_signature = publisher.parse_json(self.predecessor, publisher.MAX_ENVELOPE)["signatureBase64"]
        # Deliberately invalid fixture signature: only the mocked newly issued candidate may pass.
        envelope = publisher.canonical({
            "payloadBase64": base64.b64encode(payload).decode("ascii"),
            "signatureBase64": old_signature,
        })
        receipt = publisher.canonical({
            "schema": 1, "product": catalog["product"], "purpose": catalog["purpose"],
            "keyId": catalog["keyId"], "version": catalog["version"], "sequence": catalog["sequence"],
            "packageSha256": catalog["packageSha256"], "payloadSha256": publisher.sha(payload),
            "envelopeSha256": publisher.sha(envelope), "nativeMaintenanceAuthorityEnrolled": False,
        })
        request = {
            "schema": 1, "product": "SolarSystemShield", "purpose": publisher.RENEWAL0509_PURPOSE,
            "publicationGuard": publisher.RENEWAL0509_GUARD, "version": publisher.VERSION_050,
            "sequence": 9, "packageBytes": self.old["packageBytes"],
            "packageSha256": self.old["packageSha256"], "envelopeSha256": publisher.sha(envelope),
            "issuedReceiptSha256": publisher.sha(receipt),
            "expectedStableEnvelopeSha256": publisher.sha(self.predecessor),
        }
        return request, {
            **self.version_assets,
            publisher.RENEWAL0508_BASELINE_NAME: self.version_assets[publisher.ENVELOPE_NAME],
            publisher.RENEWAL0509_BASELINE_NAME: self.predecessor,
            publisher.ENVELOPE_NAME: envelope,
            publisher.RENEWAL0509_RECEIPT_NAME: receipt,
        }

    def simulated_signature(self, members, catalog):
        envelope = members[publisher.ENVELOPE_NAME]
        actual_verify = publisher.verify_envelope

        def verify(data, current=True):
            if data == envelope:
                return catalog
            return actual_verify(data, current=current)

        return patch.object(publisher, "verify_envelope", side_effect=verify)

    def github_with_baseline(self, baseline):
        github = MemoryGitHub()
        version = github.create_draft(publisher.VERSION_TAG_050, "a" * 40)
        for name, data in self.version_assets.items():
            github.ensure_asset(version, name, data)
        version = github.publish_draft(version)
        github.releases[version["id"]]["immutable"] = True
        stable = github.create_draft(publisher.STABLE_TAG, "a" * 40)
        github.ensure_asset(stable, publisher.ENVELOPE_NAME, baseline)
        stable = github.publish_draft(stable)
        github.mutations.clear()
        return github, stable

    def test_requires_original_signature(self):
        request, members = self.evidence(self.new)
        with self.assertRaisesRegex(publisher.PublishError, "signed-catalog-invalid"):
            publisher.validate0509_renewal_inputs(publisher.canonical(request), members)

    def test_rejects_unapproved_input_and_receipt(self):
        for catalog, error in (
            (dict(self.new, packageBytes=self.new["packageBytes"] + 1), "0509-nonmetadata-change"),
            (dict(self.new, expiresUtcTicks=self.old["expiresUtcTicks"]), "0509-validity-must-advance"),
            (dict(self.new, sequence=10), "0509-catalog-tuple"),
        ):
            with self.subTest(error=error):
                request, members = self.evidence(catalog)
                with self.simulated_signature(members, catalog), self.assertRaisesRegex(publisher.PublishError, error):
                    publisher.validate0509_renewal_inputs(publisher.canonical(request), members)

        request, members = self.evidence(self.new)
        members[publisher.RENEWAL0509_RECEIPT_NAME] = b"[]"
        request["issuedReceiptSha256"] = publisher.sha(b"[]")
        with self.simulated_signature(members, self.new), self.assertRaisesRegex(publisher.PublishError, "0509-issued-receipt-binding"):
            publisher.validate0509_renewal_inputs(publisher.canonical(request), members)

    def test_rotates_stable_once_and_recovers_incomplete_rotation(self):
        request, members = self.evidence(self.new)
        candidate = members[publisher.ENVELOPE_NAME]
        archive = publisher.archived_name(self.old, self.predecessor)
        pending = publisher.pending_name(self.new, candidate)
        with self.simulated_signature(members, self.new):
            github, stable = self.github_with_baseline(self.predecessor)
            publisher.publish(github, request, self.new, members, "a" * 40)
            mutations = [("upload", pending), ("rename", publisher.ENVELOPE_NAME, archive),
                         ("rename", pending, publisher.ENVELOPE_NAME)]
            self.assertEqual(github.mutations, mutations)
            publisher.publish(github, request, self.new, members, "a" * 40)
            self.assertEqual(github.mutations, mutations)
            self.assertEqual(github.asset_bytes(github.assets(stable)[archive], publisher.MAX_ENVELOPE), self.predecessor)

            conflict, _ = self.github_with_baseline(self.version_assets[publisher.ENVELOPE_NAME])
            with self.assertRaisesRegex(publisher.PublishError, "stable-old-request-pin"):
                publisher.publish(conflict, request, self.new, members, "a" * 40)
            self.assertEqual(conflict.mutations, [])

            interrupted, stable = self.github_with_baseline(self.predecessor)
            interrupted.ensure_asset(stable, pending, candidate)
            old = interrupted.assets(stable)[publisher.ENVELOPE_NAME]
            interrupted.rename(stable, old, publisher.ENVELOPE_NAME, archive, self.predecessor)
            interrupted.mutations.clear()
            publisher.publish(interrupted, request, self.new, members, "a" * 40)
            self.assertEqual(interrupted.mutations, [("rename", pending, publisher.ENVELOPE_NAME)])
            fixed = interrupted.assets(stable)[publisher.ENVELOPE_NAME]
            self.assertEqual(interrupted.asset_bytes(fixed, publisher.MAX_ENVELOPE), candidate)

    def test_genuine_sequence8_rotation_remains_valid_at_issuance(self):
        tick_ns = (self.old["publishedUtcTicks"] - 621355968000000000) * 100
        raw_read = publisher.read_local
        folder = self.root / "updates" / "sss-ui"
        issued = folder / "renewal050-seq8" / publisher.RENEWAL0508_RECEIPT_NAME
        prior_request = publisher.canonical({
            "schema": 1, "product": "SolarSystemShield", "purpose": publisher.RENEWAL0508_PURPOSE,
            "publicationGuard": publisher.RENEWAL0508_GUARD, "version": publisher.VERSION_050,
            "sequence": 8, "packageBytes": self.old["packageBytes"],
            "packageSha256": self.old["packageSha256"], "envelopeSha256": publisher.sha(self.predecessor),
            "issuedReceiptSha256": publisher.sha(issued.read_bytes()),
            "sourcePeerSha256": publisher.RENEWAL0508_PEER_SHA256,
            "expectedStableEnvelopeSha256": publisher.sha(self.version_assets[publisher.ENVELOPE_NAME]),
        })

        def repo_read(path, maximum):
            if path == self.readme:
                return self.version_assets[publisher.README_NAME_050]
            if path == folder / "publish-request.json":
                return prior_request
            return raw_read(path, maximum)

        with patch.object(publisher.codec.time, "time_ns", return_value=tick_ns), patch.object(publisher, "read_local", side_effect=repo_read):
            request, catalog, members = publisher.load_bundle(self.root)
            github, stable = self.github_with_baseline(self.version_assets[publisher.ENVELOPE_NAME])
            publisher.publish(github, request, catalog, members, "a" * 40)
            self.assertEqual([m[0] for m in github.mutations], ["upload", "rename", "rename"])
            fixed = github.assets(stable)[publisher.ENVELOPE_NAME]
            self.assertEqual(github.asset_bytes(fixed, publisher.MAX_ENVELOPE), self.predecessor)


if __name__ == "__main__":
    unittest.main()
