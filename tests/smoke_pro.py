"""Run with a signed-in ArcGIS Pro Python interpreter and internet access."""
import json
import tempfile
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

import arcpy

SERVICE = "tigerWMS_ACS2023"
QUERY = ("https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/"
         + SERVICE + "/MapServer/10/query")


def main():
    params = {"where": "STATE='06' AND COUNTY='075'", "outFields": "GEOID",
              "returnGeometry": "false", "f": "json"}
    with urlopen(QUERY + "?" + urlencode(params), timeout=60) as reply:
        data = json.load(reply)
    assert not data.get("exceededTransferLimit"), "Reference query was incomplete"
    expected = [f["attributes"]["GEOID"] for f in data["features"]]
    assert expected and len(expected) == len(set(expected))
    toolbox = arcpy.ImportToolbox(str(Path(__file__).resolve().parents[1] / "TIGERweb.pyt"))
    with tempfile.TemporaryDirectory() as tmp:
        gdb = arcpy.management.CreateFileGDB(tmp, "sample.gdb")[0]
        output = str(Path(gdb) / "sf_blockgroups")
        toolbox.DownloadTIGERweb(SERVICE, "Census Block Groups [10]",
                                 ["06 - California"], ["06075 - San Francisco County"],
                                 None, "HAVE_THEIR_CENTER_IN", None, output)
        with arcpy.da.SearchCursor(output, ["GEOID"]) as rows:
            actual = [row[0] for row in rows]
        assert sorted(actual) == sorted(expected), "GEOIDs differ from Census"
        arcpy.management.ClearWorkspaceCache()
    print("Verified", len(actual), "GEOIDs in ArcGIS Pro", arcpy.GetInstallInfo()["Version"])


if __name__ == "__main__":
    main()
