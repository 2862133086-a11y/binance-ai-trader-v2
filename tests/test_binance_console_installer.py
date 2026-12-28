import hashlib
import io
import json
import os
import tarfile
import tempfile
import unittest
from pathlib import Path
import stat
import subprocess
from unittest.mock import patch

from deploy.package_console_release import package
from deploy.package_research_console_release import package_research_console
import deploy.binance_console_installer as installer

from deploy.binance_console_installer import (
    InstallError,
    _activate_release,
    _bundle_parts,
    _extract_artifact,
    _read_regular_nofollow,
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
    def test_signing_directory_is_public_key_parent(self):
        self.assertEqual(installer.SIGNING_DIR, installer.PUBLIC_KEY.parent)

    def test_rejects_traversal_and_noncanonical_paths(self):
        for name in ("../escape", "/absolute", "a/../b", "a//b", "./index.html", "a\\b"):
            with self.subTest(name=name), self.assertRaises(InstallError):
                _safe_member_name(name)

    def test_accepts_simple_relative_paths(self):
        self.assertEqual(_safe_member_name("assets/app.js"), "assets/app.js")
        self.assertEqual(_safe_member_name("assets/"), "assets")

    def test_incoming_bundle_read_checks_uid_gid_mode_and_link_count(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "bundle.tar"
            path.write_bytes(b"bundle")
            path.chmod(0o600)
            self.assertEqual(_read_regular_nofollow(path, os.getuid(), os.getgid(), 1024), b"bundle")
            with self.assertRaises(InstallError):
                _read_regular_nofollow(path, os.getuid(), os.getgid() + 1, 1024)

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
            "build_timestamp": "2026-12-27T13:00:00Z",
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

    def test_atomic_activation_switches_current_symlink(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            releases = root / "releases"
            releases.mkdir()
            old = releases / "old"
            new = releases / "new"
            old.mkdir()
            new.mkdir()
            current = root / "current"
            current.symlink_to("releases/old")
            _activate_release(root, releases, current, new, "new", "releases/old")
            self.assertEqual(current.resolve(), new.resolve())
            self.assertEqual(os.readlink(current), "releases/new")

    def test_atomic_activation_restores_previous_release_on_verification_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            releases = root / "releases"
            releases.mkdir()
            old = releases / "old"
            new = releases / "new"
            old.mkdir()
            new.mkdir()
            current = root / "current"
            current.symlink_to("releases/old")
            with patch("deploy.binance_console_installer._current_matches", return_value=False):
                with self.assertRaises(InstallError):
                    _activate_release(root, releases, current, new, "new", "releases/old")
            self.assertTrue(current.is_symlink())
            self.assertEqual(os.readlink(current), "releases/old")
            self.assertEqual(current.resolve(), old.resolve())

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


    def test_package_sign_and_verify_round_trip(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            dist = root / "dist"
            dist.mkdir()
            (dist / "index.html").write_text("<html>ok</html>", encoding="utf-8")
            (dist / "assets").mkdir()
            (dist / "assets" / "app.js").write_text("console.log('ok')", encoding="utf-8")
            private_key = root / "private.pem"
            public_key = root / "public.pem"
            subprocess.run(["openssl", "genpkey", "-algorithm", "ED25519", "-out", str(private_key)], check=True)
            subprocess.run(["openssl", "pkey", "-in", str(private_key), "-pubout", "-out", str(public_key)], check=True)
            public_key.chmod(0o644)
            bundle_path = root / "bundle.tar"
            package(dist, bundle_path, "b" * 40, 456, private_key)
            manifest_bytes, signature, artifact = _bundle_parts(bundle_path.read_bytes())
            manifest = _validate_manifest(manifest_bytes, artifact)
            self.assertEqual(manifest["run_id"], 456)
            self.assertRegex(manifest["build_timestamp"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
            real_lstat = os.lstat
            def fake_lstat(path, *args, **kwargs):
                if Path(path) == public_key:
                    return os.stat_result((stat.S_IFREG | 0o644, 1, 1, 1, 0, 0, 0, 0, 0, 0))
                return real_lstat(path, *args, **kwargs)
            with patch.object(installer, "PUBLIC_KEY", public_key), patch(
                "deploy.binance_console_installer.os.lstat", side_effect=fake_lstat
            ):
                installer._verify_signature(manifest_bytes, signature)

    def test_package_rejects_symlink_input(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            dist = root / "dist"
            dist.mkdir()
            (dist / "index.html").write_text("ok", encoding="utf-8")
            (dist / "escape").symlink_to(root / "outside")
            signing_key = root / "signing.pem"
            signing_key.write_text("not-used", encoding="utf-8")
            signing_key.chmod(0o600)
            with self.assertRaises(ValueError):
                package(dist, root / "bundle.tar", "c" * 40, 1, signing_key)


    def test_research_console_release_contains_only_allowlisted_static_files(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "research-console"
            source.mkdir()
            (source / "index.html").write_text("<html>research</html>", encoding="utf-8")
            (source / "app.js").write_text("console.log('research')", encoding="utf-8")
            (source / "styles.css").write_text("body{}", encoding="utf-8")
            (source / "README.md").write_text("documentation is not shipped", encoding="utf-8")
            (source / "app.test.js").write_text("tests are not shipped", encoding="utf-8")
            key = root / "release.pem"
            subprocess.run(
                ["openssl", "genpkey", "-algorithm", "ED25519", "-out", str(key)],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            key.chmod(0o600)
            bundle_path = root / "research-console-release.tar"
            package_research_console(source, bundle_path, "d" * 40, 789, key)
            manifest_bytes, signature, artifact = _bundle_parts(bundle_path.read_bytes())
            manifest = _validate_manifest(manifest_bytes, artifact)
            self.assertEqual(manifest["file_count"], 3)
            with tarfile.open(fileobj=io.BytesIO(artifact), mode="r:gz") as archive:
                names = sorted(member.name for member in archive.getmembers() if member.isfile())
            self.assertEqual(names, ["app.js", "index.html", "styles.css"])
            self.assertEqual(len(signature), 64)

    def test_research_console_packager_rejects_source_maps_and_secret_like_files(self):
        for filename in ("app.js.map", ".env.production", "release.pem", "signing.key"):
            with self.subTest(filename=filename), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                source = root / "research-console"
                source.mkdir()
                (source / "index.html").write_text("ok", encoding="utf-8")
                (source / filename).write_text("forbidden", encoding="utf-8")
                key = root / "signing.pem"
                subprocess.run(
                    ["openssl", "genpkey", "-algorithm", "ED25519", "-out", str(key)],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                key.chmod(0o600)
                with self.assertRaises(ValueError):
                    package_research_console(source, root / "bundle.tar", "e" * 40, 1, key)

    def test_research_console_packager_rejects_symlink_anywhere_in_source(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "research-console"
            source.mkdir()
            for name in ("index.html", "app.js", "styles.css"):
                (source / name).write_text("ok", encoding="utf-8")
            (source / "unexpected-link").symlink_to(root / "outside")
            key = root / "signing.pem"
            subprocess.run(
                ["openssl", "genpkey", "-algorithm", "ED25519", "-out", str(key)],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            key.chmod(0o600)
            with self.assertRaises(ValueError):
                package_research_console(source, root / "bundle.tar", "f" * 40, 2, key)


    def test_failed_release_cleanup_preserves_release_when_current_points_to_it(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            releases = root / "releases"
            releases.mkdir()
            target = releases / "new"
            target.mkdir()
            current = root / "current"
            current.symlink_to("releases/new")
            with patch.object(installer, "_current_matches", return_value=True):
                installer._cleanup_failed_release(releases, current, target)
            self.assertTrue(target.is_dir())
            self.assertEqual(current.resolve(), target.resolve())

    def test_failed_release_cleanup_removes_release_when_current_is_elsewhere(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            releases = root / "releases"
            releases.mkdir()
            target = releases / "new"
            target.mkdir()
            current = root / "current"
            current.symlink_to("releases/old")
            with patch.object(installer, "_current_matches", return_value=False):
                installer._cleanup_failed_release(releases, current, target)
            self.assertFalse(target.exists())

    def test_failed_release_cleanup_preserves_release_when_current_state_is_ambiguous(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            releases = root / "releases"
            releases.mkdir()
            target = releases / "new"
            target.mkdir()
            current = root / "current"
            current.symlink_to("releases/new")
            with patch.object(installer, "_current_matches", side_effect=OSError("unreadable current pointer")):
                installer._cleanup_failed_release(releases, current, target)
            self.assertTrue(target.is_dir())
            self.assertEqual(current.resolve(), target.resolve())


    def test_failed_release_cleanup_removes_release_when_current_pointer_is_absent(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            releases = root / "releases"
            releases.mkdir()
            target = releases / "new"
            target.mkdir()
            current = root / "current"
            installer._cleanup_failed_release(releases, current, target)
            self.assertFalse(target.exists())


    def test_failed_activation_keeps_target_if_symlink_rollback_raises(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            releases = root / "releases"
            releases.mkdir()
            old = releases / "old"
            new = releases / "new"
            old.mkdir()
            new.mkdir()
            current = root / "current"
            current.symlink_to("releases/old")
            with patch.object(installer, "_current_matches", return_value=False), patch.object(
                installer, "_restore_current", side_effect=OSError("rollback failed")
            ):
                with self.assertRaises(OSError):
                    _activate_release(root, releases, current, new, "new", "releases/old")
            installer._cleanup_failed_release(releases, current, new)
            self.assertTrue(new.is_dir())
            self.assertEqual(current.resolve(), new.resolve())


if __name__ == "__main__":
    unittest.main()
