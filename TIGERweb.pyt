# -*- coding: utf-8 -*-
"""
TIGERweb.pyt - ArcGIS Pro Python Toolbox for the Census Bureau TIGERweb REST API
==============================================================================

Pull TIGER/Line geography (states, counties, tracts, block groups, blocks,
places, ZCTAs, school districts, congressional/legislative districts, CBSAs,
urban areas, roads, water, ...) straight from

    https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb

into a feature class, with no shapefile downloads.

Tools
-----
* Download TIGERweb Data   - pick a vintage (Current, ACS 20xx, Census 2020/2010),
                             a layer, optional state/county/AOI/SQL filters,
                             and get a local feature class.
* Add TIGERweb Map Service - add a live TIGERweb map service to the active map
                             for reference/visual use.

Install: Catalog pane > Toolboxes > right-click > Add Toolbox > TIGERweb.pyt

Scripting:
    arcpy.ImportToolbox(r"C:\\path\\TIGERweb.pyt")
    arcpy.tigerweb.DownloadTIGERweb(
        "tigerWMS_Current", "Census Tracts [8]", ["06 - California"],
        ["06075 - San Francisco County"], None, "HAVE_THEIR_CENTER_IN", None,
        r"C:\\data\\census.gdb\\sf_tracts")
"""

import uuid
import datetime
import json
import os
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request

import arcpy

# --------------------------------------------------------------------------
# Constants
# --------------------------------------------------------------------------
ROOT_URL = "https://tigerweb.geo.census.gov/arcgis/rest/services"
FOLDER = "TIGERweb"
DEFAULT_SERVICE = "tigerWMS_Current"
USER_AGENT = "ArcGIS-Pro-TIGERweb-Toolbox/1.0"
NAD83_WKID = 4269  # native coordinate system of TIGER/Line products

# Used only if the services directory cannot be reached when the tool opens.
FALLBACK_SERVICES = [
    "tigerWMS_Current", "tigerWMS_ACS2025", "tigerWMS_ACS2024",
    "tigerWMS_ACS2023", "tigerWMS_ACS2022", "tigerWMS_ACS2021",
    "tigerWMS_Census2020", "tigerWMS_Census2010", "tigerWMS_CurrentBlocks",
    "tigerWMS_PhysicalFeatures",
]

GEOMETRY_TYPES = {
    "esriGeometryPolygon": "POLYGON",
    "esriGeometryPolyline": "POLYLINE",
    "esriGeometryPoint": "POINT",
    "esriGeometryMultipoint": "MULTIPOINT",
}

SKIP_FIELD_TYPES = {"esriFieldTypeOID", "esriFieldTypeGeometry",
                    "esriFieldTypeBlob", "esriFieldTypeRaster",
                    "esriFieldTypeXML"}

SPATIAL_MODES = ["HAVE_THEIR_CENTER_IN", "INTERSECT"]

# Module-level caches so tool validation doesn't hit the network repeatedly.
_CACHE = {}


class TIGERwebError(Exception):
    pass


# --------------------------------------------------------------------------
# HTTP helpers
# --------------------------------------------------------------------------
def _request(url, params=None, post=False, retries=4, timeout=180):
    """Call an ArcGIS REST endpoint and return parsed JSON (f=json)."""
    params = dict(params or {})
    params["f"] = "json"
    body = urllib.parse.urlencode(params)
    headers = {"User-Agent": USER_AGENT}
    if post:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        req = urllib.request.Request(url, data=body.encode("utf-8"), headers=headers)
    else:
        req = urllib.request.Request(url + "?" + body, headers=headers)

    last_err = None
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, socket.timeout, ConnectionError,
                ValueError) as exc:
            last_err = exc
            if attempt + 1 < retries:
                time.sleep(2 ** attempt)
            continue
        if isinstance(payload, dict) and "error" in payload:
            err = payload["error"]
            details = "; ".join(err.get("details") or [])
            raise TIGERwebError("TIGERweb error {}: {} {}".format(
                err.get("code"), err.get("message"), details).strip())
        return payload
    raise TIGERwebError("Could not reach {} after {} attempts: {}".format(
        url, retries, last_err))


def _cached(key, func):
    if key not in _CACHE:
        _CACHE[key] = func()
    return _CACHE[key]


def service_url(service):
    service = service.split("/")[-1]
    return "{}/{}/{}/MapServer".format(ROOT_URL, FOLDER, service)


def _lookup(url, params=None, post=False):
    return _request(url, params, post=post, retries=1, timeout=5)


def list_services():
    """Service names in the TIGERweb folder; tigerWMS_* (vintages) first."""
    def fetch():
        data = _lookup("{}/{}".format(ROOT_URL, FOLDER))
        names = [s["name"].split("/")[-1] for s in data.get("services", [])
                 if s.get("type") == "MapServer"]

        def key(n):
            year = re.search(r"(\d{4})$", n)
            year = -int(year.group(1)) if year else 0
            if n == DEFAULT_SERVICE:
                return (0, 0, n)
            if n.startswith("tigerWMS_ACS"):
                return (1, year, n)          # newest ACS vintage first
            if n.startswith("tigerWMS_Census"):
                return (2, year, n)
            if n.startswith("tigerWMS_"):
                return (3, year, n)
            return (4, 0, n)                 # thematic services
        return sorted(names, key=key)
    try:
        return _cached("services", fetch)
    except Exception:
        return list(FALLBACK_SERVICES)


def service_info(service):
    return _cached(("svc", service), lambda: _lookup(service_url(service)))


def layer_info(service, layer_id):
    return _cached(("lyr", service, layer_id),
                   lambda: _request("{}/{}".format(service_url(service), layer_id)))


def layer_choices(service):
    """Value-list labels like 'Census Tracts [8]' for downloadable layers."""
    layers = service_info(service).get("layers", [])
    by_id = {l["id"]: l for l in layers}
    usable = [l for l in layers
              if l.get("type") == "Feature Layer"
              and not l["name"].strip().lower().endswith("labels")]
    name_counts = {}
    for l in usable:
        name_counts[l["name"]] = name_counts.get(l["name"], 0) + 1

    labels = []
    for l in usable:
        label = "{} [{}]".format(l["name"], l["id"])
        parent = by_id.get(l.get("parentLayerId", -1))
        if parent:
            label += " - " + parent["name"]
        if name_counts[l["name"]] > 1 and (l.get("minScale") or l.get("maxScale")):
            label += " (1:{:,}-1:{:,})".format(int(l.get("maxScale") or 0),
                                              int(l.get("minScale") or 0))
        labels.append(label)
    return labels


def parse_layer_id(label):
    m = re.search(r"\[(\d+)\]", label or "")
    if not m:
        raise TIGERwebError("Could not read a layer id from '{}'".format(label))
    return int(m.group(1))


def _find_layer_id(service, name):
    for l in service_info(service).get("layers", []):
        if l.get("type") == "Feature Layer" and l["name"].strip().lower() == name.lower():
            return l["id"]
    return None


def _boundary_source(service, name):
    """(service, layer_id) of the States/Counties layer to use with `service`."""
    lid = _find_layer_id(service, name)
    if lid is None:
        raise TIGERwebError("{} has no {} layer. Supply a vintage-matched polygon AOI.".format(service, name))
    return service, lid


def _matching_ids(url, params, request):
    result = request(url, dict(params, returnIdsOnly="true"), post=True)
    if "objectIds" not in result or result.get("exceededTransferLimit"):
        raise TIGERwebError("Incomplete object ID response from " + url)
    return sorted(set(result["objectIds"] or [])), result.get("objectIdFieldName")


def _verified_features(url, ids, oid, params, request):
    """Yield each requested feature once. Split limited responses and retry omissions."""
    try:
        result = request(url, dict(params, objectIds=",".join(map(str, ids))), post=True)
    except TIGERwebError:
        if len(ids) <= 25:
            raise
        middle = len(ids) // 2
        for part in (ids[:middle], ids[middle:]):
            yield from _verified_features(url, part, oid, params, request)
        return
    expected = set(ids)
    found = {}
    for feature in result.get("features", []):
        key = feature["attributes"].get(oid)
        if key not in expected or key in found:
            raise TIGERwebError("Unexpected or duplicate object ID: {}".format(key))
        found[key] = feature
    yield from found.values()
    missing = [key for key in ids if key not in found]
    if missing:
        if len(ids) == 1:
            raise TIGERwebError("Missing object ID {} at {}".format(ids[0], url))
        size = max(1, len(ids) // 2)
        for start in range(0, len(missing), size):
            yield from _verified_features(url, missing[start:start + size], oid, params, request)


def _boundary_features(service, lid, where, fields, geometry=False):
    url = "{}/{}/query".format(service_url(service), lid)
    request = _request if geometry else _lookup
    ids, oid = _matching_ids(url, {"where": where}, request)
    if ids and not oid:
        raise TIGERwebError("Boundary query omitted its object ID field.")
    for start in range(0, len(ids), 250):
        params = {"outFields": fields + "," + oid, "returnGeometry": str(geometry).lower(),
                  "outSR": NAD83_WKID}
        yield from _verified_features(url, ids[start:start + 250], oid, params, request)


def list_states(service):
    """['01 - Alabama', ...] using the selected vintage's States layer."""
    def fetch():
        svc, lid = _boundary_source(service, "States")
        features = _boundary_features(svc, lid, "1=1", "STATE,NAME")
        return ["{} - {}".format(f["attributes"]["STATE"], f["attributes"]["NAME"])
                for f in sorted(features, key=lambda row: row["attributes"]["NAME"])]
    return _cached(("states", service), fetch)


def list_counties(service, state_codes):
    """['06075 - San Francisco County', ...] for the given state FIPS codes."""
    key = ("counties", service, tuple(sorted(state_codes)))

    def fetch():
        svc, lid = _boundary_source(service, "Counties")
        where = "STATE IN ({})".format(",".join("'{}'".format(s) for s in state_codes))
        features = _boundary_features(svc, lid, where, "STATE,COUNTY,NAME")
        return ["{}{} - {}".format(f["attributes"]["STATE"], f["attributes"]["COUNTY"],
                                   f["attributes"]["NAME"])
                for f in sorted(features, key=lambda row: row["attributes"]["NAME"])]
    return _cached(key, fetch)


def _codes(values):
    """'06 - California' -> '06'; '06075 - San Francisco County' -> '06075'."""
    out = []
    for v in values or []:
        code = str(v).split(" - ")[0].strip().strip("'")
        if code:
            out.append(code)
    return out


def _as_list(value):
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value if v not in (None, "")]
    text = str(value)
    if not text:
        return []
    # Multivalue string params arrive as "a;b;c", sometimes quoted.
    return [v.strip().strip("'") for v in text.split(";") if v.strip()]


# --------------------------------------------------------------------------
# Geometry helpers
# --------------------------------------------------------------------------
def _fetch_boundary(service, layer_name, where, expected_codes):
    """Union of boundary polygons (NAD83) matching `where`."""
    svc, lid = _boundary_source(service, layer_name)
    geom = None
    found = set()
    for f in _boundary_features(svc, lid, where, "GEOID", geometry=True):
        found.add(f["attributes"]["GEOID"])
        g = f.get("geometry")
        if not g:
            raise TIGERwebError("Boundary feature has no geometry.")
        g["spatialReference"] = {"wkid": NAD83_WKID}
        shp = arcpy.AsShape(g, True)
        geom = shp if geom is None else geom.union(shp)
    missing = set(expected_codes) - found
    if missing:
        raise TIGERwebError("Missing boundary GEOIDs: " + ", ".join(sorted(missing)))
    if geom is None:
        raise TIGERwebError("No {} matched: {}".format(layer_name.lower(), where))
    return geom


def _aoi_geometry(aoi):
    """Dissolved AOI geometry (honours selections) in NAD83."""
    sr = arcpy.SpatialReference(NAD83_WKID)
    tmp = "memory\\aoi_" + uuid.uuid4().hex
    geom = None
    try:
        arcpy.management.Dissolve(aoi, tmp)
        with arcpy.da.SearchCursor(tmp, ["SHAPE@"], spatial_reference=sr) as cur:
            for (g,) in cur:
                if g is not None:
                    geom = g if geom is None else geom.union(g)
    finally:
        if arcpy.Exists(tmp):
            arcpy.management.Delete(tmp)
    if geom is None:
        raise TIGERwebError("The area-of-interest layer has no features.")
    if geom.type == "polygon":
        return geom
    # Points/lines: buffer slightly (~10 m) so they act as an area.
    return geom.buffer(0.0001)


def _rep_point(shape):
    if shape.type == "polygon":
        return arcpy.PointGeometry(shape.labelPoint, shape.spatialReference)
    if shape.type == "polyline":
        return shape.positionAlongLine(0.5, True)
    if shape.type == "multipoint":
        return arcpy.PointGeometry(shape.firstPoint, shape.spatialReference)
    return shape


# --------------------------------------------------------------------------
# Output helpers
# --------------------------------------------------------------------------
def _big_integer_supported():
    try:
        ver = arcpy.GetInstallInfo().get("Version", "0")
        major, minor = (int(x) for x in ver.split(".")[:2])
        return (major, minor) >= (3, 2)
    except Exception:
        return False


def _field_type(esri_type):
    return {
        "esriFieldTypeString": "TEXT",
        "esriFieldTypeSmallInteger": "SHORT",
        "esriFieldTypeInteger": "LONG",
        "esriFieldTypeBigInteger": "BIGINTEGER" if _big_integer_supported() else "DOUBLE",
        "esriFieldTypeSingle": "FLOAT",
        "esriFieldTypeDouble": "DOUBLE",
        "esriFieldTypeDate": "DATE",
        "esriFieldTypeDateOnly": "DATE",
        "esriFieldTypeTimestampOffset": "DATE",
        "esriFieldTypeGUID": "GUID",
        "esriFieldTypeGlobalID": "GUID",
    }.get(esri_type, "TEXT")


def _create_output(out_fc, geom_type, sr, src_fields):
    """Create the output feature class; return [(src_name, out_name, type)]."""
    out_path, out_name = os.path.split(out_fc)
    arcpy.management.CreateFeatureclass(out_path, out_name, geom_type,
                                        spatial_reference=sr)
    mapping = []
    used = {f.name.upper() for f in arcpy.ListFields(out_fc)}
    for f in src_fields:
        if f["type"] in SKIP_FIELD_TYPES:
            continue
        name = arcpy.ValidateFieldName(f["name"], out_path)
        base, n = name, 1
        while name.upper() in used:
            name = "{}_{}".format(base[:60], n)
            n += 1
        used.add(name.upper())
        ftype = _field_type(f["type"])
        length = f.get("length") if ftype == "TEXT" else None
        if length and out_fc.lower().endswith(".shp"):
            length = min(length, 254)
        arcpy.management.AddField(out_fc, name, ftype,
                                  field_length=length or (255 if ftype == "TEXT" else None),
                                  field_alias=f.get("alias") or f["name"])
        mapping.append((f["name"], name, f["type"]))
    return mapping



def _convert_value(value, esri_type):
    if value is None:
        return None
    if esri_type in ("esriFieldTypeDate", "esriFieldTypeTimestampOffset") \
            and isinstance(value, (int, float)):
        return datetime.datetime(1970, 1, 1) + datetime.timedelta(milliseconds=value)
    return value


# --------------------------------------------------------------------------
# Core download routine (usable without the tool UI)
# --------------------------------------------------------------------------
def download(service, layer_id, out_fc, states=None, counties=None, where=None,
             aoi=None, spatial_mode="HAVE_THEIR_CENTER_IN", out_sr=None,
             generalize=None, batch_size=1000):
    """Download one TIGERweb layer to `out_fc`. Returns the output path."""
    msg = arcpy.AddMessage
    url = service_url(service)
    info = layer_info(service, layer_id)
    geom_type = GEOMETRY_TYPES.get(info.get("geometryType"))
    if geom_type is None:
        raise TIGERwebError("Layer {} has no supported geometry type ({}).".format(
            layer_id, info.get("geometryType")))
    fields_upper = {f["name"].upper() for f in info.get("fields", [])}
    msg("Layer: {} ({}/{})".format(info.get("name"), url, layer_id))

    # ---- output spatial reference -------------------------------------
    if out_sr is None or not getattr(out_sr, "factoryCode", 0):
        if out_sr is not None and out_sr.name:
            arcpy.AddWarning("Output coordinate system has no WKID; using NAD83 "
                             "(4269). Project the result afterwards if needed.")
        out_sr = arcpy.SpatialReference(NAD83_WKID)
    out_wkid = out_sr.factoryCode

    # ---- attribute / geography filters --------------------------------
    clauses = []
    filter_geom = None  # arcpy geometry, NAD83
    state_codes = _codes(states)
    county_codes = _codes(counties)

    if county_codes:
        if {"STATE", "COUNTY"} <= fields_upper:
            by_state = {}
            for c in county_codes:
                by_state.setdefault(c[:2], []).append(c[2:])
            parts = ["(STATE = '{}' AND COUNTY IN ({}))".format(
                s, ",".join("'{}'".format(c) for c in cs)) for s, cs in by_state.items()]
            clauses.append("(" + " OR ".join(parts) + ")")
        else:
            msg("Layer has no STATE/COUNTY fields - filtering by county boundaries.")
            filter_geom = _fetch_boundary(service, "Counties", "GEOID IN ({})".format(
                ",".join("'{}'".format(c) for c in county_codes)), county_codes)
    elif state_codes:
        if "STATE" in fields_upper:
            clauses.append("STATE IN ({})".format(
                ",".join("'{}'".format(s) for s in state_codes)))
        else:
            msg("Layer has no STATE field - filtering by state boundaries.")
            filter_geom = _fetch_boundary(service, "States", "STATE IN ({})".format(
                ",".join("'{}'".format(s) for s in state_codes)), state_codes)

    if where and where.strip():
        clauses.append("({})".format(where.strip()))
    where_sql = " AND ".join(clauses) if clauses else "1=1"

    if aoi:
        msg("Reading area of interest...")
        aoi_geom = _aoi_geometry(aoi)
        filter_geom = aoi_geom if filter_geom is None else filter_geom.intersect(aoi_geom, 4)
        if filter_geom.area == 0:
            raise TIGERwebError("Area of interest does not overlap the chosen states/counties.")

    # ---- get matching object ids --------------------------------------
    base = {"where": where_sql}
    if filter_geom is not None:
        ext = filter_geom.extent
        base.update({
            "geometry": json.dumps(dict(xmin=ext.XMin, ymin=ext.YMin, xmax=ext.XMax, ymax=ext.YMax)),
            "geometryType": "esriGeometryEnvelope",
            "inSR": NAD83_WKID,
            "spatialRel": "esriSpatialRelIntersects",
        })
    msg("WHERE: {}".format(where_sql))
    query_url = url + "/{}/query".format(layer_id)
    ids, oid_field = _matching_ids(query_url, base, _request)
    oid_field = oid_field or info.get("objectIdField")
    if ids and not oid_field:
        raise TIGERwebError("Service did not identify the object ID field.")
    msg("{:,} candidate features.".format(len(ids)))

    # ---- create output --------------------------------------------------
    parent, name = os.path.split(out_fc)
    if not any(part.lower().endswith(".gdb") for part in os.path.normpath(parent).split(os.sep)):
        raise TIGERwebError("Choose an output in a file geodatabase.")
    replace = bool(arcpy.env.overwriteOutput)
    if arcpy.Exists(out_fc) and not replace:
        raise TIGERwebError("Output exists and overwrite is disabled.")
    stage = os.path.join(parent, "tiger_stage_" + uuid.uuid4().hex)
    try:
        written = _write_stage(stage, geom_type, out_sr, info, ids, oid_field, query_url,
                               filter_geom, out_wkid, spatial_mode, batch_size, generalize)
        with arcpy.EnvManager(extent=None):
            actual_count = int(arcpy.management.GetCount(stage)[0])
        if actual_count != written:
            raise TIGERwebError("Staging count does not match the number written.")
        _publish(stage, out_fc, replace)
    finally:
        arcpy.ResetProgressor()
        if arcpy.Exists(stage):
            arcpy.management.Delete(stage)
    msg("Wrote {:,} features to {}".format(written, out_fc))
    return out_fc


def _publish(stage, destination, replace):
    backup = os.path.join(os.path.dirname(destination), "tiger_backup_" + uuid.uuid4().hex)
    with arcpy.EnvManager(overwriteOutput=False):
        had_original = arcpy.Exists(destination)
        if had_original:
            if not replace:
                raise TIGERwebError("Destination already exists.")
            arcpy.management.Rename(destination, backup)
        try:
            arcpy.management.Rename(stage, destination)
        except BaseException:
            if had_original:
                try:
                    arcpy.management.Rename(backup, destination)
                except Exception as exc:
                    raise TIGERwebError("Original output preserved at " + backup) from exc
            raise
        if had_original:
            try:
                arcpy.management.Delete(backup)
            except Exception:
                arcpy.AddWarning("Previous output retained at " + backup)


def _write_stage(stage, geom_type, out_sr, info, ids, oid_field, query_url,
                 filter_geom, out_wkid, spatial_mode, batch_size, generalize):
    msg = arcpy.AddMessage
    mapping = _create_output(stage, geom_type, out_sr, info.get("fields", []))
    if not ids:
        arcpy.AddWarning("No features matched; created an empty feature class.")
        return 0

    local_filter = None
    if filter_geom is not None:
        local_filter = filter_geom.projectAs(out_sr) if out_wkid != NAD83_WKID else filter_geom
    center_mode = (spatial_mode or SPATIAL_MODES[0]).upper().startswith("HAVE")

    max_rec = int(info.get("maxRecordCount") or 1000)
    batch = max(1, min(int(batch_size or 1000), max_rec))
    out_cols = ["SHAPE@"] + [m[1] for m in mapping]
    query_params = {
        "outFields": ",".join([oid_field] + [m[0] for m in mapping]),
        "returnGeometry": "true",
        "outSR": out_wkid,
    }

    arcpy.SetProgressor("step", "Downloading features...", 0, len(ids), 1)
    written = skipped = 0
    i = 0
    with arcpy.da.InsertCursor(stage, out_cols) as cur:
        while i < len(ids):
            chunk = ids[i:i + batch]
            for feat in _verified_features(query_url, chunk, oid_field, query_params, _request):
                g = feat.get("geometry")
                shape = None
                if g:
                    g["spatialReference"] = {"wkid": out_wkid}
                    shape = arcpy.AsShape(g, True)
                if local_filter is not None:
                    if shape is None:
                        skipped += 1
                        continue
                    keep = (_rep_point(shape).within(local_filter) if center_mode
                            else not shape.disjoint(local_filter))
                    if not keep:
                        skipped += 1
                        continue
                if generalize and shape is not None and geom_type in ("POLYGON", "POLYLINE"):
                    shape = shape.generalize(generalize)
                attrs = feat.get("attributes", {})
                cur.insertRow([shape] + [_convert_value(attrs.get(src), t)
                                         for src, _, t in mapping])
                written += 1
            i += len(chunk)
            arcpy.SetProgressorPosition(min(i, len(ids)))
            arcpy.SetProgressorLabel("Downloaded {:,} of {:,}...".format(min(i, len(ids)), len(ids)))
    if written + skipped != len(ids):
        raise TIGERwebError("Feature count reconciliation failed.")

    if skipped:
        msg("{:,} features outside the area filter were dropped.".format(skipped))
    return written


# --------------------------------------------------------------------------
# Toolbox
# --------------------------------------------------------------------------
class Toolbox(object):
    def __init__(self):
        self.label = "TIGERweb"
        self.alias = "tigerweb"
        self.tools = [DownloadTIGERweb, AddTIGERwebService]


class DownloadTIGERweb(object):
    def __init__(self):
        self.label = "Download TIGERweb Data"
        self.description = ("Downloads Census TIGER/Line geography from the TIGERweb "
                            "REST services into a feature class.")
        self.canRunInBackground = True

    def getParameterInfo(self):
        p_service = arcpy.Parameter(
            displayName="TIGERweb Service (vintage)", name="service",
            datatype="GPString", parameterType="Required", direction="Input")
        p_service.filter.type = "ValueList"
        p_service.filter.list = list_services()
        p_service.value = DEFAULT_SERVICE

        p_layer = arcpy.Parameter(
            displayName="Layer", name="layer",
            datatype="GPString", parameterType="Required", direction="Input")
        p_layer.filter.type = "ValueList"
        try:
            p_layer.filter.list = layer_choices(DEFAULT_SERVICE)
        except Exception:
            p_layer.filter.list = []

        p_states = arcpy.Parameter(
            displayName="States", name="states",
            datatype="GPString", parameterType="Optional", direction="Input",
            multiValue=True, category="Filters")
        p_states.filter.type = "ValueList"
        try:
            p_states.filter.list = list_states(DEFAULT_SERVICE)
        except Exception as exc:
            p_states.filter.list = []
            self.state_error = str(exc)

        p_counties = arcpy.Parameter(
            displayName="Counties (choose states first)", name="counties",
            datatype="GPString", parameterType="Optional", direction="Input",
            multiValue=True, category="Filters")
        p_counties.filter.type = "ValueList"
        p_counties.filter.list = []

        p_aoi = arcpy.Parameter(
            displayName="Area of Interest (features or selection)", name="aoi",
            datatype="GPFeatureLayer", parameterType="Optional", direction="Input",
            category="Filters")

        p_mode = arcpy.Parameter(
            displayName="Area Filter Mode", name="spatial_mode",
            datatype="GPString", parameterType="Optional", direction="Input",
            category="Filters")
        p_mode.filter.type = "ValueList"
        p_mode.filter.list = SPATIAL_MODES
        p_mode.value = SPATIAL_MODES[0]

        p_where = arcpy.Parameter(
            displayName="Additional SQL Where Clause (TIGERweb field names)",
            name="where", datatype="GPString", parameterType="Optional",
            direction="Input", category="Filters")

        p_out = arcpy.Parameter(
            displayName="Output Feature Class", name="out_fc",
            datatype="DEFeatureClass", parameterType="Required", direction="Output")

        p_sr = arcpy.Parameter(
            displayName="Output Coordinate System", name="out_sr",
            datatype="GPSpatialReference", parameterType="Optional",
            direction="Input", category="Options")
        p_sr.value = arcpy.SpatialReference(NAD83_WKID).exportToString()

        p_gen = arcpy.Parameter(
            displayName="Generalize Tolerance (output units, blank = full detail)",
            name="generalize", datatype="GPDouble", parameterType="Optional",
            direction="Input", category="Options")

        p_batch = arcpy.Parameter(
            displayName="Features per Request", name="batch_size",
            datatype="GPLong", parameterType="Optional", direction="Input",
            category="Options")
        p_batch.value = 1000

        return [p_service, p_layer, p_states, p_counties, p_aoi, p_mode,
                p_where, p_out, p_sr, p_gen, p_batch]

    def isLicensed(self):
        return True

    def updateParameters(self, parameters):
        (p_service, p_layer, p_states, p_counties, *_rest) = parameters
        service = p_service.valueAsText

        if service and p_service.altered and not p_service.hasBeenValidated:
            try:
                choices = layer_choices(service)
                p_layer.filter.list = choices
                if p_layer.valueAsText not in choices:
                    # keep the same geography when switching vintages
                    cur = (p_layer.valueAsText or "").split(" [")[0]
                    match = [c for c in choices if c.split(" [")[0] == cur]
                    p_layer.value = match[0] if match else None
            except Exception:
                p_layer.filter.list = []
            try:
                p_states.filter.list = list_states(service)
                self.state_error = None
            except Exception as exc:
                self.state_error = str(exc)
                p_states.filter.list = []

        if service and (not p_states.hasBeenValidated or (p_service.altered and not p_service.hasBeenValidated)):
            self.county_error = None
            codes = _codes(_as_list(p_states.values))
            if codes:
                try:
                    p_counties.filter.list = list_counties(service, codes)
                except Exception as exc:
                    self.county_error = str(exc)
                    p_counties.filter.list = []
                    return
                # drop counties that no longer belong to a chosen state
                keep = [c for c in _as_list(p_counties.values)
                        if c in p_counties.filter.list]
                p_counties.values = keep or None
            else:
                p_counties.filter.list = []
                p_counties.value = None
        return

    def updateMessages(self, parameters):
        p_service, p_layer = parameters[0], parameters[1]
        if p_service.valueAsText and not p_layer.filter.list:
            p_service.setWarningMessage(
                "Could not load layers from TIGERweb. Check your internet "
                "connection or proxy settings.")
        for index, attr in ((2, "state_error"), (3, "county_error")):
            if getattr(self, attr, None):
                parameters[index].setWarningMessage(getattr(self, attr))
        if parameters[9].value is not None and parameters[9].value < 0:
            parameters[9].setErrorMessage("Tolerance must be zero or greater.")
        if parameters[10].value is not None and parameters[10].value < 1:
            parameters[10].setErrorMessage("Must be at least 1.")
        return

    def execute(self, parameters, messages):
        service = parameters[0].valueAsText
        layer_id = parse_layer_id(parameters[1].valueAsText)
        states = _as_list(parameters[2].values)
        counties = _as_list(parameters[3].values)
        aoi = parameters[4].valueAsText
        mode = parameters[5].valueAsText or SPATIAL_MODES[0]
        where = parameters[6].valueAsText
        out_fc = parameters[7].valueAsText
        out_sr = parameters[8].value
        if isinstance(out_sr, str):
            sr = arcpy.SpatialReference()
            sr.loadFromString(out_sr)
            out_sr = sr
        generalize = parameters[9].value
        batch = parameters[10].value or 1000

        try:
            download(service, layer_id, out_fc, states=states, counties=counties,
                     where=where, aoi=aoi, spatial_mode=mode, out_sr=out_sr,
                     generalize=generalize, batch_size=batch)
        except TIGERwebError as exc:
            arcpy.AddError(str(exc))
            raise arcpy.ExecuteError(str(exc))
        return

    def postExecute(self, parameters):
        return


class AddTIGERwebService(object):
    def __init__(self):
        self.label = "Add TIGERweb Map Service"
        self.description = ("Adds a live TIGERweb map service to the active map "
                            "(for display/reference; use Download TIGERweb Data to "
                            "get editable features).")
        self.canRunInBackground = False

    def getParameterInfo(self):
        p_service = arcpy.Parameter(
            displayName="TIGERweb Service", name="service",
            datatype="GPString", parameterType="Required", direction="Input")
        p_service.filter.type = "ValueList"
        p_service.filter.list = list_services()
        p_service.value = DEFAULT_SERVICE
        return [p_service]

    def execute(self, parameters, messages):
        url = service_url(parameters[0].valueAsText)
        aprx = arcpy.mp.ArcGISProject("CURRENT")
        m = aprx.activeMap
        if m is None:
            raise arcpy.ExecuteError("Open a map view first.")
        m.addDataFromPath(url)
        arcpy.AddMessage("Added {}".format(url))
        return
