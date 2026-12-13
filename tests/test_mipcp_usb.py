"""Installer checks with temporary application and runtime directories."""

from hashlib import sha256
import io
import json
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from scripts.usb_install import APP, INDEX, KIT, MARKER, activate, current, install


class InstallTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.stage = self.work / 'stage'
        self.stage.mkdir()
        (self.work / KIT).mkdir(parents=True)
        (self.work / KIT / MARKER).write_text('{"sha256": "runtime"}')
        (self.work / APP / 'runs').mkdir(parents=True)
        (self.work / APP / MARKER).write_text('{"revision": "older", "timestamp": 1}')
        self.history = self.work / APP / 'runs/notes'
        self.history.write_text('retain me')

    def package(self, *, corrupt=False):
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode='w:gz') as archive:
            archive.addfile(tarfile.TarInfo('new.py'))
        payload = {'__main__.py': b'', 'app.tar.gz': data.getvalue()}
        manifest = {'revision': 'newer', 'timestamp': 2,
                    'sha256': {k: sha256(v).hexdigest() for k, v in payload.items()}}
        if corrupt:
            payload['app.tar.gz'] = b'bad'
        stream = io.BytesIO()
        with ZipFile(stream, 'w') as out:
            for name, value in payload.items():
                out.writestr(name, value)
            out.writestr('manifest.json', json.dumps(manifest))
        return ZipFile(stream)

    def test_code_only_reuses_runtime_and_history(self):
        inode = self.history.stat().st_ino
        with self.package() as archive, patch('scripts.usb_install.subprocess.run') as doctor:
            self.assertTrue(install(archive, self.stage, self.work))
        doctor.assert_called_once()
        self.assertEqual(self.history.stat().st_ino, inode)
        self.assertEqual(current(self.work / APP)['revision'], 'newer')
        self.assertTrue((self.work / APP / 'new.py').exists())
        self.assertEqual(current(self.work / KIT)['sha256'], 'runtime')
        self.assertFalse((self.work / INDEX).exists())
        backup, = self.work.glob('mipcp-backup-*')
        self.assertEqual(current(backup / APP)['revision'], 'older')

    def test_checksum_and_preflight_failures_keep_old_install(self):
        with self.package(corrupt=True) as archive, self.assertRaisesRegex(ValueError, '校验失败'):
            install(archive, self.stage, self.work)
        (self.work / 'retry').mkdir()
        with self.package() as archive, patch('scripts.usb_install.subprocess.run',
                side_effect=subprocess.CalledProcessError(1, 'doctor')), self.assertRaises(subprocess.CalledProcessError):
            install(archive, self.work / 'retry', self.work)
        self.assertEqual(current(self.work / APP)['revision'], 'older')
        self.assertEqual(self.history.read_text(), 'retain me')

    def test_rollback_and_unmanaged_folder(self):
        (self.stage / APP).mkdir()
        with self.assertRaises(OSError):
            activate(self.stage, self.work, [APP, KIT])  # Second staged folder is missing.
        self.assertEqual(current(self.work / KIT)['sha256'], 'runtime')
        self.assertEqual(self.history.read_text(), 'retain me')
        (self.work / APP / MARKER).unlink()
        with self.assertRaisesRegex(ValueError, '未覆盖'):
            current(self.work / APP)
