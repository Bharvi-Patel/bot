# One codebase, many stores: the end-to-end flow

How the B3 platform runs every store from one shared code base: the onboarding portal (`onboard`), the storefront (`mw`),
the store API (`api`) and the shopping assistant (`bot`). It follows one request from a domain name all the way to that
store's own database, and explains how a new store comes into being.

For the assistant's internals (router, tools, reply checks, Ringg) see [how-it-works.md](how-it-works.md). This document
is the layer underneath it.

File references are `repo/path:line` across the four repositories (`Documents/onboard`, `Documents/mw`, `Documents/api`,
`Documents/bot`). Line numbers are as of 2026-11-29 (`onboard`: branch `master` and `origin/development`, which have the
same application code).

## Contents
1. [The big picture](#1-the-big-picture)
2. [The one key: the Store-UUID](#2-the-one-key-the-store-uuid)
3. [The databases: what is shared and what is per store](#3-the-databases-what-is-shared-and-what-is-per-store)
4. [Flow 1: a visitor opens a store's website (mw)](#4-flow-1-a-visitor-opens-a-stores-website-mw)
5. [Flow 2: the API switches to that store's database (api)](#5-flow-2-the-api-switches-to-that-stores-database-api)
6. [Flow 3: page data, end to end](#6-flow-3-page-data-end-to-end)
7. [Flow 4: logins, cart and orders](#7-flow-4-logins-cart-and-orders)
8. [Flow 5: the shopping assistant (bot)](#8-flow-5-the-shopping-assistant-bot)
9. [Images and the CDN folders](#9-images-and-the-cdn-folders)
10. [Caches: where each store's data is kept and for how long](#10-caches-where-each-stores-data-is-kept-and-for-how-long)
11. [Background work: queues, imports and syncs](#11-background-work-queues-imports-and-syncs)
12. [The life of a store: from creation to live](#12-the-life-of-a-store-from-creation-to-live)
13. [Deploying the shared code](#13-deploying-the-shared-code)
14. [Running it locally](#14-running-it-locally)
15. [Risks and open questions found while tracing](#15-risks-and-open-questions-found-while-tracing)
16. [Code map](#16-code-map)

---

## 1. The big picture

There is **one copy of each application**. A store is not a separate deployment; it is a **row in the master database**
plus **its own MySQL database** plus **its own CDN folder**. Every request carries the store's ID, and each layer uses it
to pick that store's settings and data.

```
 shopper's browser  ── https://southjacksonfurniture.com ──┐      ┌── https://athensfurnituremart.com
                                                            v      v
 ┌──────────────────────────── mw  (ONE Laravel + Vue app, port 8000) ─────────────────────────────┐
 │ bootstrap/app.php: domain ──> GET api/generate-store-info?front_url=<domain> ──> that store's env  │
 │   (STORE_ID, BUCKET_FOLDER, APP_NAME, ...) is loaded into the process for this request            │
 │ every API call adds header  Store-UUID: <STORE_ID>                                                 │
 └───────────────┬───────────────────────────────────────────────────────────┬──────────────────────┘
                 │ HTTP + Store-UUID                                          │ POST /chat + Store-UUID
                 v                                                            v
 ┌──────── api (ONE Laravel app, port 8001) ────────┐          ┌──── bot (ONE FastAPI app, port 8100) ────┐
 │ SetStoreConnection middleware:                   │  <────── │ stores/<uuid>.json = assistant settings  │
 │  Store-UUID ──> tenants row in api_master_db     │  HTTP +  │ every tool call ──> api with Store-UUID  │
 │  ──> rewires the "mysql" connection to that      │ Store-   │ RAG rows filtered WHERE store_uuid = ... │
 │      store's own database, cache prefix, mail    │  UUID    └──────────────────────────────────────────┘
 └──────┬─────────────────────┬─────────────────────┘
        v                     v                      shared:  api_master_db (tenants), api_tires_db (tire/wheel PIM),
  store A database      store B database                      CDN cdn.b3c2.com (one folder per store + per vendor),
  (products, orders,    (same tables,                         Neon Postgres RAG table (rows tagged by store_uuid)
   customers, pages,     different data)
   settings, PIM copy)
```

Before any of this, a merchant signs up in the **onboarding portal** (`onboard`, a separate Laravel app): it records the
merchant, the store type, chosen modules/features, the domain and the subscription payment (section 12).

| Layer | One per... | Knows the store from | Where the store's data lives |
|---|---|---|---|
| **onboard** portal | platform | its own `stores` table (merchant's account) | its own MySQL database: merchants, stores, plans, payments |
| **mw** storefront | platform | the **domain** of the request → API lookup | nothing of its own: everything comes from `api` |
| **api** back office + store API | platform | the **`Store-UUID` header** on every call | that store's own MySQL database, chosen per request |
| **bot** assistant | platform | the **`Store-UUID` header** set by `mw` (or the Ringg call's variable) | `stores/<uuid>.json`, `api`, RAG rows tagged with the uuid |
| **master database** `api_master_db` | platform | — | the `tenants` table: one row per store |
| **store database** | store | — | everything else for that store |

---

## 2. The one key: the Store-UUID

Each store has a 32-character ID, the **Store-UUID** (South Jackson Furniture: `56695974416925887669406417382718`).
It is the primary key that ties every layer together:

| Where | What it is called | Set by |
|---|---|---|
| `api_master_db.tenants.uuid` | the store's row | store onboarding (section 12) |
| store's `env` blob in that row | `STORE_ID` | store onboarding |
| mw process environment | `STORE_ID`, `VITE_STORE`, `services.api.store_uuid` | `mw/bootstrap/app.php:135-152` from the lookup |
| every mw → api call | header `Store-UUID` | `mw/app/Services/ApiService.php:15-18` |
| every bot → api call | header `Store-UUID` | `bot/bot/api_client.py` |
| bot settings file | `stores/<uuid>.json` | added by hand per store |
| RAG rows | column `store_uuid` | `rag/ingest_store.py <uuid>` |
| caches | prefixes `store_<uuid>_` (api), `front_store_<uuid>` (mw) | the middleware / bootstrap |

**The rule everywhere:** the store is decided by the server from the domain or a trusted header, never from anything
the shopper (or the AI model) typed. The bot refuses request bodies with extra fields; the API trusts only the header
that `mw` or the bot sets on the server side.

---

## 3. The databases: what is shared and what is per store

```
 api_master_db (shared)            api_tires_db (shared)             <store>_db  (one per store)
 ─────────────────────             ─────────────────────             ───────────────────────────
 tenants                           tire / wheel / vehicle            stores (name, logos, settings, smtp)
   uuid                            catalog (PIM)                     pages, faqs, blogs, menus, widgets, layouts
   db  {DB_WRITE_HOST,             models with                       categories, brands, vendors, products,
        DB_READ_HOST_1/2,          $connection = 'mysql_tires'        variations, prices, images
        port, database,                                              customers, users (admins), roles/permissions
        username, password,                                          carts, wishlists, orders, payments, coupons
        charset, collation}                                          pim_* tables: this store's own copy of the
   front_url  (live domain)                                            furniture catalog from vendor feeds
   demo_url   (staging domain)                                       activity logs, queue-related rows
   cdn_folder (store's CDN folder)
   env        (mw settings blob)
   status     (1..8, see 12)
```

- **`api_master_db`**: only the `tenants` table is read by code (`api/app/Models/Tenant.php:9-13`). There is no migration
  for it in `api`; rows are created by the outside onboarding service (section 12).
- **`api_tires_db`** (`mysql_tires` connection, `api/config/database.php:87-108`): one shared tire/wheel/vehicle catalog,
  read by `api/app/Models/Pim/Tire*`, `Wheels*`, `Vehicle*` and served at `/pim/pim/tire/...` (`api/routes/api_pim.php`).
- **Each store's database**: everything else, including the **furniture PIM** (`pim_products`, `pim_vendors`,
  `pim_categories`, `pim_brands` ... from `api/database/migrations/2025_08_27_090217_create_pim_tables.php`). Those models
  have no `$connection`, so they live in **each store's own database**: every store keeps its own copy of the vendor
  catalog, then copies what it sells into its own `products` / `brands` / `categories` tables (section 11).
- **`mw` has no data of its own.** Its `database/migrations` are only stock Laravel tables; catalog, customers and orders
  all come from `api`. mw keeps only caches and sessions.
- **The bot** holds no store database login. Its only database is the RAG table on Neon Postgres (one table for all
  stores, every row tagged `store_uuid`).

---

## 4. Flow 1: a visitor opens a store's website (mw)

All store domains point at the **same** `mw` server. Before Laravel even boots, `mw/bootstrap/app.php` turns the domain
into a store:

1. **Read the domain** (`:19-24`): `HTTP_HOST`, minus `www.` and the port.
   `localhost` / `127.0.0.1` skip everything below and use the plain `.env` (local development, section 14).
2. **Look up the store** (`:54-101`):
   - Redis key `tenant:<domain>` first (TTL `TENANT_CACHE_TTL`, default 3600 s).
   - On a miss: `GET {API_URL}/generate-store-info?front_url=<domain>` (3 s timeout). The API answers from
     `tenants` with `uuid, live_url (front_url), demo_url, cdn_folder, env, status`
     (`api/app/Http/Controllers/Admin/TenantController.php:15-50`, a `LIKE` match on `front_url` / `demo_url`).
3. **Gate on status** (`:30-36`, `:114-132`), rendered by `mw/bootstrap/tenant-error-page.php`:

   | status | meaning | what the visitor gets |
   |---|---|---|
   | 1-3 | initialized / CDN folder created / DB created | 503 "Coming Soon" |
   | 4, 5 | demo mode / live DNS created | site, **only on `demo_url`** |
   | 6 | live | site on `live_url` (and `demo_url`) |
   | 7 | terminated | 503 "Store Terminated" |
   | 8 | error | 500 "Store Error" |
   | no row | — | 503 "Store Not Found" |

4. **Become that store for this request** (`:135-152`): every key in the store's `env` blob is written into
   `$_ENV` / `putenv` (`STORE_ID`, `BUCKET_FOLDER`, `APP_NAME`, mail and payment settings...), then derived values are set:
   `VITE_STORE = STORE_ID`, `VITE_ASSET_FOLDER_PATH = FOLDER_BASE_URL/BUCKET_FOLDER`,
   `CACHE_PREFIX = front_store_<STORE_ID>`. The domain is added to `SANCTUM_STATEFUL_DOMAINS` (`:156-161`) so logins work.
5. **Separate storage per domain** (`:190-206`): file cache, sessions, compiled views and logs go to
   `storage/<domain>/...`, so two stores never share a session or cache file.
6. If the lookup throws, mw silently falls back to the base `.env` (`:163-165`).

From here on Laravel's normal `config()` reads these values: `services.api.store_uuid` (`mw/config/services.php:34-37`),
bot settings (`:39-46`), cache prefix (`mw/config/cache.php:109`).

> `php artisan domain:cache-clear <domain>` (`mw/app/Console/Commands/DomainCacheClear.php`) empties one domain's
> storage folder and its `tenant:<domain>` Redis key, e.g. after changing a store's `env`.

---

## 5. Flow 2: the API switches to that store's database (api)

Every storefront and back-office route group in `api/routes/api.php` runs the `setStoreConnection` middleware
(storefront `:152-286`, admin login/setup `:288-305`, back office `:311-575`, admin PIM `:112-129`).

`api/app/Http/Middleware/SetStoreConnection.php`:
1. Read `Store-UUID` header, or `storeId` param (`:31-34`). Missing → error "Missing required header: Store-UUID" (`:35-43`).
2. `DynamicConnectionService::setConnection($uuid)` (`:47`), then load the store's mail settings (`:49`).

`api/app/Services/DynamicConnectionService.php::setConnection()`:

| Step | Lines | Effect |
|---|---|---|
| Isolate cache | `:36-49` | Redis prefix `store_<uuid>_`; with the file driver, cache dir `storage/framework/cache/data/store_<uuid>` |
| Find the store | `:52-63` | `Cache::remember("tenant:<uuid>", 24 h)` → `Tenant::where('uuid', ...)` in `api_master_db`; not found → exception |
| Rewire `mysql` | `:66-94` | the default connection now points at the tenant's `db` JSON: write host, read replicas, database, user, password |
| Store config | `:96-98` | `app.frontend_url` (demo_url, else front_url), `app.cdn_folder` (default `b3c2`), `app.storeUuid` |
| Reset | `:102-126` | Redis, queue and cache drivers reset; default connection `mysql::write`, old connections purged |

`api/app/Services/DynamicMailConfigService.php:18-40` then reads `stores.smtp_settings` from **that store's** database, so
order and password emails go out through the store's own SMTP with the store's name.

After this, every Eloquent model without an explicit connection (products, orders, customers, users, pages, `pim_*`...)
reads and writes **that store's database only**. The same controller code serves every store.

Routes with **no** store middleware: `/generate-store-info` (store lookup), `/clear-cache`, `/pim/pim/tire/*` (shared tires
DB), `POST admin/store-flags/bulk` (loops over all tenants itself), and a few test routes (`/cache-test`, `/user`, `/test-s3`).

---

## 6. Flow 3: page data, end to end

What happens when a shopper opens the home page of South Jackson:

```
 browser ── GET / ──> mw  bootstrap: domain → store env (section 4)
                       HandleInertiaRequests::share  (mw/app/Http/Middleware/HandleInertiaRequests.php)
                         storedata          = StoreHelper::getStoreData()  ── GET /stores ──────────┐
                         sharedCategoryTree = GET /menu/mega-menu  (cached 1 h)                     │
                         sharedTopMenu      = GET /menu/top-menu   (cached 1 h)                     │
                         viteAssetFolderPath, viteStore, chatEnabled, ringgAgentId, ...            │
                       HomeController@index ── getMany(/home?type=..., /page/<homepage>, /blogs) ──┤
                                                                                                   v
                                                         api  SetStoreConnection → store DB → JSON
                       <── Inertia page (HTML + data-page JSON) <──────────────────────────────────┘
 browser: app-frontend.js → Pinia storeInfo.setStore(storedata) → Header.vue, widgets, ChatWidget.vue read it
```

- **`/stores`** (`api/app/Http/Controllers/Front/StoreController.php:17`) is the store's identity: name, phone, address,
  logos, settings, pages, widgets, layout, finance options. `mw` strips secrets before sending it to the browser
  (`smtp_settings`, captcha secret, Google key, Facebook secret; `HandleInertiaRequests.php:46-57`).
- **Look and content are data, not code.** Header layout (`storesLayoout.layout_setting.header_layout`, or a custom header
  builder), widgets, homepage slug, menus, page-builder pages: all come from the store's database through the API. There is
  one Vue build for all stores (`mw/resources/js/index/components/Header.vue:1200-1437`, `FrontendLayout.vue:448-489`).
- Every API call is made by `mw/app/Services/ApiService.php` with `Store-UUID` already set; controllers add a customer
  token when needed.

Representative pages and the API calls they make:

| Page | mw controller | api endpoints |
|---|---|---|
| Home | `HomeController@index` | `/home?type=...`, `/page/{slug}`, `/blogs` |
| Category `/collection/{slug}` | `CategoryController@category` | `categories/{slug}`, `/home?type=sliders` |
| Product `/p/{slug}` | `ProductController@productview` | `product/{slug}`, `/faqs/product/{slug}`, related, reviews |
| Search | `ProductController@productsearch` | `/popular-categories`, `/getproduct`, `POST /products/search` |
| Cart | `ProductController` | `GET /cart`, `/cart/add`, `/cart/updateqty`, `/cart/remove`, `/cart/coupon`, `/calculate-tax` |
| Checkout | `CheckoutController` | `/cart`, `/customer/addresses/list`, `/orders/status`, `POST /orders` |
| My orders | `OrderController` | `/orders`, `/orders/{uuid}` |
| CMS page | `PagesController@show` | `page/{slug}` |

---

## 7. Flow 4: logins, cart and orders

Customers, admins, carts and orders all live **in the store's own database**, so an account exists only in the store
where it was created.

- **Customer login**: browser → `mw` `POST /api/login` (`mw/app/Http/Controllers/AuthController.php:38-54`) → `api`
  `POST /login` (`api/app/Http/Controllers/Front/CustomerAuthController.php:29`, guard `customer-api`, JWT via
  `tymon/jwt-auth`). The JWT is kept by `mw` in the session (`customer_token`, `customer_uuid`) and in the browser's
  `localStorage` (`fronttoken`), and forwarded to `api` as `Authorization: Bearer` on cart, checkout and order calls.
- **Guests**: the browser makes a UUID (`localStorage.guest_token`, `mw/resources/js/services/api.js:20-35`), sent as
  `X-Guest-Token`; the API stores it as `carts.session_id`.
- **Admins (back office)**: `POST /admin/login` (`api/app/Http/Controllers/Admin/AuthController.php:28-69`) against the
  store's `users` table; permissions are Spatie roles in the store's database. The admin UI picks the store with the same
  `Store-UUID` header.
- **Single sign-on from the onboarding portal** ("open my store's admin"):
  ```
  onboard  SsoLoginController (onboard/app/Http/Controllers/Auth/SsoLoginController.php:41-108)
     JWT {email, name, store_uuid, role: super_admin | store_admin, exp: 10 min}, HS256 with SSO_SECRET
     ── POST https://<store domain>/api/verify-external-token  (header Store-UUID) ──>
  mw  Admin/SsoController ── POST admin/verify-external-token ──> api (shared secret JWT_SHARED_SECRET)
     <── verify_token
  onboard returns  https://<store domain>/sso-login?token=<verify_token>  → mw /sso-login → api admin/sso-login
     → admin session in that store's back office
  ```
  `super_admin` (platform staff, `onboard/master`) becomes an in-memory admin in `api`; `store_admin` (the merchant) must
  exist in the store's `users` table. `SSO_SECRET` in onboard and `JWT_SHARED_SECRET` in api must be the same value.
- **Emails** go out through the store's own SMTP settings (section 5).

---

## 8. Flow 5: the shopping assistant (bot)

The bot is one service for all stores and follows the same rule: the store comes from a trusted header.

1. `ChatWidget.vue` posts `{message, history}` to `mw` `POST /api/chat`.
2. `mw/app/Http/Controllers/ChatController.php` resolves the store **on the server** (`services.api.store_uuid`, else
   `storedata.stores.uuid`, `:251-267`) and calls the bot with `X-Bot-Key`, `Store-UUID`, `X-Client-Id`,
   `X-Conversation-Id` and, for a logged-in customer, `X-Customer-Token` / `X-Customer-Uuid` (`:103-122`).
3. The bot loads `stores/<uuid>.json` (`bot/bot/stores.py`, `bot/bot/store_config.py`). No file or `"enabled": false`
   → "The shopping assistant isn't available right now", no model call.
4. Every tool calls `api` with the same `Store-UUID` (so it reads that store's database, section 5) and every RAG search
   filters `WHERE store_uuid = <uuid>`.
5. **Voice (Ringg)**: one Ringg agent can serve several stores. `ChatWidget.vue` passes `store_uuid` and `store_name` as
   call variables; the bot checks the agent ID against `RINGG_AGENT_STORES` before running any tool.

Adding a store to the assistant = settings file + RAG ingest + (for voice) the agent/store mapping. Details in
[how-it-works.md](how-it-works.md) sections 3, 9, 10 and [deploy/README.md](../deploy/README.md).

---

## 9. Images and the CDN folders

All images live on one CDN, `https://cdn.b3c2.com`, in **folders**:

| Folder | Holds | Chosen by |
|---|---|---|
| store folder (`tenants.cdn_folder`, also `BUCKET_FOLDER` in the store's env; e.g. `southjacksonfurniture`) | logo, favicon, sliders, banners, page-builder images, category/blog images | the store |
| vendor folder (`vendors.folder_name`, e.g. `ashley`, `foa`) | product images | the product's brand → vendor |
| `b3c2` | shared theme icons, admin assets (`VITE_ASSET_ADMIN_FOLDER_PATH`) | fixed |
| `assets/images` | the "no image" placeholders | fixed |

The API returns image base paths with the **literal word `cdn_folder`** in them (`AWS_IMAGE_URL=https://cdn.b3c2.com/cdn_folder`,
e.g. `api/app/Http/Controllers/Front/ProductController.php:214`, `Front/StoreController.php:84`). The front end swaps it:

- **Product images**: `imagePath.replace('cdn_folder', product.cdn_folder ?? brand.vendor.folder_name)`
  (`mw/resources/js/index/components/CartSidebar.vue:359-369`, `PopularProducts.vue:271-276`, and about 30 other files).
  The bot does the same in `bot/bot/api_client.py` (`CDN_PLACEHOLDER`).
- **Store assets (logo...)**: `mw` uses `viteAssetFolderPath` = `FOLDER_BASE_URL/BUCKET_FOLDER`
  (`Header.vue:308-309`, `:1070`). **If `BUCKET_FOLDER` is wrong, the logo disappears** (the CDN answers 403 for a
  missing file): this is exactly the local "logo not showing" bug fixed on 2026-11-29.

Uploads from the back office go to `{vendor or store cdn_folder}/images/{type}/original/...` plus resized copies
(`api/app/Http/Controllers/Admin/ImageUploadController.php:146-216`, `api/app/Jobs/ProcessAndUploadImageJob.php`).

---

## 10. Caches: where each store's data is kept and for how long

| Where | Key | TTL | Separated per store by |
|---|---|---|---|
| mw bootstrap (Redis) | `tenant:<domain>` | `TENANT_CACHE_TTL` (1 h) | the domain |
| mw | `store_data` (`StoreHelper.php:15-36`) | 1 h | `CACHE_PREFIX=front_store_<uuid>` / `storage/<domain>/` |
| mw | `shared_category_tree`, `shared_top_menu`, `category_slug_list`, `stores_pages_data` | 1 h | same |
| mw | whole anonymous GET pages (`SetResponseCachePolicy`) | 60 s | full URL incl. host |
| api | `tenant:<uuid>` | 24 h | Redis prefix `store_<uuid>_` |
| api | `tenants:all` (for commands, queue workers) | 1 h | — (global list) |
| api | category tree, product listings, pages, sliders | 5 min - 24 h | Redis prefix / file dir per store |
| bot | brand list, store contact text | 5 min | keyed by uuid |
| bot | store settings files | re-read every 60 s | file per uuid |

**Clearing:**
- one storefront domain: `php artisan domain:cache-clear <domain>` (mw); locally `php artisan cache:clear` in `mw`.
- one store's API cache: `GET /clear-cache` with the store's UUID, or `php artisan tenant:cache-clear <uuid>` (api).
- the back office can also clear mw's `front_store_<uuid>:*` keys in mw's Redis (`api/app/Http/Controllers/Admin/StoreFlagsController.php:163-202`).

> Locally the per-domain step is skipped for `localhost` / `127.0.0.1` (`mw/bootstrap/app.php`), so `CACHE_PREFIX` does
> **not** follow `VITE_STORE`. After switching `VITE_STORE` to another store, clear mw's cache (or change `CACHE_PREFIX`
> too) and restart Vite, or the site keeps showing the previous store for up to an hour. The browser code also reads
> `VITE_STORE` at build time (`resources/js/services/api.js`), so each change needs a Vite restart or a rebuild.

> Watch out: `mw`'s `store_data` cache also stores a **failed** lookup. If MySQL or the API was down, the store's header
> stays empty for up to an hour until the cache is cleared.

---

## 11. Background work: queues, imports and syncs

Everything that runs outside a web request must also pick a store first.

- **Per-store commands** extend `api/app/Console/Commands/BaseTenantCommand.php`: take an optional `{storeUuid}`, otherwise
  loop over `tenants:all`; for each, reconnect via `setConnection()` and run. Examples: `tenant:migrate`,
  `tenant:cache-clear`, `tenant:schedule-work`, `app:sync-pim-*`, `import:*`, `foa:*`.
- **Queues**: `app:multi-db-queue-work {storeUuid?} --priority=` (`api/app/Console/Commands/MultiDbQueueWork.php`) takes a
  lock per store and runs `queue:work` with `REDIS_PREFIX=store_<uuid>_`. Each job also carries `storeUuid` and calls
  `setConnection()` itself (`ImportProductJob`, `TenantSetupJob`, ...).
- **Catalog pipeline (furniture)**, all inside one store's database:
  ```
  vendor feeds (Ashley, Coaster, FOA ...) ──import:* / foa:*──> pim_* tables (store's PIM copy)
       ──app:sync-pim-brands / -categories / -attributes / -products──> vendors, brands, categories, products
       ──app:update-product-price-from-pim──> prices         (admin can trigger syncs: /admin/*-sync)
  ```
- **Scheduling**: no active `Schedule::` entries in `api`; the cron / supervisor lines that call these commands live on
  the server, not in the repos.
- **Bot RAG ingest** (`bot`): `python rag/ingest_store.py <uuid>` or `--all` copies one store's FAQs, policy pages and
  product descriptions into the shared RAG table, tagged with the uuid.

---

## 12. The life of a store: from creation to live

A new store is mostly **data**, not code. It starts in the onboarding portal and ends as a tenants row, a database and a
CDN folder used by the shared apps.

### 12.1 The merchant signs up (`onboard`)

`onboard` is its own Laravel app with its own database (merchants, `stores`, `store_domains`, `store_modules`,
`store_features`, `store_custom_fields`, `transactions`, plans). Its signup wizard (`onboard/routes/web.php:58-110`,
`onboard/app/Http/Controllers/Site/SiteController.php`):

| Step | Route | What is saved |
|---|---|---|
| Register / log in (OTP) | `Auth::routes()`, `/send-otp`, `/verify-otp` | `users` (the merchant) |
| "Who is the site for?", "How do you want to start?" | `/site_for_whom`, `/way_to_get_started` | answers kept in session |
| Store setup | `POST /sitesetup` → `website_setup_action` (`:206-306`) | `stores` row (name, business email, store type), default + chosen **modules** and **features**, custom fields (answers above, "selling online") |
| Domain | `POST /domain_setup` (`:155-187`) | `store_domains` row: a demo subdomain `<name>.b3c2.com` (`DomainController::createDemo`) or the merchant's own domain; `domain_status = DOMAIN_ACTIVE` |
| Plan + payment | `/subscription_plan`, `POST /subscription` → `checkout` (`:395-480`) | `transactions` row (PENDING), Stripe Checkout with line items (plan + paid modules/features) |
| Payment result | `/payment/success`, `/payment/cancel` (`onboard/app/Http/Controllers/Payment/PaymentController.php`) | transaction PAID/FAILED, store `payment_status` COMPLETED/UNPAID |
| Dashboard | `/dashboard`, `/store` | the merchant's stores; "open admin" uses SSO (section 7) |

Platform staff use `onboard/master/*` (`:114-157`) to manage store types, modules, features, plans, questions and the list
of all stores, with a setup-progress column built from the store's stage fields
(`db_status`, `domain_status`, `ssl_status`, `deployment_status`, `payment_status`, `requirement_status`;
`onboard/app/Repositories/AdminStorelistsRepository.php:66-73`).

### 12.2 Provisioning: the step no repository contains

Between "paid" in `onboard` and a working store, someone has to create the platform side. **None of the four repositories
(including every `onboard` branch) contains this code**:

```
 ?  provisioning (outside these repos)            insert api_master_db.tenants row: uuid, db {...}, cdn_folder,
                                                   env (mw settings: STORE_ID, BUCKET_FOLDER, APP_NAME, ...),
                                                   front_url / demo_url
                                                   create the MySQL database + user, the CDN folder
                                                   status 1 → 2 (CDN folder) → 3 (DB created)
```

What the code shows around that gap:
- `onboard`'s "sync store" button (`onboard/app/Http/Controllers/Store/StorelistsController.php:87-138`) builds a payload
  (store uuid, name, email, selected modules/features, domain, all modules/features) but posts it to **onboard's own**
  `POST /api/storesetup`, whose controller only validates and echoes it back (`onboard/app/Http/Controllers/Api/StoreSetupController.php`).
  Nothing is sent to `api`. This looks like a placeholder for the real hand-off.
- `api` expects to report back to `{ONBOARD_API_URL}/stores/migrate/callback` (`api/app/Jobs/TenantSetupJob.php:227-250`),
  but `onboard` has no such route yet.
- The stage fields in `onboard` (`db_status`, `ssl_status`, `deployment_status`) and the `tenants.status` codes 1-8 in
  `api` describe the same journey, but nothing in the code links them.

### 12.3 The store database is built (`api`)

```
 2  POST api/admin/tenant/setup  (Store-UUID)      TenantSetupJob on the "high" queue:
                                                     tenant:migrate <uuid>  → all tables in the new DB
                                                     db:seed                → defaults (below)
                                                     wipe test data, create the owner admin user + role,
                                                     set store name/email, or copy settings from a source store
                                                     POST {ONBOARD_API_URL}/stores/migrate/callback
 3  status 4 (demo)                                site served on demo_url only; owner fills in logo, pages,
                                                   menus, imports/syncs the catalog in the back office
 4  DNS for the live domain, status 5 → 6 (live)   site served on front_url
 5  assistant (optional)                           bot: stores/<uuid>.json, rag/ingest_store.py <uuid>,
                                                   Ringg: add the domain + uuid to the agent's allowed lists
 6  status 7 (terminated)                          mw shows "Store Terminated"
```

- **Seeded defaults** (`api/database/seeders/DatabaseSeeder.php:18-43`): languages, admin user, store profile, layout,
  menu types, CMS pages, order statuses, payment modules, tax, shipping methods/options, countries/states/cities,
  currencies, finance modules, vendors, widget areas, footer widgets, modules, and the furniture PIM vendors/categories.
- **Code is never copied per store.** A new feature reaches every store with one deploy; a new table reaches every store
  database with `php artisan tenant:migrate` (section 13).
- Nothing in `api` inserts the `tenants` row itself (see 12.2). `ONBOARD_API_URL` (`api/config/services.php:43-45`) is
  only used for the callback.

### 12.4 Store IDs in the two worlds

- `onboard` gives each store a **standard UUID with dashes** (`Str::uuid()`, 36 characters;
  `onboard/app/Models/Store.php:82-90`).
- The platform's Store-UUID is **32 characters without dashes** (South Jackson: `56695974416925887669406417382718`),
  and SSO sends `onboard`'s `stores.uuid` as `store_uuid` / `Store-UUID` (section 7).

So either provisioning reuses `onboard`'s uuid as the tenants uuid (then new stores will have dashed IDs; the bot accepts
them, `bot/bot/store_config.py` `STORE_ID_RE`), or existing stores were created another way and their IDs do not match
`onboard`. Worth confirming before relying on SSO for older stores.

---

## 13. Deploying the shared code

| Repo | Pipeline | What the deploy does |
|---|---|---|
| `mw` | `mw/bitbucket-pipelines.yml` → `scripts/deploy.sh` over SSH | `git pull origin development`, `composer install`, `npm install`, **one** `npm run build` for every store |
| `api` | `api/bitbucket-pipelines.yml` → `scripts/deploy.sh` | `git pull origin development`, **`php artisan tenant:migrate`** (runs new migrations on every store database), `optimize:clear` |
| `bot` | `bot/deploy/README.md` (systemd, one worker) | copy code, `pip install -r requirements.txt`, restart; store settings in `BOT_STORE_CONFIG_DIR` |

Rules that follow from the shared design:
- A migration must be safe to run on **every** store database.
- Never run `php artisan config:cache` on `mw`: config is rebuilt per request from the store's env, a cached config would
  freeze one store's settings for all domains.
- Per-store differences belong in data (`tenants.env`, the store's `stores` row, settings files), never in code branches.

---

## 14. Running it locally

Locally there is one store at a time, chosen by the plain `.env` files (mw skips the domain lookup for `localhost`).

| Piece | Port | Store comes from |
|---|---|---|
| MySQL **(Laragon, MySQL 8.4, data in `C:\laragon\data\mysql-8.4`)** | 3306 | — holds `api_master_db`, `mw`, the store database |
| `api` | 8001 | `Store-UUID` header; tenants row in the local `api_master_db` |
| `mw` | 8000 | `mw/.env`: `STORE_ID`, `BUCKET_FOLDER=southjacksonfurniture`, `API_URL=http://127.0.0.1:8001/` |
| `bot` | 8100 | `bot/.env`: `BOT_STORE_UUID` or `BOT_STORE_CONFIG_DIR=stores` |

Checklist when the local store "doesn't show" (header without logo / store name, chat says "Store"):
1. **Is the right MySQL running?** Start it from Laragon ("Start All"). The separate `MySQL80` Windows service (8.0) has
   none of the store databases; if it grabs port 3306 the API gets `Access denied for user 'apiuser'`. Keep it on Manual.
2. **Does the API return the store?**
   `curl -H "Store-UUID: 56695974416925887669406417382718" http://127.0.0.1:8001/stores` must say `"success":true`.
3. **Clear mw's cache** (it keeps a failed lookup for an hour):
   `C:\laragon\bin\php\php-8.3.37-Win32-vs16-x64\php.exe artisan cache:clear` in `mw`.
4. **Logo only missing?** Check `BUCKET_FOLDER` in `mw/.env` matches the store's CDN folder.

---

## 15. Risks and open questions found while tracing

Found while reading the code for this document; none were tested in a running system. Worth a review by the owners of
`api` / `mw`.

**Security**
- `POST /admin/tenant/setup` has the store middleware but no `adminPermission` / `refreshToken`, so it appears to be
  reachable without an admin login (`api/routes/api.php:292`).
- `GET /clear-cache` has no auth and, without a store UUID, flushes the whole Redis cache database (`api/app/Http/Controllers/Front/CacheController.php:13-40`).
- Hardcoded fallback secrets: `JWT_SHARED_SECRET` fallback in `api/app/Http/Controllers/Admin/AuthController.php:116,249`
  and an OpenAI key fallback in `api/config/services.php:38`. Remove and rotate.
- Admin JWTs carry no store claim. If stores share `JWT_SECRET` and user IDs overlap, a token from one store may be
  accepted by another. Needs a check.
- `/user` (`api/routes/api.php:137`) contains a `dd()`; `/test-s3` and `/cache-test` are test routes left public.

**Correctness**
- `SetStoreConnection` catches only `RuntimeException`; an unknown UUID throws a plain `Exception` → likely a 500 instead
  of a clean 4xx (`api/app/Http/Middleware/SetStoreConnection.php:50`).
- `tenant:<uuid>` is cached 24 h and nothing clears it: a changed tenant row (new DB host, password, cdn_folder) can stay
  stale for a day.
- `mw` caches a failed `/stores` lookup for an hour (`mw/app/Helpers/StoreHelper.php:15-36`); it should not cache `[]`.
- `import.meta.env.VITE_STORE` is baked into the single JS build (`mw/resources/js/services/api.js:4-16`), so the
  browser bundle carries the build machine's store id; browser-side calls that rely on it may hit the wrong store.
  `import.meta.env.BUCKET_FOLDER` / `API_URL` (no `VITE_` prefix) are undefined in the browser.
- `TenantSetupJob` skips migrate/seed when a source store is given, but the table copy that should replace it is
  commented out (`api/app/Jobs/TenantSetupJob.php:41,84-111`).
- `api/app/Http/Controllers/Front/TaxController.php:298` uses `DB::connection('mysql_read')` (should be `mysql::read`).
- `mw` logout passes the token as `$headers[0]`, so the bearer is probably not sent (`mw/app/Http/Controllers/AuthController.php:105-120`).
- `bot/stores/athensfurnituremart.json` is named by domain, but the bot looks settings up by **Store-UUID**; it needs to
  be renamed to Athens' UUID to take effect.

**Onboarding portal (`onboard`)**
- The hand-off to the platform is not built: "sync store" posts to `onboard`'s own `/api/storesetup`, which does nothing
  (12.2); `api`'s callback route `/stores/migrate/callback` does not exist in `onboard`.
- The demo subdomain is generated but its uniqueness check and save are commented out
  (`onboard/app/Http/Controllers/DomainController.php` `createDemo`); two merchants with the same name get the same
  `<name>.b3c2.com`. `domain_setup_action` then creates it in `store_domains`, where `domain` is unique, so the second one fails.
- Payment is confirmed only by the browser returning to `/payment/success` (no Stripe webhook), and that action still has
  a `dump($status)` for non-succeeded payments (`onboard/app/Http/Controllers/Payment/PaymentController.php`). A shopper
  who closes the tab after paying leaves the transaction PENDING.
- Store ID formats differ between `onboard` (dashed UUID) and existing platform stores (12.4).
- `syncStore` logs the full payload with `Log::error` on every call (`StorelistsController.php:103`).

**Unknown from the code**
- The provisioning step that creates tenants rows, databases and CDN folders (12.2) is not in any of the four repos.
- How production routes many domains to the one `mw` server (nginx / load balancer) and which cache driver it uses.
- Cron / supervisor entries for queue workers and `tenant:schedule-work`.

---

## 16. Code map

| Concern | mw | api | bot |
|---|---|---|---|
| Domain / header → store | `bootstrap/app.php` | `app/Http/Middleware/SetStoreConnection.php`, `app/Services/DynamicConnectionService.php` | `bot/server.py`, `bot/stores.py`, `bot/store_config.py` |
| Store registry | — | `app/Models/Tenant.php`, `app/Http/Controllers/Admin/TenantController.php` | `stores/<uuid>.json` |
| Calling the next layer | `app/Services/ApiService.php`, `AdminApiService.php` | — | `bot/api_client.py` |
| Store identity / look | `app/Helpers/StoreHelper.php`, `app/Http/Middleware/HandleInertiaRequests.php`, `resources/js/stores/storeInfo.js` | `app/Http/Controllers/Front/StoreController.php` | `bot/tools/get_store_info.py` |
| Database connections | — | `config/database.php` (`mysql`, `master_db`, `mysql_tires`) | `rag/` (Neon Postgres) |
| Mail per store | — | `app/Services/DynamicMailConfigService.php` | — |
| Images / CDN | `Header.vue`, `CartSidebar.vue` and other components | `app/Http/Controllers/Admin/ImageUploadController.php`, `app/Jobs/ProcessAndUploadImageJob.php` | `bot/api_client.py` |
| Per-store jobs | — | `app/Console/Commands/BaseTenantCommand.php`, `MultiDbQueueWork.php` | `rag/ingest_store.py` |
| New store setup | — | `app/Http/Controllers/Admin/TenantMigrateController.php`, `app/Jobs/TenantSetupJob.php`, `database/seeders/DatabaseSeeder.php` | `deploy/README.md` |
| Caches | `app/Console/Commands/DomainCacheClear.php`, `app/Helpers/StoreHelper.php` | `app/Http/Controllers/Front/CacheController.php`, `docs/CACHING_GUIDE.md` | `bot/stores.py` |
| Chat | `app/Http/Controllers/ChatController.php`, `resources/js/index/components/ChatWidget.vue` | — | [how-it-works.md](how-it-works.md) |

**onboard** (`Documents/onboard`):

| Concern | Files |
|---|---|
| Signup wizard | `routes/web.php:58-110`, `app/Http/Controllers/Site/SiteController.php`, `app/Http/Requests/StoreSetupRequest.php` |
| Store record | `app/Models/Store.php` (statuses, uuid), `database/migrations/2025_02_08_000002_create_store_table.php`, `..._store_domains.php` |
| Modules / features / plans | `app/Repositories/StoreModuleRepository.php`, `StoreFeatureRepository.php`, `app/Http/Controllers/Admin/SubscriptionPlanController.php` |
| Payment | `app/Http/Controllers/Payment/PaymentController.php`, `app/Services/StripePaymentService.php` |
| Domains | `app/Http/Controllers/DomainController.php` |
| Hand-off (placeholder) | `app/Http/Controllers/Store/StorelistsController.php` `syncStore`, `app/Http/Controllers/Api/StoreSetupController.php` |
| SSO into a store's admin | `app/Http/Controllers/Auth/SsoLoginController.php`, `app/Services/SsoService.php` |
| Platform staff back office | `routes/web.php:114-157` (`/master/*`), `app/Http/Controllers/Admin/*` |
