"""ORM document review and the remaining legacy client blocking operation."""
from app.database import call_function
from app.accounts import next_action
from app.transactions import run_operation
from app import verifications


class Administration:
    def __init__(self, settings, session_factory):
        self.settings = settings
        self.session_factory = session_factory

    def verifications(self, actor_id, query):
        return run_operation(self.session_factory, actor_id, 'list_verifications', verifications.queue, query)

    def verification_card(self, actor_id, user_id):
        return run_operation(self.session_factory, actor_id, 'get_verification_card', verifications.card, user_id)

    def decide(self, actor_id, user_id, request):
        return run_operation(self.session_factory, actor_id, 'decide_verification', verifications.decide, user_id, request)

    def set_block(self, actor_id, user_id, request, *, blocked):
        profile = call_function(self.settings, 'set_client_block', (
            actor_id, user_id, request.expected_version, blocked, request.reason if blocked else None))['profile']
        return {**profile, 'next_action': next_action(profile)}
