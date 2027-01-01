"""Small helpers for the TEST ClickHouse and Postgres only."""
import os
import clickhouse_connect
from sqlalchemy import create_engine


class ClickHouse:
    def __init__(self):
        self.c = clickhouse_connect.get_client(
            host=os.environ["CH_HOST"], username="test", password=os.environ["CH_PASSWORD"])

    def query(self, sql):
        return self.c.query_df(sql)

    def command(self, sql):
        self.c.command(sql)

    def insert(self, table, df):
        self.c.insert_df(table, df)


def postgres():
    return create_engine(f"postgresql+psycopg2://test:{os.environ['PG_PASSWORD']}@{os.environ['PG_HOST']}/test")
