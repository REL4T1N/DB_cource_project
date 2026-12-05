"""Administrative database operations check the actor again inside SQL."""
import psycopg
from psycopg import sql
from psycopg.rows import dict_row


class Administration:
    def __init__(self, settings):
        self.settings = settings

    def verifications(self, actor_id, query):
        with psycopg.connect(**self.settings.connection_kwargs(), row_factory=dict_row) as conn:
            result = conn.execute(sql.SQL("SELECT * FROM {}.list_verifications(%s,%s,%s,%s,%s)").format(
                sql.Identifier(self.settings.schema)),
                (actor_id, query.status, query.limit, query.offset, query.sort)).fetchone()
        return {**result, "limit": query.limit, "offset": query.offset}
