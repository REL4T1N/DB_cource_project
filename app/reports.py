"""Reports read current payments through checked, narrowly granted SQL functions."""
from app.database import call_function


class Reports:
    def __init__(self, settings):
        self.settings = settings

    def revenue(self, actor_id, query):
        result = call_function(self.settings, 'report_monthly_revenue', (
            actor_id, query.from_time, query.to_time))
        return {'report_id': 4, 'items': result['items']}

    def debts(self, actor_id):
        result = call_function(self.settings, 'report_current_debts', (actor_id,))
        return {'report_id': 9, 'items': result['items']}
