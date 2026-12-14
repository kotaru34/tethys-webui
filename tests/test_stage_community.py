import hashlib
import importlib.util
import io
import json
from pathlib import Path
import sqlite3
import tarfile
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("stage_community", Path(__file__).parents[1] / "scripts/stage-community.py")
stage = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(stage)


class StageTests(unittest.TestCase):
    def test_missing_optional_entrypoint(self):
        for config in ({}, {"Entrypoint": None}, {"Entrypoint": []}):
            self.assertEqual(stage.normalized(config, "Entrypoint"), [])
        self.assertNotEqual(stage.normalized({"Entrypoint": ["custom"]}, "Entrypoint"), [])

    def test_archive_rootfs_and_config_checked_even_when_ids_differ(self):
        revision = "a" * 40
        image = "tethys-webui:community-aaaaaaa"
        local_id = "sha256:" + "b" * 64
        config = {"Cmd": ["bash", "start.sh"], "Labels": {"org.opencontainers.image.revision": revision}}
        layers = ["sha256:" + "d" * 64]
        archived = {"config": config, "rootfs": {"diff_ids": layers}, "architecture": "amd64", "os": "linux"}
        local = {"Id": local_id, "Config": {**config, "Entrypoint": None}, "RootFS": {"Layers": layers},
                 "Architecture": "amd64", "Os": "linux"}
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            archive = p / "image.tar.gz"
            with tarfile.open(archive, "w:gz") as t:
                entries = {"manifest.json": [{"RepoTags": [image], "Config": "config.json"}], "config.json": archived}
                for name, value in entries.items():
                    raw = json.dumps(value).encode()
                    info = tarfile.TarInfo(name)
                    info.size = len(raw)
                    t.addfile(info, io.BytesIO(raw))
            (p / "SOURCE_REVISION").write_text(revision)
            (p / "IMAGE_ID").write_text("sha256:" + "c" * 64)
            (p / "SHA256SUMS").write_text(hashlib.sha256(archive.read_bytes()).hexdigest() + "  image.tar.gz\n")
            with patch.object(stage, "inspect", return_value=local):
                self.assertEqual(stage.verify_archive(p, image, revision, local_id), local)
            with patch.object(stage, "inspect", return_value={**local, "RootFS": {"Layers": []}}):
                with self.assertRaisesRegex(RuntimeError, "root filesystem"):
                    stage.verify_archive(p, image, revision, local_id)
            with patch.object(stage, "inspect", return_value={**local, "Config": {**config, "Cmd": ["other"]}}):
                with self.assertRaisesRegex(RuntimeError, "configuration differs"):
                    stage.verify_archive(p, image, revision, local_id)
            with archive.open("ab") as f:
                f.write(b"bad")
            with self.assertRaisesRegex(RuntimeError, "SHA256 mismatch"):
                stage.verify_archive(p, image, revision, local_id)

    def test_online_sqlite_clone_and_config_isolation(self):
        with tempfile.TemporaryDirectory() as td:
            source, target = Path(td) / "live", Path(td) / "stage"
            source.mkdir()
            live = sqlite3.connect(source / "webui.db")
            try:
                live.execute("PRAGMA journal_mode=WAL")
                live.executescript("""
                    CREATE TABLE config(key TEXT PRIMARY KEY, value JSON NOT NULL, updated_at INTEGER);
                    CREATE TABLE model(id TEXT PRIMARY KEY);
                    CREATE TABLE tool(id TEXT PRIMARY KEY, content TEXT);
                    CREATE TABLE memory(id TEXT);
                    CREATE TABLE knowledge(id TEXT);
                    INSERT INTO model VALUES ('model');
                    INSERT INTO tool VALUES ('tool','reviewed');
                    INSERT INTO config VALUES ('rag.embedding_engine','"old"',1);
                """)
                live.commit()
                stage.copy_snapshot(source, target)
                sha = hashlib.sha256(b"reviewed").hexdigest()
                stage.set_config(target / "webui.db", {"rag.embedding_engine": "openai"}, "model", "tool", sha)
                self.assertEqual(live.execute("SELECT value FROM config").fetchone()[0], '"old"')
                with sqlite3.connect(target / "webui.db") as cloned:
                    self.assertEqual(cloned.execute("SELECT value FROM config").fetchone()[0], '"openai"')
                with self.assertRaisesRegex(RuntimeError, "source hash mismatch"):
                    stage.set_config(target / "webui.db", {}, "model", "tool", "f" * 64)
            finally:
                live.close()


if __name__ == "__main__":
    unittest.main()
