import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('frontend_transaction',ROOT/'ops/frontend-overlay-transaction.py')
tx=importlib.util.module_from_spec(spec)
spec.loader.exec_module(tx)


class TransactionTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        root=Path(self.temp.name)
        self.active=root/'active'
        self.staged=root/'staged'
        self.backup=root/'backup'
        for path in (self.active,self.staged):
            (path/'_app').mkdir(parents=True)
        (self.active/'index.html').write_text('old-index')
        (self.active/'_app/old.js').write_text('old-assets')
        (self.active/'shared.txt').write_text('old-shared')
        (self.staged/'index.html').write_text('new-index')
        (self.staged/'_app/new.js').write_text('new-assets')
        (self.staged/'shared.txt').write_text('new-shared')
        (self.staged/'newdir').mkdir()
        (self.staged/'newdir/new.txt').write_text('new')

    def tearDown(self):
        self.temp.cleanup()

    def test_install_restore_and_no_directory_rename(self):
        with patch.object(tx.os,'rename',side_effect=OSError(18,'Invalid cross-device link')):
            tx.install(self.active,self.staged,self.backup)
            self.assertEqual((self.active/'index.html').read_text(),'new-index')
            self.assertEqual((self.active/'_app/old.js').read_text(),'old-assets')
            self.assertEqual((self.backup/'index.html').read_text(),'old-index')
            tx.restore(self.active,self.staged,self.backup)
        self.assertEqual((self.active/'index.html').read_text(),'old-index')
        self.assertEqual((self.active/'shared.txt').read_text(),'old-shared')
        self.assertFalse((self.active/'_app/new.js').exists())
        self.assertFalse((self.active/'newdir').exists())

    def test_partial_copy_failure_rolls_back(self):
        original=tx.atomic_copy
        def fail_once(src,dest):
            if src == self.staged/'shared.txt':
                raise OSError('simulated failed write')
            return original(src,dest)
        with patch.object(tx,'atomic_copy',side_effect=fail_once):
            with self.assertRaises(OSError):
                tx.install(self.active,self.staged,self.backup)
        self.assertEqual((self.active/'index.html').read_text(),'old-index')
        self.assertEqual((self.active/'shared.txt').read_text(),'old-shared')
        self.assertFalse((self.active/'_app/new.js').exists())

    def test_symlink_and_file_dir_conflict_rejected(self):
        (self.active/'bad').symlink_to(self.staged/'index.html')
        with self.assertRaises(ValueError):
            tx.install(self.active,self.staged,self.backup)
        (self.active/'bad').unlink()
        (self.active/'newdir').write_text('conflict')
        with self.assertRaises(ValueError):
            tx.install(self.active,self.staged,self.backup)
        self.assertFalse(self.backup.exists())


if __name__=='__main__':
    unittest.main()
