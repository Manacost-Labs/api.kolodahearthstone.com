# Koloda Hearthstone API

API и веб-панель для данных Hearthstone. Сервис собирает статистику Стандарта,
Вольного, Полей сражений и Арены, хранит каталоги карт и архив матчей.

[Веб-панель](https://api.kolodahearthstone.com/)
· [Swagger](https://api.kolodahearthstone.com/docs)
· [OpenAPI](https://api.kolodahearthstone.com/openapi.json)

## Быстрый старт

Публичные запросы не требуют токена.

```bash
curl 'https://api.kolodahearthstone.com/v1/battlegrounds/firestone/compositions?mmr=10&limit=5'
```

- `/v1` — статистика, поиск и состояние источников.
- `/api/v1` — каталоги карт, героев и игровых объектов.
- `/datasets/{source_id}` — сохранённый снимок отдельного источника.
- `/v1/graphql` — GraphQL. Для закрытых операций см. [правила доступа](docs/API_TOKENS.md).

## Документация

- [Справочник API](docs/API.md) и [полный каталог маршрутов](docs/API_ROUTES.md)
- [Firestone для Полей сражений](docs/API.md#firestone-battlegrounds)
- [Первые запросы](docs/GETTING_STARTED.md), [интеграция](docs/INTEGRATION_GUIDE.md) и [SDK](docs/SDK.md)
- [GraphQL](docs/GRAPHQL_API.md), [поиск и MCP](docs/material-search-mcp.md)
- [Источники и форматы данных](docs/DATA_CATALOG.md)
- [Веб-панель](panel-next/README.md), [управление сбором](docs/PARSER_CONTROL_API.md) и [выкладка](DEPLOY.md)

## Разработка

```bash
make setup
make check
```

[Как вносить изменения](CONTRIBUTING.md)
