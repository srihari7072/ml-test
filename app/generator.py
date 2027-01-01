"""Creates dummy data automatically, with problems planted on purpose.

First run: 90 days of history. After that: new rows every minute. If the machine was
switched off, the missing time is filled when it starts again, so gaps are not false drops.
"""
import time
from datetime import datetime, timedelta, timezone
import numpy as np
import pandas as pd

PLATFORMS = {"android": 3000, "ios": 2000, "web": 1000}  # app actions per day
COUNTRIES = ["US", "IN", "GB", "DE", "TR", "BR", "AU", "JP", "FR", "CA", "MX", "LA"]
WEIGHTS = np.array([20, 14, 10, 9, 8, 8, 6, 6, 6, 5, 4, 4]) / 100
ROTATION = ["normal", "empty_user", "spike", "new_event", "drop"]  # one per day after day 1
HISTORY_DAYS, LEVEL_SHIFT, SPIKE, RELEASE = 90, -45, -20, -10      # days from the first run

TABLES = [
    "CREATE DATABASE IF NOT EXISTS test",
    """CREATE TABLE IF NOT EXISTS test.app_events (event_time DateTime('UTC'), event_type LowCardinality(String),
       platform LowCardinality(String), country LowCardinality(String), app_version LowCardinality(String),
       user_id String) ENGINE = MergeTree ORDER BY (event_type, event_time)""",
    """CREATE TABLE IF NOT EXISTS test.subscriptions (txn String, status String, plan_months UInt8,
       past_renewals UInt8, payment_failed UInt8, end_month UInt8, renewed UInt8) ENGINE = MergeTree ORDER BY txn""",
    "CREATE TABLE IF NOT EXISTS test.account_devices (account_id String, device_id String) ENGINE = MergeTree ORDER BY account_id",
    """CREATE TABLE IF NOT EXISTS test.daily_business (day Date, purchases Float64, is_release UInt8, is_holiday UInt8)
       ENGINE = MergeTree ORDER BY day""",
    """CREATE TABLE IF NOT EXISTS test.planted_problems (tool String, item String, day Date, description String)
       ENGINE = MergeTree ORDER BY (tool, item)""",
    """CREATE TABLE IF NOT EXISTS test.check_results (run_time DateTime('UTC'), tool String, item String, actual String,
       expected String, status String, note String) ENGINE = MergeTree ORDER BY (run_time, tool)""",
    "CREATE TABLE IF NOT EXISTS test.setup_done (first_day Date) ENGINE = MergeTree ORDER BY first_day",
]


def problem_for(day, first_day):
    offset = (day - first_day).days
    if offset == -1:
        return "drop"
    if offset == SPIKE:
        return "spike"
    return ROTATION[offset % len(ROTATION)] if offset >= 0 else "normal"


def make_events(start, end, first_day, rng):
    """Rows for one period inside a single UTC day."""
    day, offset = start.date(), (start.date() - first_day).days
    problem = problem_for(day, first_day)
    part = (end - start).total_seconds() / 86400
    level = (1.25 if offset >= LEVEL_SHIFT else 1.0) * (1.06 if day.weekday() >= 5 else 1.0)
    # The same day always gets the same small random change, however often rows are added.
    level *= 1 + np.random.default_rng(day.toordinal()).normal(0, 0.015)
    frames = []
    for platform, per_day in PLATFORMS.items():
        size = per_day * level * part
        if problem == "drop" and platform == "android":
            size *= 0.6
        if problem == "spike" and platform == "ios":
            size *= 1.6
        n = rng.poisson(size)
        new = platform != "web" and offset >= RELEASE
        country = rng.choice(COUNTRIES, n, p=WEIGHTS)
        event = rng.choice(["app_open", "connect", "screen_view", "checkout_started", "help"], n,
                           p=[.40, .35, .12, .08, .05]).astype(object)
        fail = np.where(country == "BR", 0.30, 0.05) + (0.05 if new else 0)
        connect = event == "connect"
        event[connect] = np.where(rng.random(n) < fail, "connect_failed", "connect_ok")[connect]
        event[event == "help"] = "help_center_shown" if new else "help_shown"
        user = np.array([f"user_{i}" for i in rng.integers(1, 20000, n)], dtype=object)
        empty = 0.20 if new and platform == "android" else 0.30 if problem == "empty_user" and platform == "web" else 0
        user[rng.random(n) < empty] = ""
        frames.append(pd.DataFrame({
            "event_time": [start + timedelta(seconds=int(s)) for s in rng.random(n) * (end - start).total_seconds()],
            "event_type": event, "platform": platform, "country": country,
            "app_version": "2.0.0" if new else "1.9.0", "user_id": user}))
    df = pd.concat(frames, ignore_index=True)
    done = df[(df.event_type == "checkout_started") & (df.country != "LA") & (rng.random(len(df)) < 0.10)]
    extra = [df, done.assign(event_type="checkout_completed")]
    if problem == "new_event" or offset == -1:
        extra.append(df.sample(frac=0.03, random_state=1).assign(event_type=new_event_name(day)))
    df = pd.concat(extra, ignore_index=True).astype({c: str for c in
         ["event_type", "platform", "country", "app_version", "user_id"]})
    df["event_time"] = pd.to_datetime(df.event_time).dt.tz_localize(None).astype("datetime64[s]")
    return df


def new_event_name(day):
    return f"unknown_event_{day:%m%d}"


def plant(ch, rows):
    ch.insert("test.planted_problems", pd.DataFrame(rows, columns=["tool", "item", "day", "description"]))


def planted_on(day, first_day):
    problem = problem_for(day, first_day)
    rows = {
        "drop": [("statsforecast", f"android {day}", day, "40% of Android rows are missing")],
        "spike": [("statsforecast", f"ios {day}", day, "iOS rows are 60% too high")],
        "empty_user": [("rule: empty field", "web", day, "30% of web rows have no user_id")],
        "new_event": [("rule: new event", new_event_name(day), day, "An event name nobody announced")],
    }.get(problem, [])
    if (day - first_day).days == -1:
        rows += [("rule: new event", new_event_name(day), day, "An event name nobody announced")]
    return rows


def add_events(ch, start, end, first_day, rng):
    """Insert rows from start to end, one UTC day at a time."""
    batch = []
    while start < end:
        stop = min(end, datetime(start.year, start.month, start.day, tzinfo=timezone.utc) + timedelta(days=1))
        batch.append(make_events(start, stop, first_day, rng))
        if stop.date() > start.date() and start.date() >= first_day:  # a live day has just finished
            planted = planted_on(start.date(), first_day)
            if planted:
                plant(ch, planted)
            ch.command(f"ALTER TABLE test.ddl_demo ADD COLUMN IF NOT EXISTS extra_{start:%m%d} String")
        start = stop
    df = pd.concat(batch, ignore_index=True)
    if len(df):
        ch.insert("test.app_events", df)
    return len(df)


def other_data(rng):
    """Subscriptions, devices and daily business numbers."""
    n = 6000
    subs = pd.DataFrame({"txn": [f"txn_{i:05d}" for i in range(n)], "status": rng.choice(["active", "expired"], n, p=[.7, .3]),
                         "plan_months": rng.choice([1, 6, 12], n), "past_renewals": np.minimum(rng.poisson(2, n), 20),
                         "payment_failed": rng.binomial(1, .15, n), "end_month": rng.integers(1, 7, n)})
    p = 1 / (1 + np.exp(-(0.3 + 0.4 * subs.past_renewals - 2.5 * subs.payment_failed)))
    subs["renewed"] = rng.binomial(1, p)
    pg = subs[["txn", "status"]].copy()
    pg.loc[100:107, "status"] = "cancelled"              # 8 different
    pg = pg.drop(index=range(200, 212))                  # 12 missing in Postgres
    subs_ch = subs.drop(index=range(300, 330))           # 30 missing in ClickHouse
    pairs = [(f"acc_{a}", f"dev_{a}_{d}") for a in range(1, 1500) for d in range(rng.integers(1, 5))]
    pairs += [("acc_9001", f"dev_x_{d}") for d in range(40)] + [(f"acc_{a}", "dev_shared") for a in range(9101, 9109)]
    days = 360
    holiday = rng.binomial(1, .2, days)
    release = rng.binomial(1, .1 + .5 * holiday)
    business = pd.DataFrame({"day": [datetime.now(timezone.utc).date() - timedelta(days=days - i) for i in range(days)],
                             "purchases": 100 - 15 * holiday - 2 * release + rng.normal(0, 2, days),
                             "is_release": release, "is_holiday": holiday})
    return subs_ch, pg, pd.DataFrame(pairs, columns=["account_id", "device_id"]), business


def first_setup(ch, save_postgres, now, rng):
    first_day = now.date()
    start = datetime(now.year, now.month, now.day, tzinfo=timezone.utc) - timedelta(days=HISTORY_DAYS)
    for t in ["app_events", "subscriptions", "account_devices", "daily_business", "planted_problems"]:
        ch.command(f"TRUNCATE TABLE test.{t}")           # clean restart if an earlier setup was interrupted
    rows = add_events(ch, start, now, first_day, rng)
    subs, pg, devices, business = other_data(rng)
    ch.insert("test.subscriptions", subs)
    ch.insert("test.account_devices", devices)
    ch.insert("test.daily_business", business)
    save_postgres(pg)
    ch.command("DROP TABLE IF EXISTS test.ddl_demo")
    ch.command("CREATE TABLE test.ddl_demo (id UInt32, country String) ENGINE = MergeTree ORDER BY id")
    ch.command("ALTER TABLE test.ddl_demo DROP COLUMN country")
    day = lambda d: first_day + timedelta(days=d)
    plant(ch, planted_on(day(SPIKE), first_day) + planted_on(day(-1), first_day) + [
        ("ruptures", "total rows", day(LEVEL_SHIFT), "Rows go up 25% and stay there"),
        ("PyOD", "BR", day(-90), "30% of connections fail in BR; about 5-10% elsewhere"),
        ("rule: zero value", "LA", day(-90), "Checkouts start in LA but never complete"),
        ("Evidently", "failure_rate", day(RELEASE), "More failed connections in version 2.0.0"),
        ("rule: empty field", "android", day(RELEASE), "20% of Android 2.0.0 rows have no user_id"),
        ("rule: removed event", "help_shown", day(RELEASE), "Event stopped in version 2.0.0"),
        ("rule: new event", "help_center_shown", day(RELEASE), "Event started in version 2.0.0"),
        ("DataComPy", "missing in Postgres", first_day, "12 subscriptions"),
        ("DataComPy", "missing in ClickHouse", first_day, "30 subscriptions"),
        ("DataComPy", "different status", first_day, "8 subscriptions"),
        ("NetworkX", "acc_9001", first_day, "One account on 40 devices"),
        ("NetworkX", "dev_shared", first_day, "One device used by 8 accounts"),
        ("rule: table change", "test.ddl_demo", first_day, "A column was removed")])
    ch.insert("test.setup_done", pd.DataFrame({"first_day": [first_day]}))
    print(f"First setup done: {rows:,} event rows")


def main():
    from db import ClickHouse, postgres
    ch, rng = ClickHouse(), np.random.default_rng()
    for sql in TABLES:
        ch.command(sql)
    if ch.query("SELECT count() AS n FROM test.setup_done").n[0] == 0:
        first_setup(ch, lambda df: df.to_sql("subscriptions", postgres(), if_exists="replace", index=False),
                    datetime.now(timezone.utc).replace(microsecond=0), rng)
    first_day = pd.Timestamp(ch.query("SELECT first_day FROM test.setup_done LIMIT 1").first_day[0]).date()
    last = pd.Timestamp(ch.query("SELECT toUnixTimestamp(max(event_time)) AS t FROM test.app_events").t[0], unit="s", tz="UTC").to_pydatetime()
    while True:
        now = datetime.now(timezone.utc).replace(microsecond=0)
        print(f"{now:%Y-%m-%d %H:%M} added {add_events(ch, last, now, first_day, rng)} rows")
        last = now
        time.sleep(60)


if __name__ == "__main__":
    main()
