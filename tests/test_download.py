import runpy
import sys
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import MagicMock, patch

TOOLBOX = Path(__file__).resolve().parents[1] / "TIGERweb.pyt"


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.arc = MagicMock()
        with patch.dict(sys.modules, arcpy=self.arc):
            self.tool = runpy.run_path(str(TOOLBOX))

    def fetch(self, ids, reply):
        return list(self.tool["_verified_features"]("test", ids, "OID", {}, reply))

    def test_truncated_batch_recovers_only_missing_ids(self):
        requests = []

        def reply(url, params, post):
            ids = list(map(int, params["objectIds"].split(",")))
            requests.append(ids)
            return {"features": [{"attributes": {"OID": ids[0]}}],
                    "exceededTransferLimit": len(ids) > 1}

        result = self.fetch([1, 2, 3], reply)
        self.assertEqual([r["attributes"]["OID"] for r in result], [1, 2, 3])
        self.assertEqual(requests, [[1, 2, 3], [2], [3]])

    def test_unresolved_id_fails(self):
        with self.assertRaisesRegex(self.tool["TIGERwebError"], "Missing object ID 2"):
            self.fetch([2], lambda *a, **kw: {"features": []})

    def test_duplicate_and_unrequested_ids_fail(self):
        for ids in ([1, 1], [42]):
            with self.subTest(ids=ids), self.assertRaises(self.tool["TIGERwebError"]):
                self.fetch([1], lambda *a, **kw: {"features": [
                    {"attributes": {"OID": i}} for i in ids]})

    def test_overwrite_and_rollback(self):
        for overwrite, fail in [(False, False), (True, True), (True, False)]:
            with self.subTest(overwrite=overwrite, fail=fail):
                files = {"stage": "new", "dest": "original"}
                self.arc.Exists.side_effect = files.__contains__
                self.arc.EnvManager.side_effect = lambda **kw: nullcontext()

                def rename(src, dst):
                    if src == "stage" and fail:
                        raise RuntimeError("locked")
                    self.assertNotIn(dst, files)
                    files[dst] = files.pop(src)

                self.arc.management.Rename.side_effect = rename
                self.arc.management.Delete.side_effect = files.pop
                publish = self.tool["_publish"]
                if overwrite and not fail:
                    publish("stage", "dest", overwrite)
                    self.assertEqual(files, {"dest": "new"})
                else:
                    with self.assertRaises((self.tool["TIGERwebError"], RuntimeError)):
                        publish("stage", "dest", overwrite)
                    self.assertEqual(files, {"stage": "new", "dest": "original"})

    def test_failed_second_batch_preserves_destination(self):
        import tempfile
        from types import SimpleNamespace

        download = self.tool["download"]
        sr = SimpleNamespace(factoryCode=4269)
        with tempfile.TemporaryDirectory() as directory:
            destination = str(Path(directory) / "test.gdb" / "tracts")
            datasets = {destination: ["original"]}
            self.arc.Exists.side_effect = datasets.__contains__
            self.arc.management.Delete.side_effect = datasets.pop
            self.arc.env.overwriteOutput = True

            def create(stage, *args):
                datasets[stage] = []
                return []

            def request(url, params, post):
                if "returnIdsOnly" in params:
                    return {"objectIds": [1, 2], "objectIdFieldName": "OBJECTID"}
                if params["objectIds"] == "1":
                    return {"features": [{"attributes": {"OBJECTID": 1}}]}
                return {"features": []}

            with patch.dict(download.__globals__, _create_output=create, _request=request,
                            layer_info=lambda *a: {"geometryType": "esriGeometryPolygon"}):
                with self.assertRaisesRegex(self.tool["TIGERwebError"], "Missing object ID 2"):
                    download("example", 1, destination, out_sr=sr, batch_size=1)
            self.assertEqual(datasets, {destination: ["original"]})
            self.arc.management.Rename.assert_not_called()
            self.assertEqual(self.arc.da.InsertCursor.return_value.__enter__.return_value.insertRow.call_count, 1)

    def test_no_cross_vintage_boundary_fallback(self):
        lookup = MagicMock(return_value=None)
        fn = self.tool["_boundary_source"]
        with patch.dict(fn.__globals__, _find_layer_id=lookup):
            with self.assertRaisesRegex(self.tool["TIGERwebError"], "vintage-matched"):
                fn("historic", "Counties")
        lookup.assert_called_once_with("historic", "Counties")


if __name__ == "__main__":
    unittest.main()
