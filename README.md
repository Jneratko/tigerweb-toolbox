# TIGERweb Toolbox for ArcGIS Pro

Pulls Census TIGER/Line geography straight from the TIGERweb REST API
(`https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb`) into a
file geodatabase feature class. You don't need to download any shapefiles.

This independent ArcGIS Pro toolbox uses boundary data provided by the [U.S. Census Bureau through TIGERweb](https://www.census.gov/data/developers/data-sets/TIGERweb-map-service.html).

## Install
1. Copy `TIGERweb.pyt` somewhere permanent (for example, next to your project).
2. In ArcGIS Pro, go to **Catalog pane → Toolboxes**, right-click, choose **Add Toolbox**, and pick `TIGERweb.pyt`.

You don't need extra packages. It uses only `arcpy` and the Python standard library.

## Tools

### Download TIGERweb Data
| Parameter | Notes |
|---|---|
| TIGERweb Service (vintage) | `tigerWMS_Current`, `tigerWMS_ACS2025`, `tigerWMS_Census2020`, `tigerWMS_Census2010`, `tigerWMS_PhysicalFeatures` (roads, rail, water), and others. The list is read live from TIGERweb. |
| Layer | For example: States, Counties, Census Tracts, Census Block Groups, 2020 Census Blocks, Incorporated Places, ZCTAs, Congressional Districts, CBSAs, Urban Areas. Labels layers are hidden. When you switch vintages, the tool keeps the same geography if that vintage has it. |
| States / Counties | Optional, and you can pick more than one. Pick states first, then the county list fills in. |
| Area of Interest | Optional. The tool dissolves the selected features. Points and lines receive a small buffer of 0.0001 degrees in NAD83. Polygon AOIs give you explicit control over the search area. |
| Area Filter Mode | `HAVE_THEIR_CENTER_IN` (default) skips neighbors that only touch the boundary. `INTERSECT` keeps anything that touches the area. |
| Additional SQL Where | Uses TIGERweb field names, for example `AREALAND > 1000000` or `NAME LIKE '%Park%'`. |
| Output Coordinate System | Default is NAD83 (EPSG 4269), the native TIGER/Line coordinate system. |
| Generalize Tolerance | Leave blank for full detail. Set it to simplify the geometry, in output units. |
| Features per Request | Default is 1000. Batches are capped by the service limit. Incomplete responses are checked by object ID and missing IDs are retried. |

How the filters work:
- If the layer has `STATE`/`COUNTY` fields (tracts, block groups, blocks, counties, places, and so on), the state and county picks become an exact attribute query.
- If the layer has no such fields (ZCTAs, CBSAs, urban areas, roads, water), the tool uses the selected service’s boundary layer for spatial filtering. If that service lacks the required boundaries, supply your own vintage-matched AOI.

### Add TIGERweb Map Service
Adds a live TIGERweb map service to the active map. Use it as a reference layer for display only.

## Python / ModelBuilder
```python
import arcpy
arcpy.ImportToolbox(r"C:\path\to\TIGERweb.pyt")
arcpy.tigerweb.DownloadTIGERweb(
    "tigerWMS_ACS2023", "Census Block Groups [10]",
    ["06 - California"], ["06075 - San Francisco County"],
    None, "HAVE_THEIR_CENTER_IN", None,
    r"C:\data\census.gdb\sf_blockgroups")
```
Layer values look like `<name> [<layer id>]`. Only the id in brackets matters, so check it against the tool's dropdown for your vintage.

## Notes
- Large requests retrieve the candidate ID list in memory. National block groups are about 240k features. All blocks for a large state means millions of vertices.
- Output fields keep the TIGERweb names (`GEOID`, `STATE`, `COUNTY`, `TRACT`, `AREALAND`, and so on). `GEOID` joins directly to Census API / data.census.gov tables.
- Field types follow the service schema. The ACS 2023 block-group service publishes `AREALAND` and `AREAWATER` as Double. Source Big Integer fields map to Big Integer on Pro 3.2+ and Double on older versions.
- If you're behind a corporate proxy, Python's network calls follow the `HTTPS_PROXY` environment variable.

## Spatial filtering and privacy

For a spatial query the toolbox sends the NAD83 **bounding rectangle** of the filter area to the Census service. It also sends applicable SQL and geography filters. The exact local test uses the downloaded geometry before optional output simplification. An intersecting feature is returned whole. Polygon center mode uses the label point, line center mode uses the halfway point along the line, and multipoint center mode uses the first point. Points on the polygon boundary can be selected with INTERSECT.

## Output behavior

Choose a new or existing feature class in a file geodatabase. The tool writes to a unique staging feature class and verifies its count before publishing. Overwriting requires the ArcGIS overwrite setting. A successful zero-match query yields an empty feature class, including when replacing an existing output. Failed replacements attempt to restore the original. If a lock prevents restoration, the error identifies the retained backup. Forced termination during the final rename can leave staging or backup feature classes in the geodatabase.

## Verification

From the repository root, run the offline regression suite with any supported Pro Python 3 interpreter:

    python -m unittest discover -s tests -v

With an initialized ArcGIS Pro license and access to TIGERweb, run:

    python tests/smoke_pro.py

The smoke test uses a temporary file geodatabase and compares the complete list of ACS 2023 San Francisco County block-group GEOIDs against an independent Census query. Success prints the matching feature count and Pro version. Verified in ArcGIS Pro 3.8.1: all 681 output GEOIDs matched the independent Census query.

In a disposable Pro project, check Add TIGERweb Map Service with an active map and again without an active map. Test a selected polygon AOI in both filter modes. Repeat with a positive generalization tolerance and compare the selected GEOIDs. Finally, interrupt a multi-batch download targeting a disposable existing output and verify that its original records remain intact.
