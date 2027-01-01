# ml-test

A small test setup for trying ML tools on **dummy data only**. It runs its own ClickHouse, Postgres and Metabase.
Do not add real data, real passwords or company files. This repository is public.

## Start
1. Open **Code > Codespaces > Create codespace on main**.
2. Wait about 5 to 10 minutes the first time. Everything starts by itself.
   If it does not, run `bash start.sh` in the terminal.
3. See the results: `docker compose logs -f checks`

## What happens automatically
- 90 days of dummy data are created (about 630,000 rows), then new rows are added every minute.
- Problems are planted on purpose: missing rows, a spike, empty fields, new events, a table change and more.
- Every 30 minutes the ML tools run and show which planted problems were caught.

## Open Metabase
1. Open the **Ports** tab and click port 3000. Keep it private.
2. Create a test login, then add a ClickHouse database: host `clickhouse`, port `8123`, user `test`.
   The password is `CH_PASSWORD` in the `.env` file (run `cat .env`).
3. Results are in the table `test.check_results`. Planted problems are in `test.planted_problems`.

## Stop
Stop the codespace when you finish, to save free hours. Missing time is filled in at the next start.
To delete everything and start again: `docker compose down -v && bash start.sh`

## Tools
| Tool | Checks |
| --- | --- |
| statsforecast | Missing or extra rows |
| PyOD | Unusual countries |
| ruptures | The day a level changed |
| Evidently | New app version compared with the old one |
| DoWhy | Whether a release caused a change |
| DataComPy | ClickHouse compared with Postgres |
| LightGBM | Subscriptions that may not renew |
| NetworkX | Accounts on too many devices |
| Simple rules | New events, removed events, empty fields, zero values, table changes |
