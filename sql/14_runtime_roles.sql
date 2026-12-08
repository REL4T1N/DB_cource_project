-- Повторяемая настройка прав после 13_roles.sql; запуск владельцем объектов.
-- Только сведения о версиях: готовность не требует доступа к данным клиентов.
-- Глобальный PUBLIC EXECUTE по умолчанию нельзя снять только IN SCHEMA.
-- Этот шаг применяется от отдельного владельца NOLOGIN приложения.
ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;

DO $runtime$
BEGIN
    EXECUTE format('GRANT SELECT (version) ON %I.schema_migrations TO carsharing_api', current_schema());
END $runtime$;
