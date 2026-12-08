"""Narrow catalog operations commit before returning an HTTP response."""
from app.database import call_function


class Catalog:
    def __init__(self, settings):
        self.settings = settings

    def page(self, actor_id, collection, query):
        result = call_function(self.settings, 'list_catalog', (
            actor_id, collection, query.name, getattr(query, 'brand_id', None),
            getattr(query, 'category', None), query.limit, query.offset, query.sort))
        return {**result, 'limit': query.limit, 'offset': query.offset}

    def card(self, actor_id, collection, entry_id):
        return call_function(self.settings, 'get_catalog_entry', (actor_id, collection, entry_id))['card']

    def save_brand(self, actor_id, body, entry_id=None):
        return call_function(self.settings, 'save_brand', (actor_id, entry_id, body.name))['card']

    def save_model(self, actor_id, body, entry_id=None):
        return call_function(self.settings, 'save_model', (
            actor_id, entry_id, body.brand_id, body.name, body.category))['card']

    def delete(self, actor_id, collection, entry_id):
        call_function(self.settings, 'delete_catalog_entry', (actor_id, collection, entry_id))
