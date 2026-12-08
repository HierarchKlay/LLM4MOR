import gzip
import io
import tarfile
import tempfile
import unittest
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from mip_to_cp.attachments import archive_evidence


class ArchiveEvidenceTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "local-download.zip"

    def bundle(self, files):
        with ZipFile(self.path, "w", compression=ZIP_DEFLATED) as archive:
            for name, data in files.items():
                archive.writestr(name, data)

    def test_academic_timetable_model_and_matching_data(self):
        stem = "Joshua_Friedman/models/academicTimeTableSmall"
        model, data = stem + ".mod", stem + ".dat"
        files = {model: "set Lectures; var start{Lectures} integer;", data: "set Lectures := A B;"}
        self.bundle({**files, "official/miplib2017-v38.solu": "=opt= sample 1"})
        result = archive_evidence(self.path, {"source_location": model, "data_note": data})
        self.assertEqual(result, {"models.zip!" + k: v for k, v in files.items()})
        self.assertEqual(archive_evidence(self.path, {"source_location": "absent.mod"}), {})

    def test_nested_challenge_and_expert_gate(self):
        container = "Gleb_Belov3/models/models_MZN_MiniZinc_Challenge_2012_2016.tar.gz"
        model = "challenge_2012_2016/mznc12-problems/train/train.mzn"
        data = "challenge_2012_2016/mznc12-problems/train/instance.2.dzn"
        tar = io.BytesIO()
        with tarfile.open(fileobj=tar, mode="w:gz") as archive:
            for name, text in [(model, b"var int: x;\nsolve minimize x;"), (data, b"n = 5;")]:
                entry = tarfile.TarInfo("./" + name)
                entry.size = len(text)
                archive.addfile(entry, io.BytesIO(text))
        self.bundle({container: tar.getvalue(), data: "n = 999;"})
        row = {"source_location": container + "!" + model, "data_note": data}
        prefix = "models.zip!" + container + "!"
        self.assertEqual(archive_evidence(self.path, row), {prefix + data: "n = 5;"})
        self.assertEqual(archive_evidence(self.path, row, allow_reference_mzn=True),
                         {prefix + model: "var int: x;\nsolve minimize x;", prefix + data: "n = 5;"})

    def test_nested_zip_compression_and_truncation(self):
        inner = io.BytesIO()
        with ZipFile(inner, "w") as archive:
            archive.writestr("ns5221106.mod", "var x integer;")
        self.bundle({"models/ampl_models.zip": inner.getvalue(),
                     "models/model.mod.gz": gzip.compress(("结构" * 25000).encode())})
        row = {"source_location": "models/ampl_models.zip!ns5221106.mod | models/model.mod.gz",
               "data_note": "内嵌在 .mod 中"}
        result = archive_evidence(self.path, row)
        self.assertEqual(result["models.zip!models/ampl_models.zip!ns5221106.mod"], "var x integer;")
        text = result["models.zip!models/model.mod.gz"]
        self.assertLessEqual(len(text), 12000)
        self.assertIn("[TRUNCATED:", text)

    def test_answer_artifacts_and_unsafe_paths_are_excluded(self):
        data = {"../case.mod": "outside", "/abs.mod": "absolute", "safe.txt": "=opt= case 42",
                "suite/solutions/notes.dat": "x=1;", "game.sol.txt": "x=3;",
                "case.solution.dat": "x=4;", "expert.mzn.txt": "var int: x;"}
        self.bundle(data)
        self.assertEqual(archive_evidence(self.path, {"source_location": " | ".join(data)}), {})

    def test_package_only_source_does_not_guess(self):
        self.bundle({"family/models.zip": b"not needed", "alternative.mod": "var y;"})
        row = {"source_location": "family/models.zip", "data_note": "未匹配到该实例的数据文件"}
        self.assertEqual(archive_evidence(self.path, row), {})
