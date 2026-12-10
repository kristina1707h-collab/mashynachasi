"""Восстановление из резервной копии: python scripts/restore_backup.py backup.json.gz
Существующие строки не перезаписываются (ON CONFLICT DO NOTHING)."""
import asyncio
import gzip
import json
import sys

sys.path.insert(0, ".")
from bot import db  # noqa: E402


async def main(path):
    await db.init()
    data = json.loads(gzip.decompress(open(path, "rb").read()))
    for t in db.TABLES:
        rows = data.get(t) or []
        if rows:
            await db.x(f"INSERT INTO {t} SELECT * FROM json_populate_recordset(null::{t}, $1::json) ON CONFLICT DO NOTHING",
                       json.dumps(rows))
        print(t, len(rows))
    for t in db.SERIAL_TABLES:
        await db.x(f"SELECT setval(pg_get_serial_sequence('{t}','id'), (SELECT coalesce(max(id),0)+1 FROM {t}), false)")
    print("Готово")


asyncio.run(main(sys.argv[1]))
