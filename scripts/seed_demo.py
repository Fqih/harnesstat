"""Fill a throwaway database with synthetic usage, for screenshots and demos.

    HARNESSTAT_DB=/tmp/demo.db python scripts/seed_demo.py && HARNESSTAT_DB=/tmp/demo.db harnesstat serve --no-ingest
"""
import random
from datetime import datetime, timedelta, timezone

from harnesstat import db

TOOLS = {  # tool -> (share of days, requests per active day, models)
    "claude": (0.8, 60, ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"]),
    "codex": (0.4, 35, ["gpt-6.2-sol", "gpt-6-luna"]),
    "opencode": (0.25, 20, ["deepseek-v4-flash", "qwen3.8-max", "glm-5.2"]),
    "agy": (0.1, 12, ["agy"]),
}
PROJECTS = ["~/work/api", "~/work/web", "~/lab/notes", "~/oss/cli"]


def main(days=140):
    rng = random.Random(7)
    conn = db.connect()
    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    rows = []
    for d in range(days):
        day = today - timedelta(days=d)
        weekend = day.weekday() >= 5
        for tool, (p, per_day, models) in TOOLS.items():
            if rng.random() > p * (0.55 if weekend else 1) or (tool == "agy" and d > 60):
                continue
            sid = f"{tool}-{d}-{rng.randrange(3)}"
            for i in range(max(3, int(rng.gauss(per_day, per_day / 3)))):
                hour = min(23, max(0, int(rng.gauss(7 if rng.random() < .75 else 15, 3))))
                ts = (day + timedelta(hours=hour, minutes=rng.randrange(60))).strftime("%Y-%m-%d %H:%M:%S")
                big = rng.random() < 0.1
                rows.append(dict(tool=tool, session_id=sid, msg_id=f"{d}-{i}", ts=ts, project=rng.choice(PROJECTS),
                                 model=rng.choice(models), in_tok=rng.randrange(100, 1500) if tool != "agy" else 0,
                                 out_tok=rng.randrange(200, 4000 if big else 900) if tool != "agy" else 0,
                                 cache_read=rng.randrange(10_000, 90_000) if tool != "agy" else 0,
                                 cache_write=rng.randrange(0, 8_000) if tool != "agy" else 0))
    db.upsert(conn, rows)
    conn.commit()
    print(f"seeded {len(rows)} events into {db.db_path()}")


if __name__ == "__main__":
    main()
