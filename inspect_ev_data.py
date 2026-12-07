import gzip, json, zipfile
from pathlib import PurePosixPath

ARCHIVE = "evtradelabs-data-2026-12-07.zip"

with zipfile.ZipFile(ARCHIVE) as z:
    files = [n for n in z.namelist() if not n.endswith("/")]
    print("ARCHIVE_ENTRIES", len(files))
    for n in files[:30]:
        info = z.getinfo(n)
        print("ENTRY", n, "BYTES", info.file_size)
    candidates = [n for n in files if n.lower().endswith((".json.gz", ".json", ".csv.gz", ".csv"))]
    print("DATA_FILES", len(candidates))
    years = sorted({PurePosixPath(n).stem.split(".")[0] for n in candidates})
    print("YEAR_OR_FILE_STEMS", years[:80])
    for n in candidates[:3]:
        raw = z.read(n)
        if n.lower().endswith(".gz"):
            raw = gzip.decompress(raw)
        print("SAMPLE_FILE", n, "DECOMPRESSED_BYTES", len(raw))
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                print("JSON_TOP_KEYS", list(obj.keys())[:30])
                for k, v in obj.items():
                    if isinstance(v, list):
                        print("LIST_FIELD", k, "COUNT", len(v), "FIRST", repr(v[:1])[:1500])
            elif isinstance(obj, list):
                print("JSON_LIST_COUNT", len(obj), "FIRST", repr(obj[:2])[:2500])
            else:
                print("JSON_TYPE", type(obj).__name__, repr(obj)[:1000])
        except Exception:
            print("TEXT_SAMPLE", raw[:1000].decode("utf-8", "replace"))
