import gzip
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from zipfile import ZipFile, ZipInfo

from mip_to_cp.__main__ import execute, interface
from mip_to_cp.prepare import preferred_models


INDEX = """实例,Benchmark_v2,有建模源码或同族模板,可由AMPL读取,AMPL有对应实例数据,有MiniZinc源码,有问题描述,二元变量数,一般整数变量数,连续变量数,约束数
one,1,0,0,0,0,0,3,0,0,1
two,0,0,0,0,0,0,3,0,0,1
mixed,1,0,0,0,0,0,3,0,1,1
"""


class PrepareTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.instances = self.data / 'instances'
        self.index = self.data / 'index' / 'MIPLIB2017_index.csv'
        self.bundle = self.data / 'MIPLIB2017_offline_index.zip'
        self.collection = self.data / 'collection.zip'
        with ZipFile(self.bundle, 'w') as archive:
            archive.writestr(self.index.name, INDEX)
            archive.writestr('official/miplib2017-v38.solu', '=opt= one 1')
            archive.writestr('official/raw_data.zip', b'unused')

    def prepare(self):
        output = io.StringIO()
        with redirect_stdout(output):
            args = interface().parse_args(['prepare', str(self.data)])
            self.assertEqual(execute(args), 0)
        return output.getvalue()

    def test_prepare_archives_and_repeat(self):
        self.assertEqual(interface().parse_args(['prepare']).data, Path('../data/miplib2017'))
        with ZipFile(self.collection, 'w') as archive:
            archive.writestr('collection/one.mps.gz', gzip.compress(b'ONE'))
            archive.writestr('two.mps', b'TWO')
            archive.writestr('mixed.mps', b'MIXED')
            archive.writestr('unknown.mps', b'UNKNOWN')
        with ZipFile(self.data / 'models.zip', 'w') as archive:
            archive.writestr('model.mod', 'var x;')
        summary = self.prepare()
        self.assertIn('Benchmark 1/1  Collection 2/2', summary)
        self.assertIn('models.zip', summary)
        self.assertEqual({p.name for p in self.instances.iterdir()}, {'one.mps.gz', 'two.mps'})
        self.assertFalse((self.data / 'models').exists())
        self.assertFalse((self.index.parent / 'official/raw_data.zip').exists())
        self.assertTrue((self.index.parent / 'official/miplib2017-v38.solu').exists())
        state = {p: p.stat().st_mtime_ns for p in self.data.rglob('*')}
        self.assertEqual(self.prepare(), summary)
        self.assertEqual(state, {p: p.stat().st_mtime_ns for p in self.data.rglob('*')})
        existing = self.instances / 'two.mps'
        existing.write_bytes(b'NEW')
        with self.assertRaisesRegex(ValueError, '内容不同'):
            self.prepare()
        self.assertEqual(existing.read_bytes(), b'NEW')

    def test_models_archive_has_priority_over_an_empty_directory(self):
        folder = self.data / 'models'
        archive = self.data / 'models.zip'
        self.assertEqual(preferred_models(self.data), folder)
        folder.mkdir()
        archive.touch()
        self.assertEqual(preferred_models(self.data), archive)
        (folder / 'fixture.mod').touch()
        self.assertEqual(preferred_models(self.data), folder)

    def test_missing_or_partially_extracted(self):
        with self.assertRaisesRegex(ValueError, 'collection.zip'):
            self.prepare()
        self.bundle.unlink()
        sub = self.instances / 'sub'
        sub.mkdir(parents=True)
        (sub / 'one.mps').write_bytes(b'ONE')
        self.assertIn('Benchmark 1/1  Collection 1/2', self.prepare())
        (self.data / 'models').mkdir()
        self.assertIn('models/', self.prepare())
        (self.instances / 'one.mps.gz').touch()
        with self.assertRaisesRegex(ValueError, '重名'):
            self.prepare()
        self.index.unlink()
        with self.assertRaisesRegex(ValueError, 'MIPLIB2017_offline_index.zip'):
            self.prepare()

    def test_reject_unsafe_and_duplicate_members_before_writing(self):
        link = ZipInfo('two.mps')
        link.create_system = 3
        link.external_attr = 0o120777 << 16
        for name in ('../two.mps', '/two.mps', link, 'sub/one.mps.gz'):
            with self.subTest(name=name):
                with ZipFile(self.collection, 'w') as archive:
                    archive.writestr('one.mps', b'ONE')
                    archive.writestr(name, b'TWO')
                with self.assertRaisesRegex(ValueError, '重名|无效'):
                    self.prepare()
                self.assertFalse(self.instances.exists())
        self.instances.symlink_to(self.data, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, '符号链接'):
            self.prepare()
