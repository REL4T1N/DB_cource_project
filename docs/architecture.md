# Архитектура приложения

Приложение — модульный монолит: один процесс FastAPI с предметными Python-модулями и отдельный сервер PostgreSQL 16. Диаграмма отражает текущий код `app/`, операторские команды `scripts/`, SQL и конфигурацию `docker-compose.yml`.

Сплошные стрелки показывают обращения между компонентами, пунктирные — зависимости. Предметные блоки внутри API обозначают группы модулей одного приложения.

```mermaid
flowchart TB
    USER["Клиент / администратор<br/>Браузер со Swagger UI или HTTP-клиент"]
    OPERATOR["Оператор БД"]

    subgraph COMPOSE["Docker Compose"]
        direction TB

        subgraph API["Сервис api — Python 3.12 / Uvicorn / FastAPI"]
            direction TB
            ENTRY["app.main.create_app<br/>HTTP :8000 · Swagger UI /docs"]
            HTTP["HTTP-маршруты<br/>app/routers/* · app/offers.py · app/promocodes.py"]
            CONTRACTS["Pydantic-схемы и обработчики ошибок<br/>Валидация запросов и формирование ответов"]
            AUTH["Зависимости доступа<br/>app/dependencies.py · app/security.py<br/>JWT / Tokens · роли · Argon2id"]

            subgraph BUSINESS["Предметные сервисы Python"]
                ACCOUNTS["Accounts / Administration<br/>Аккаунты, документы, допуск и блокировки"]
                FLEET["Catalog / Vehicles / Offers / Promocodes<br/>Автопарк, тарифы, услуги и промокоды"]
                RENTALS["Rentals<br/>Старт, возврат, история и повтор оплаты<br/>Расчёт цены и имитация платежей"]
                MAINTENANCE["Maintenance<br/>Открытие и закрытие ТО"]
                REPORTS["Reports<br/>Девять административных отчётов"]
            end

            ORM["SQLAlchemy Session и ORM<br/>app/transactions.py · app/orm.py · app/lock_views.py<br/>Транзакции, блокировки и psycopg-драйвер"]
            DIRECT["Прямое подключение psycopg<br/>app/database.py<br/>Вызов SQL-отчётов и проверка готовности"]
            HEALTH["GET /health<br/>Проверка БД и состояния миграций"]
        end

        SETUP["Сервис setup — разовые команды<br/>scripts.manage_db<br/>migrate · seed-demo · refresh-revenue"]
        ADMINCLI["Отдельный CLI-процесс в контейнере api<br/>python -m scripts.create_admin<br/>Операторские учётные данные"]

        subgraph POSTGRES["Сервис db — PostgreSQL 16 / схема carsharing по умолчанию"]
            DATA[("17 таблиц<br/>Предметные данные · audit_log<br/>payment_simulator_config · schema_migrations<br/>Ограничения, индексы и триггеры")]
            VIEWS["Представления<br/>Каталог · карточки · lock-проекции<br/>mv_monthly_revenue"]
            SQLREPORTS["SQL-функции отчётов<br/>report_analytics<br/>report_monthly_revenue<br/>report_current_debts"]
        end

        VOLUME[("Docker volume postgres_data")]
    end

    USER -->|"HTTP / JSON · Bearer JWT для защищённых маршрутов"| ENTRY
    ENTRY --> HTTP
    ENTRY --> HEALTH
    HTTP -.-> CONTRACTS
    HTTP -.->|"Авторизация защищённых маршрутов; регистрация и вход"| AUTH
    AUTH -->|"Актуальный профиль пользователя из БД"| ACCOUNTS

    HTTP --> ACCOUNTS
    HTTP --> FLEET
    HTTP --> RENTALS
    HTTP --> MAINTENANCE
    HTTP --> REPORTS

    ACCOUNTS --> ORM
    FLEET --> ORM
    RENTALS --> ORM
    MAINTENANCE --> ORM
    REPORTS --> DIRECT
    HEALTH --> DIRECT

    ORM -->|"Чтение и запись; carsharing_backend"| DATA
    ORM -->|"Чтение и блокировки"| VIEWS
    DIRECT -->|"EXECUTE; carsharing_backend"| SQLREPORTS
    DIRECT -->|"Проверка истории и объектов схемы"| DATA
    SQLREPORTS -->|"Чтение"| DATA
    SQLREPORTS -->|"Каталог доступных машин"| VIEWS
    VIEWS -->|"Источник данных"| DATA

    OPERATOR -->|"docker compose run --rm setup"| SETUP
    OPERATOR -->|"docker compose exec api"| ADMINCLI
    SETUP -->|"Операторское подключение; SET ROLE carsharing_owner"| POSTGRES
    ADMINCLI -->|"ORM-транзакция; SET LOCAL ROLE carsharing_owner"| DATA
    POSTGRES --- VOLUME

    classDef actor fill:#f8fafc,stroke:#64748b,color:#0f172a
    classDef api fill:#eff6ff,stroke:#2563eb,color:#172554
    classDef business fill:#f0fdf4,stroke:#16a34a,color:#14532d
    classDef storage fill:#fff7ed,stroke:#ea580c,color:#7c2d12
    classDef tooling fill:#faf5ff,stroke:#9333ea,color:#581c87

    class USER,OPERATOR actor
    class ENTRY,HTTP,CONTRACTS,AUTH,HEALTH,ORM,DIRECT api
    class ACCOUNTS,FLEET,RENTALS,MAINTENANCE,REPORTS business
    class DATA,VIEWS,SQLREPORTS,VOLUME storage
    class SETUP,ADMINCLI tooling
```