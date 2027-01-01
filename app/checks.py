"""Runs every ML tool on the dummy data, saves the results and compares them with the planted problems."""
import os
import time
import traceback
import warnings
from datetime import datetime, timezone
import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")
REPORTS = os.environ.get("REPORTS", "/reports")
TODAY = "toDate(now('UTC'))"
ROW = ["tool", "item", "actual", "expected", "status", "note"]


def result(tool, item, actual, expected, alert, note=""):
    return dict(zip(ROW, [tool, str(item), str(actual), str(expected), "ALERT" if alert else "OK", note]))


def daily_rows(ch):
    df = ch.query(f"""SELECT platform, toString(toDate(event_time)) AS day, toFloat64(count()) AS y FROM test.app_events
                      WHERE event_time < toDateTime({TODAY}, 'UTC') GROUP BY platform, day ORDER BY platform, day""")
    return df.assign(platform=df.platform.astype(str), ds=pd.to_datetime(df.day))


def check_drops(ch, pg):
    """statsforecast: is each of the last 30 days inside its normal range? Each day uses only earlier days."""
    from statsforecast import StatsForecast
    from statsforecast.models import AutoETS
    parts, actual = [], {}
    for platform, g in daily_rows(ch).groupby("platform"):
        g = g.reset_index(drop=True)
        for i in range(len(g) - 30, len(g)):
            h = g.iloc[max(0, i - 56):i]
            middle = h.y.rolling(15, center=True, min_periods=5).median()
            clean = h.y.where((h.y / middle - 1).abs() < 0.3, middle)   # replace one-day spikes and drops
            key = f"{platform} {g.day[i]}"
            parts.append(pd.DataFrame({"unique_id": key, "ds": h.ds, "y": clean}))
            actual[key] = g.y[i]
    f = StatsForecast(models=[AutoETS(season_length=7)], freq="D").forecast(df=pd.concat(parts), h=1, level=[99])
    out = []
    for r in f.to_dict("records"):
        low, high, a = r["AutoETS-lo-99"], r["AutoETS-hi-99"], actual[r["unique_id"]]
        out.append(result("statsforecast", r["unique_id"], f"{a:.0f} rows", f"{low:.0f} to {high:.0f}", not low <= a <= high,
                          "too low" if a < low else "too high" if a > high else ""))
    return out


def check_countries(ch, pg):
    """PyOD finds unusual countries; a simple rule finds zero values."""
    from pyod.models.mad import MAD
    df = ch.query(f"""SELECT country, countIf(event_type = 'connect_failed') * 100 / countIf(event_type IN ('connect_ok','connect_failed')) AS failed,
                      countIf(event_type = 'checkout_started') AS started, countIf(event_type = 'checkout_completed') AS completed
                      FROM test.app_events WHERE event_time >= toDateTime({TODAY} - 30, 'UTC') GROUP BY country HAVING started >= 200 ORDER BY country""")
    odd = MAD(threshold=3.5).fit(df[["failed"]].to_numpy(float)).labels_
    out = [result("PyOD", r.country, f"{r.failed:.1f}% failed", f"about {df.failed.median():.1f}%", o == 1) for r, o in zip(df.itertuples(), odd)]
    return out + [result("rule: zero value", r.country, f"{r.completed} of {r.started} completed", "more than 0", r.completed == 0) for r in df.itertuples()]


def check_change_date(ch, pg):
    """ruptures: on which day did the level change?"""
    import ruptures as rpt
    d = daily_rows(ch).groupby("day", as_index=False).y.sum()
    y = np.log(d.y.to_numpy())
    points = rpt.Pelt(model="l2", min_size=7).fit(y).predict(pen=0.1)[:-1]
    if not points:
        return [result("ruptures", "total rows", "no change", "no change", False)]
    return [result("ruptures", "total rows", f"changed on {d.day[i]}", "no change", True,
                   f"{d.y[max(0, i - 7):i].mean():.0f} to {d.y[i:i + 7].mean():.0f} rows a day") for i in points]


def check_release(ch, pg):
    """Evidently compares the last two app versions; rules find added and removed events."""
    from evidently import Report
    from evidently.presets import DataDriftPreset
    versions = ch.query("""SELECT app_version FROM test.app_events WHERE platform != 'web' GROUP BY app_version
                           ORDER BY min(event_time) DESC LIMIT 2""").app_version.astype(str).tolist()
    new, old = versions
    sql = """SELECT toFloat64(countIf(event_type = 'connect_failed') * 100 / countIf(event_type IN ('connect_ok','connect_failed'))) AS failure_rate,
             toFloat64(countIf(event_type = 'checkout_started') * 100 / count()) AS checkout_rate
             FROM test.app_events WHERE platform != 'web' AND app_version = '{v}'
             GROUP BY toDate(event_time) AS d, country HAVING countIf(event_type IN ('connect_ok','connect_failed')) >= 20
             ORDER BY d DESC, country LIMIT 120"""
    a, b = ch.query(sql.format(v=old)), ch.query(sql.format(v=new))
    report = Report([DataDriftPreset(num_method="ks", num_threshold=0.001)]).run(current_data=b, reference_data=a)
    report.save_html(os.path.join(REPORTS, "release_report.html"))
    out = []
    for m in report.dict()["metrics"]:
        name = m.get("metric_name", "")
        if name.startswith("ValueDrift"):
            col = name.split("column=")[1].split(",")[0]
            out.append(result("Evidently", col, f"{b[col].mean():.1f}% in {new}", f"{a[col].mean():.1f}% in {old}", m["value"] < 0.001,
                              "Full report: reports/release_report.html"))
    ev = ch.query(f"""SELECT event_type, countIf(app_version = '{old}') AS o, countIf(app_version = '{new}') AS n
                      FROM test.app_events WHERE platform != 'web' GROUP BY event_type""")
    out += [result("rule: removed event", r.event_type, f"0 in {new}", f"{r.o} in {old}", True) for r in ev.itertuples() if r.o >= 100 and r.n == 0]
    return out


def check_events_and_fields(ch, pg):
    """Simple rules: new event names and empty mandatory fields."""
    new = ch.query(f"""SELECT event_type, toString(toDate(min(event_time))) AS first_day, count() AS n FROM test.app_events
                       GROUP BY event_type HAVING min(event_time) >= toDateTime({TODAY} - 30, 'UTC') AND n >= 20""")
    out = [result("rule: new event", r.event_type, f"first seen {r.first_day}", "known event", True, f"{r.n} rows") for r in new.itertuples()]
    empty = ch.query(f"""SELECT platform, max(pct) AS worst, argMax(d, pct) AS day FROM (SELECT platform, toString(toDate(event_time)) AS d,
                         countIf(user_id = '') * 100 / count() AS pct FROM test.app_events
                         WHERE event_time >= toDateTime({TODAY} - 30, 'UTC') AND event_time < toDateTime({TODAY}, 'UTC')
                         GROUP BY platform, d) GROUP BY platform""")
    return out + [result("rule: empty field", r.platform, f"{r.worst:.1f}% empty user_id", "below 5%", r.worst > 5, f"worst day {r.day}") for r in empty.itertuples()]


def check_table_changes(ch, pg):
    """Rule: who changed a table in the last 24 hours? Reads the ClickHouse query log."""
    ch.command("SYSTEM FLUSH LOGS")
    df = ch.query("""SELECT toString(event_time) AS t, user, query_kind, arrayStringConcat(tables, ', ') AS tables, substring(query, 1, 120) AS q
                     FROM system.query_log WHERE type = 'QueryFinish' AND query_kind IN ('Alter','Drop','Rename') AND query NOT ILIKE 'TRUNCATE%'
                     AND event_time >= now() - INTERVAL 1 DAY ORDER BY event_time DESC LIMIT 20""")
    return [result("rule: table change", r.tables or "unknown", f"{r.query_kind} by {r.user}", "no change", True, f"{r.t}: {r.q}") for r in df.itertuples()]


def check_two_databases(ch, pg):
    """DataComPy: compare subscriptions in ClickHouse and Postgres."""
    import datacompy
    a = ch.query("SELECT txn, status FROM test.subscriptions ORDER BY txn").astype(str)
    b = pg("SELECT txn, status FROM subscriptions").astype(str)
    c = datacompy.PandasCompare(a, b, join_columns="txn", df1_name="clickhouse", df2_name="postgres")
    found = {"missing in Postgres": c.df1_unq_rows, "missing in ClickHouse": c.df2_unq_rows, "different status": c.all_mismatch()}
    return [result("DataComPy", k, f"{len(v)} subscriptions", "0", len(v) > 0, "Example: " + ", ".join(v.txn.head(3)) if len(v) else "") for k, v in found.items()]


def check_cause(ch, pg):
    """DoWhy: how much did a release change purchases, after allowing for holidays?"""
    from dowhy import CausalModel
    d = ch.query("SELECT purchases, is_release, is_holiday FROM test.daily_business").astype(float)
    simple = d[d.is_release == 1].purchases.mean() - d[d.is_release == 0].purchases.mean()
    m = CausalModel(d, treatment="is_release", outcome="purchases", common_causes=["is_holiday"])
    e = m.estimate_effect(m.identify_effect(proceed_when_unidentifiable=True), method_name="backdoor.linear_regression")
    return [result("DoWhy", "release effect", f"{float(e.value):.1f} purchases a day", "true answer is -2", False, f"A simple comparison says {simple:.1f}")]


def check_churn(ch, pg):
    """LightGBM: train on months 1-5, test on month 6."""
    import lightgbm as lgb
    from sklearn.metrics import roc_auc_score
    d = ch.query("SELECT * FROM test.subscriptions")
    x = ["plan_months", "past_renewals", "payment_failed"]
    train, test = d[d.end_month < 6], d[d.end_month == 6]
    m = lgb.LGBMClassifier(n_estimators=60, num_leaves=7, verbose=-1).fit(train[x], 1 - train.renewed.astype(int))
    risk = m.predict_proba(test[x])[:, 1]
    top = (1 - test.renewed.astype(int)).to_numpy()[np.argsort(-risk)[:100]].mean() * 100
    return [result("LightGBM", "churn model", f"score {roc_auc_score(1 - test.renewed.astype(int), risk):.2f}", "0.50 is guessing, 1.00 is perfect", False,
                   f"{top:.0f} of the 100 riskiest did not renew; average is {(1 - test.renewed.astype(float)).mean() * 100:.0f}%")]


def check_fraud(ch, pg):
    """NetworkX: accounts with too many devices, and devices shared by many accounts."""
    import networkx as nx
    d = ch.query("SELECT account_id, device_id FROM test.account_devices").astype(str)
    g = nx.Graph()
    g.add_edges_from(zip(d.account_id, d.device_id))
    accounts = set(d.account_id)
    return [result("NetworkX", n, f"{k} {'devices' if n in accounts else 'accounts'}", "10 devices or 3 accounts at most", True)
            for n, k in g.degree() if k > (10 if n in accounts else 3)]


CHECKS = [check_drops, check_countries, check_change_date, check_release, check_events_and_fields, check_table_changes,
          check_two_databases, check_cause, check_churn, check_fraud]


def run_all(ch, pg, checks=CHECKS):
    rows = []
    for check in checks:
        try:
            rows += check(ch, pg)
        except Exception:
            traceback.print_exc()
            rows.append(dict(zip(ROW, [check.__name__, "check did not run", "", "", "ERROR", traceback.format_exc()[-300:]])))
    df = pd.DataFrame(rows, columns=ROW).astype(str)
    df.insert(0, "run_time", pd.Timestamp(datetime.now(timezone.utc)).tz_localize(None).floor("s"))
    df["run_time"] = df.run_time.astype("datetime64[s]")
    ch.insert("test.check_results", df)
    return df


def scorecard(ch, df):
    """Which planted problems were caught, and which alerts were not planted?"""
    p = ch.query(f"SELECT DISTINCT tool, item, description FROM test.planted_problems WHERE tool != 'statsforecast' OR day >= {TODAY} - 30 ORDER BY tool, item").astype(str)
    alerts = set(map(tuple, df[df.status == "ALERT"][["tool", "item"]].to_numpy()))
    planted = set(zip(p.tool, p.item))
    print("\n===== PLANTED PROBLEMS =====")
    for r in p.itertuples():
        print(f"{'CAUGHT' if (r.tool, r.item) in alerts else 'MISSED':7} {r.tool:20} {r.item:24} {r.description}")
    print("\n===== ALERTS WE DID NOT PLANT (false alarms) =====")
    print("\n".join(f"{t:20} {i}" for t, i in sorted(alerts - planted)) or "none")
    print("\n===== MODEL RESULTS =====")
    for r in df[df.tool.isin(["DoWhy", "LightGBM"])].itertuples():
        print(f"{r.tool:10} {r.actual} ({r.expected}). {r.note}")
    errors = df[df.status == "ERROR"]
    if len(errors):
        print("\n===== CHECKS THAT DID NOT RUN =====\n" + "\n".join(errors.tool))
    caught = len(planted & alerts)
    print(f"\nCaught {caught} of {len(planted)} planted problems")
    return caught, len(planted), len(errors)


def main():
    from db import ClickHouse, postgres
    ch, engine = ClickHouse(), postgres()
    while True:
        try:
            if ch.query("SELECT count() AS n FROM test.setup_done").n[0]:
                break
        except Exception:
            pass
        print("Waiting for the first data...")
        time.sleep(10)
    while True:
        caught, total, errors = scorecard(ch, run_all(ch, lambda sql: pd.read_sql(sql, engine)))
        if os.environ.get("RUN_ONCE"):
            raise SystemExit(1 if errors or caught < total else 0)
        print("Next run in 30 minutes")
        time.sleep(1800)


if __name__ == "__main__":
    main()
