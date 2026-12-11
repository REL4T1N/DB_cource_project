-- Дополнительные индексы чтения; уникальные индексы целостности сохраняются.
-- Каталог с keyset-пагинацией по ID: компактный индекс только выдаваемых машин.
CREATE INDEX IF NOT EXISTS available_vehicles_id ON vehicles(id)
    WHERE status='available' AND fuel_level>=15;
-- Полуоткрытое окно успешных оплат; покрывает сумму и ID аренды без чтения heap
-- при установленной visibility map. Отказы не занимают место в индексе.
CREATE INDEX IF NOT EXISTS successful_payments_time ON payments(attempted_at)
    INCLUDE (amount, rental_id) WHERE status='succeeded';
-- История клиента, новые поездки первыми; id разрешает совпадения времени.
CREATE INDEX IF NOT EXISTS client_rentals_time ON rentals(user_id, start_time DESC, id DESC);
