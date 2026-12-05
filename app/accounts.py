"""Narrow database interface: no general SQL or table writes from route handlers."""
import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from app.database import call_function


class Accounts:
    def __init__(self, settings):
        self.settings = settings

    def _call(self, name, parameters):
        statement = sql.SQL("SELECT * FROM {}.{}({})").format(
            sql.Identifier(self.settings.schema), sql.Identifier(name),
            sql.SQL(",").join(sql.Placeholder() for _ in parameters))
        with psycopg.connect(**self.settings.connection_kwargs(), row_factory=dict_row) as conn:
            result = conn.execute(statement, parameters).fetchone()
        # Connection context committed successfully before any result is returned.
        return result

    def register(self, request, password_hash):
        return self._call("register_client", (
            request.full_name, request.birth_date, request.phone, request.email, password_hash))

    def credentials(self, email):
        return self._call("find_account_credentials", (email,))

    def profile(self, user_id):
        return self._call("get_user_profile", (user_id,))

    def submit_license(self, actor_id, request):
        result = call_function(self.settings, "submit_driving_license", (
            actor_id, request.driving_license_id, request.issue_date, request.expiration_date,
            request.categories))
        profile = result["profile"]
        return {**profile, "next_action": next_action(profile)}


def next_action(profile):
    if profile["role"] == "admin":
        return "admin_workspace"
    status = profile["verification_status"]
    if status == "blocked":
        return "contact_admin"
    if status == "rejected":
        return "correct_license"
    if status == "verified":
        return "choose_vehicle"
    return "wait_for_review" if profile["has_driving_license"] else "submit_license"
