"""Administrative database operations check the actor again inside SQL."""
import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from app.database import call_function
from app.accounts import next_action


class Administration:
    def __init__(self, settings):
        self.settings = settings

    def verifications(self, actor_id, query):
        with psycopg.connect(**self.settings.connection_kwargs(), row_factory=dict_row) as conn:
            result = conn.execute(sql.SQL("SELECT * FROM {}.list_verifications(%s,%s,%s,%s,%s)").format(
                sql.Identifier(self.settings.schema)),
                (actor_id, query.status, query.limit, query.offset, query.sort)).fetchone()
        return {**result, "limit": query.limit, "offset": query.offset}

    def verification_card(self, actor_id, user_id):
        return call_function(self.settings, "get_verification_card", (actor_id, user_id))["card"]

    def decide(self, actor_id, user_id, request):
        return call_function(self.settings, "decide_verification", (
            actor_id, user_id, request.decision, request.expected_version, request.reason))["profile"]

    def set_block(self, actor_id, user_id, request, *, blocked):
        profile = call_function(self.settings, 'set_client_block', (
            actor_id, user_id, request.expected_version, blocked, request.reason if blocked else None))['profile']
        return {**profile, 'next_action': next_action(profile)}
