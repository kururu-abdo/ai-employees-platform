# Connectors & field mapping

Creating or editing a connector requires both `X-Admin-Key` and `X-API-Key`. Keep the admin key out of tenant browsers.

The movable data layer is the core of the platform: a client who already has
a database keeps it. You configure a connector + mapping; employees query
canonical concepts; the connector translates.

## Mapping spec

```json
{"entity": "property",
 "fields": {"id": "listing_id", "title": "name_ar", "price": "price_sar",
            "city": "city_name", "rooms": "bedrooms", "description": "details"}}
```

- Keys are canonical concepts the runtime understands (`id`, `title`,
  `price`, `city`, `rooms`, `description` — extend per sector).
- Values are client column names, or dotted JSON paths for REST
  (`"price": "pricing.amount"`).
- Changing the mapping via `PATCH /connectors/{id}` changes the data path
  immediately. A test remaps `price` to the bedrooms column and verifies
  filtering behavior changes — mapping, not code, drives results.

## Built-in connectors

| Type | Config | Notes |
|---|---|---|
| `csv` | `{"path": "data/listings.csv"}` | UTF-8, header row |
| `sql` | `{"path": "client.db", "table": "listings"}` or `{"dsn_env": "CLIENT_DB_DSN", "table": "listings"}` | SQLite file read-only (`mode=ro`); Postgres via optional `psycopg`, read-only transaction. Table/column identifiers validated against a strict pattern; values never interpolated |
| `rest` | `{"url": "...", "items_path": "data.items", "auth_header_env": "CLIENT_API_TOKEN"}` | GET JSON list; bearer token from env |

## Security rules

- **Read-only by default**: connectors never write to client systems. Write
  tools write to the platform DB (leads) with permission flags + audit.
- **Secrets by reference**: config stores env-var *names* (`dsn_env`,
  `auth_header_env`), never secret values — safe to show in admin UI/logs.
- **Tenant scoping**: a connector belongs to one tenant; employees can only
  use connectors of their own tenant (enforced in the store layer).
- Recommend a dedicated read-only DB user per client with access only to the
  mapped tables/views.

## Adding a connector

Subclass `BaseConnector` in `app/connectors.py`, implement `fetch_all()`
returning a list of raw dicts, register it in `CONNECTORS`. Search, mapping,
filtering, citations and health checks come for free. Candidates: MySQL,
Supabase (REST), Google Sheets, Odoo/ERP APIs, Salla/Zid commerce APIs.
