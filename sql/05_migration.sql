-- Миграция 2. У существующих услуг поле enabled получает значение true.
ALTER TABLE services ADD COLUMN enabled boolean NOT NULL DEFAULT true;
