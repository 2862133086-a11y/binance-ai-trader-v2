import hashlib
import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path

from deploy.binance_console_installer import (
    InstallError,
    _bundle_parts,
    _extract_artifact,
    _safe_member_name,
    _validate_manifest,
)


def make_tar(entries, mode="w:"):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode=mode) as archive:
        for name, data, kind in entries:
            info = tarfile.TarInfo(name)
            if kind == "symlink":
                info.type = tarfile.SYMTYPE
                info.linkname = "outside"
                archive.addfile(info)
            elif kind == "directory":
                info.type = tarfile.DIRTYPE
                archive.addfile(info)
            else:
                info.size = len(data)
                info.mode = 0o644
                archive.addfile(info, io.BytesIO(data))
    return output.getvalue()


class ConsoleInstallerTests(unittest.TestCase):
    def test_rejects_traversal_and_noncanonical_paths(self):
        for name in ("../escape", "/absolute", "a/../b", "a//b", "./index.html", "a\\b"):
            with self.subTest(name=name), self.assertRaises(InstallError):
                _safe_member_name(name)

    def test_accepts_simple_relative_paths(self):
        self.assertEqual(_safe_member_name("assets/app.js"), "assets/app.js")
        self.assertEqual(_safe_member_name("assets/"), "assets")

    def test_bundle_requires_exact_three_regular_entries(self):
        bundle = make_tar([
            ("manifest.json", b"{}", "file"),
            ("manifest.sig", b"x" * 64, "file"),
            ("dist.tar.gz", b"gzip", "file"),
        ])
        manifest, signature, artifact = _bundle_parts(bundle)
        self.assertEqual(manifest, b"{}")
        self.assertEqual(len(signature), 64)
        self.assertEqual(artifact, b"gzip")

    def test_bundle_rejects_symlink(self):
        bundle = make_tar([
            ("manifest.json", b"{}", "file"),
            ("manifest.sig", b"x" * 64, "file"),
            ("dist.tar.gz", b"gzip", "symlink"),
        ])
        with self.assertRaises(InstallError):
            _bundle_parts(bundle)

    def test_manifest_digest_and_canonical_form(self):
        artifact = b"sample artifact"
        manifest = {
            "commit_sha": "a" * 40,
            "run_id": 123,
            "artifact_sha256": hashlib.sha256(artifact).hexdigest(),
            "file_count": 1,
            "total_bytes": 10,
        }
        encoded = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
        self.assertEqual(_validate_manifest(encoded, artifact)["run_id"], 123)
        with self.assertRaises(InstallError):
            _validate_manifest(encoded, artifact + b"x")
        with self.assertRaises(InstallError):
            _validate_manifest(json.dumps(manifest).encode(), artifact)

    def test_extracts_only_regular_files_and_checks_manifest_counts(self):
        artifact = make_tar([("index.html", b"hello", "file"), ("assets/app.js", b"12345", "file")], "w:gz")
        manifest = {"file_count": 2, "total_bytes": 10}
        with tempfile.TemporaryDirectory() as temp:
            destination = Path(temp) / "release"
            destination.mkdir()
            _extract_artifact(artifact, destination, manifest)
            self.assertEqual((destination / "index.html").read_bytes(), b"hello")
            self.assertEqual((destination / "assets/app.js").read_bytes(), b"12345")

    def test_extract_rejects_missing_index(self):
        artifact = make_tar([("assets/app.js", b"hello", "file")], "w:gz")
        with tempfile.TemporaryDirectory() as temp:
            destination = Path(temp) / "release"
            destination.mkdir()
            with self.assertRaises(InstallError):
                _extract_artifact(artifact, destination, {"file_count": 1, "total_bytes": 5})

    def test_extract_rejects_symlink(self):
        artifact = make_tar([("index.html", b"hello", "file"), ("assets/link", b"", "symlink")], "w:gz")
        with tempfile.TemporaryDirectory() as temp:
            destination = Path(temp) / "release"
            destination.mkdir()
            with self.assertRaises(InstallError):
                _extract_artifact(artifact, destination, {"file_count": 1, "total_bytes": 5})


if __name__ == "__main__":
    unittest.main()
