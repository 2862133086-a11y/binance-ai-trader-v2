import gzip
import hashlib
import io
import json
import tarfile
import unittest

from deploy.backend_release_contract import (
    CONTRACT,
    ReleaseValidationError,
    read_bundle,
    validate_artifact,
    validate_manifest,
)


def tar_bytes(entries):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:gz") as archive:
        for name, data, kind in entries:
            info = tarfile.TarInfo(name)
            if kind == "symlink":
                info.type = tarfile.SYMTYPE
                info.linkname = "../../outside"
                archive.addfile(info)
            elif kind == "directory":
                info.type = tarfile.DIRTYPE
                archive.addfile(info)
            else:
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
    return output.getvalue()


def manifest_for(artifact, files=None):
    files = files if files is not None else [{"path": "backend/api.py", "sha256": hashlib.sha256(b"ok").hexdigest(), "size": 2}]
    value = {
        "artifact_sha256": hashlib.sha256(artifact).hexdigest(),
        "build_timestamp": "2026-12-27T12:00:00Z",
        "commit_sha": "a" * 40,
        "contract": CONTRACT,
        "file_count": len(files),
        "files": files,
        "run_id": 123,
        "total_bytes": sum(item["size"] for item in files),
    }
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


class BackendReleaseContractTests(unittest.TestCase):
    def test_manifest_and_artifact_round_trip(self):
        artifact = tar_bytes([("backend/api.py", b"ok", "file")])
        manifest = validate_manifest(manifest_for(artifact), artifact)
        validate_artifact(artifact, manifest)

    def test_rejects_artifact_digest_mismatch(self):
        with self.assertRaises(ReleaseValidationError):
            validate_manifest(manifest_for(b"expected"), b"changed")

    def test_rejects_noncanonical_json(self):
        artifact = b"opaque"
        raw = json.dumps(json.loads(manifest_for(artifact))).encode()
        with self.assertRaises(ReleaseValidationError):
            validate_manifest(raw, artifact)

    def test_rejects_boolean_as_integer(self):
        artifact = b"opaque"
        value = json.loads(manifest_for(artifact))
        value["run_id"] = True
        raw = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
        with self.assertRaises(ReleaseValidationError):
            validate_manifest(raw, artifact)

    def test_rejects_unknown_contract_and_fields(self):
        artifact = b"opaque"
        value = json.loads(manifest_for(artifact))
        value["contract"] = "other"
        raw = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
        with self.assertRaises(ReleaseValidationError):
            validate_manifest(raw, artifact)

    def test_rejects_traversal_and_secret_paths(self):
        artifact = b"opaque"
        for path in ("../escape.py", "/absolute.py", "backend/../escape.py", ".env", "backend/private.pem", "backend/venv/app.py"):
            with self.subTest(path=path):
                value = json.loads(manifest_for(artifact))
                value["files"][0]["path"] = path
                raw = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
                with self.assertRaises(ReleaseValidationError):
                    validate_manifest(raw, artifact)

    def test_rejects_duplicate_and_unsorted_inventory(self):
        artifact = b"opaque"
        entry = {"path": "backend/api.py", "sha256": hashlib.sha256(b"ok").hexdigest(), "size": 2}
        value = json.loads(manifest_for(artifact, [entry, entry]))
        raw = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
        with self.assertRaises(ReleaseValidationError):
            validate_manifest(raw, artifact)

    def test_rejects_artifact_symlink(self):
        artifact = tar_bytes([("backend/api.py", b"ok", "file"), ("backend/link.py", b"", "symlink")])
        files = [
            {"path": "backend/api.py", "sha256": hashlib.sha256(b"ok").hexdigest(), "size": 2},
            {"path": "backend/link.py", "sha256": hashlib.sha256(b"").hexdigest(), "size": 0},
        ]
        manifest = validate_manifest(manifest_for(artifact, files), artifact)
        with self.assertRaises(ReleaseValidationError):
            validate_artifact(artifact, manifest)

    def test_rejects_unlisted_or_changed_artifact_file(self):
        artifact = tar_bytes([("backend/api.py", b"no", "file")])
        manifest = validate_manifest(manifest_for(artifact), artifact)
        with self.assertRaises(ReleaseValidationError):
            validate_artifact(artifact, manifest)

    def test_bundle_requires_exact_entries_and_signature_size(self):
        output = io.BytesIO()
        with tarfile.open(fileobj=output, mode="w:") as archive:
            for name, data in (("manifest.json", b"{}"), ("manifest.sig", b"x" * 64), ("backend.tar.gz", b"artifact")):
                info = tarfile.TarInfo(name)
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
        manifest, signature, artifact = read_bundle(output.getvalue())
        self.assertEqual(manifest, b"{}")
        self.assertEqual(len(signature), 64)
        self.assertEqual(artifact, b"artifact")

    def test_bundle_rejects_extra_entry(self):
        output = io.BytesIO()
        with tarfile.open(fileobj=output, mode="w:") as archive:
            for name in ("manifest.json", "manifest.sig", "backend.tar.gz", "extra"):
                data = b"x" * 64 if name == "manifest.sig" else b"x"
                info = tarfile.TarInfo(name)
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
        with self.assertRaises(ReleaseValidationError):
            read_bundle(output.getvalue())


if __name__ == "__main__":
    unittest.main()
