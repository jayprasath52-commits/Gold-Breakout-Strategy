import gzip, json, zipfile
from datetime import datetime, timezone
from pathlib import PurePosixPath

ARCHIVE = "evtradelabs-data-2026-12-07.zip"

with zipfile.ZipFile(ARCHIVE) as z:
    names = [n for n in z.namelist() if not n.endswith("/")]
    print("ARCHIVE_ENTRIES", len(names))
    manifest = json.loads(z.read("manifest.json"))
    print("MANIFEST", json.dumps(manifest, indent=2)[:12000])

    files = sorted(n for n in names if n.startswith("XAUUSD/M15/") and n.endswith(".json.gz"))
    total = 0
    for name in files:
        rows = json.loads(gzip.decompress(z.read(name)))
        if not rows:
            print("EMPTY", name)
            continue
        total += len(rows)
        first, last = rows[0], rows[-1]
        first_dt = datetime.fromtimestamp(first["ts"], timezone.utc).isoformat()
        last_dt = datetime.fromtimestamp(last["ts"], timezone.utc).isoformat()
        print("YEAR", PurePosixPath(name).stem, "ROWS", len(rows),
              "FIRST_UTC", first_dt, "LAST_UTC", last_dt,
              "FIELDS", sorted(rows[0].keys()),
              "FIRST_ROW", rows[0])
    print("TOTAL_M15_ROWS", total)
