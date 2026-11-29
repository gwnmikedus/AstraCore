# AstraCore

One EVE Online login, one profile, several tools ("modules"). v1 ships one module, **AstraCore PI**: it plans
Planetary Interaction for **all your characters across several systems** at once, weighs ISK against your time,
and runs it day to day from **Operate**.

Source and contributions: [gwnmikedus/AstraCore](https://github.com/gwnmikedus/AstraCore).
Report bugs or suggest improvements through [GitHub Issues](https://github.com/gwnmikedus/AstraCore/issues/new/choose).
Read [CONTRIBUTING.md](CONTRIBUTING.md) for setup and pull requests, [SECURITY.md](SECURITY.md) for private vulnerability reports,
and [docs/releases.md](docs/releases.md) for versions, releases, merging and deployment.
The [pilot beta protocol](docs/pilot-beta.md) collects readiness evidence and includes a privacy-safe session template.

The original software is **source available under PolyForm Noncommercial 1.0.0**. Noncommercial use, modification
and distribution are permitted subject to [LICENSE](LICENSE) and [NOTICE](NOTICE); commercial rights are not granted.
This is not an OSI-approved open-source license. EVE materials and other third-party assets retain their own terms
listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

The public `/roadmap`, `/project` and `/releases` pages are available without signing in.
Signed-in users can preview and submit ideas or bugs at `/feedback`. Public GitHub issue status
is synchronized without credentials; publishing platform reports requires an Issues read/write
GitHub App installed on this repository, configured using the fields in `docs/env.example`.
Polling defaults to five minutes. A signed Issues webhook is optional; leave it inactive until
its shared secret is configured. Reports remain private and withdrawable while queued.

Signed-in pages also have a **Feedback** button for quick notes (confusing / idea / bug, one line, optional
"point at it"), plus a one-tap "Was this clear?" on the plan result and Operate. Quick notes are private: they are
stored with a small, cleaned context (page path without IDs, plan step, screen size, theme, version; the pilot's own
character, corporation and alliance names are replaced) and never sent to GitHub. Administrators read and archive
them under *Quick notes* on `/community/admin`. *Promote to issue* opens the normal `/feedback` form prefilled with
the note text only, so the administrator rewrites, previews and confirms it and it is published as them; the pilot's
context never becomes public. That is safer than publishing a pilot's private note as-is.

The site runs on a Mac and is published at `https://astracore.hoppyhome.nl` through a Cloudflare Tunnel, only
while that Mac runs it. Anyone with the URL can reach it (production can be limited to an invite list, switchable on `/admin`), so profiles are
fully separated, sessions are server-side, and EVE tokens are encrypted at rest.

## Quick start (fresh clone, local mode)

```bash
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -e ".[test]"
cp docs/env.example .env.local           # then fill in your own values, see "Env files"
chmod 600 .env.local
./astracore start                        # http://localhost:8765
```

Open <http://localhost:8765>, log in with EVE, and follow the onboarding. `./astracore stop` stops it.
Running in the foreground for development works too: `.venv/bin/python -m astracore`
(`ASTRACORE_RELOAD=1` reloads on code changes).

## Two modes

| | local (`./astracore start`) | production (`./astracore start --prod`) |
|---|---|---|
| Env file / data folder | `.env.local` / `data/local/` | `.env.production` / `data/production/` |
| URL, EVE callback | `http://localhost:8765/auth/callback` | `https://astracore.hoppyhome.nl/auth/callback` |
| EVE application | "Astracore (dev)" | "AstraCore" |
| Cloudflare tunnel | not started | started (and stopped first on `stop`) |
| Secure cookies, HSTS | off | on |
| `/docs`, debug tracebacks | on | off (branded error pages, errors in `data/logs/`) |
| Invite list | off | on (unless opened to every pilot on `/admin`) |
| "LOCAL" badge in the header | yes | no |

Each mode has its own EVE application and database because EVE refresh tokens only work with the
application that issued them. Production refuses to start if its secrets are missing.

## Env files

Never commit them (`.env*` is gitignored) and keep them `chmod 600`. Keys (see `docs/env.example`):

| Key | What |
|---|---|
| `ASTRACORE_MODE` | `local` or `production` (the start script sets it too) |
| `ASTRACORE_PUBLIC_URL` | `http://localhost:8765` or `https://astracore.hoppyhome.nl` |
| `ASTRACORE_PORT`, `ASTRACORE_DATA` | `8765`, `data/local` or `data/production` |
| `EVE_CLIENT_ID`, `EVE_CLIENT_SECRET`, `EVE_CALLBACK_URL` | from developers.eveonline.com (one application per mode) |
| `ASTRACORE_TOKEN_KEY` | Fernet key that encrypts EVE tokens. **Back it up**: lose it and everyone has to log in again. Generated (with a loud warning) in local mode if missing. To rotate it, list `new,old`: the first key encrypts, a restart re-encrypts every stored login with it, then drop the old key. |
| `ASTRACORE_SESSION_SECRET` | keys the stored session ids and signed messages |
| `ASTRACORE_ADMIN_CHARACTER_IDS` | characters whose profile is the admin (admin page, invite list) |
| `ASTRACORE_COURIERS` | courier providers to plan with, e.g. `humpback,voc` (empty = provider defaults; see Selling) |
| `ASTRACORE_BUYBACKS` | built-in buybacks to offer, e.g. `voc` (empty = each buyback's default; a pilot's own buyback is always offered) |
| `ASTRACORE_HOME_REGIONS` | regions whose market counts as the home (local) market, e.g. `Paragon Soul,Esoteria` (the default); `Name:region_id` for others |
| `ASTRACORE_ALLOWED_CHARACTERS` / `_CORPS` / `_ALLIANCES` | invite list (production); more can be added on `/admin` without a restart |
| `ASTRACORE_SOLVE_CONCURRENCY` | plans solved at the same time (default: half the CPU cores, at least 2 and at most 4) |
| `CLOUDFLARE_TUNNEL_TOKEN` | production only; from the Cloudflare dashboard. Never printed or logged. |

Generate keys with `.venv/bin/python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
and `python3 -c "import secrets; print(secrets.token_hex(32))"`.

## EVE applications

On <https://developers.eveonline.com> create one application per mode with the callback URLs above and
**every scope any bundle can request** (see `/what-we-read`; the current list: the eight `pi.required` scopes plus
`esi-planets.read_customs_offices.v1` and `esi-ui.write_waypoint.v1`). Sign-in itself asks for nothing extra:
it requests only the required bundle of the enabled modules; optional bundles are opt-in per character on the profile page.

## On / off

```bash
./astracore deploy [commit]   # pin production to a commit on origin/main (default: its tip) and restart; see docs/releases.md
./astracore rollback          # back to the previously deployed commit
./astracore start --prod      # start the pinned build: backup + migrations, app on 127.0.0.1:8765, then the tunnel
./astracore stop              # tunnel first (visitors get Cloudflare's offline page), then the app
./astracore status
./astracore logs
```

Without a terminal:

- **AstraCore Control.app** (repo root): the hoster's control room, a native Mac app with a menu-bar status item.
  - *Production*: online/offline and public health, the running build, merged commits not deployed yet,
    **Deploy** / **Roll back** / Restart / Take offline / Start, deploy history, and local test mode.
  - *Pull requests*: checks and mergeability, **Update branch**, **Squash and merge** with a Conventional title
    (and optionally deploy right after).
  - *Issues*: status and type labels per [docs/releases.md](docs/releases.md#issue-labels), issues that break the
    scheme, close as completed / not planned, reopen.
  - *Release*: the minor-release steps (tag, GitHub Release, deploy) and the pilot-facing notes
    merged since the last release, ready for the next release pull request.
  - *Logs & backups*: the app, tunnel and deploy logs, and the database backups.

  Every action asks before it changes something and shows the command output as it runs; it drives `./astracore`,
  `git` and `gh` (logged in as the maintainer) in this checkout. Build it per Mac with `ops/app/build.sh` (needs the
  Command Line Tools, not Xcode; also after a fresh clone or a pull that changes `ops/app/`); it isn't in git.
  Drag it to the Dock if you like; it keeps working as long as the repo stays where it was built.
- **Launchers/** folder: one double-clickable `.command` per action: `Start Astracore (local test)`,
  `Start Astracore (production)`, `Stop Astracore`, `Astracore status`, `Astracore logs`. The start ones open the site.

Only one mode runs at a time (both use port 8765): stop one before starting the other. Every start makes a
SQLite backup in `data/backups/<mode>/` (the newest 14 are kept) and runs pending migrations. See
[backup and recovery preparation](docs/continuity.md) for manual encrypted exports and isolated restore drills.
PID files live in
`data/run/`, logs in `data/logs/`.

Start at login (optional, off by default): see `ops/launchd/nl.hoppyhome.astracore.plist.template`.

## Cloudflare Tunnel

The tunnel `astracore` is **dashboard-managed**: the public hostname `astracore.hoppyhome.nl → http://127.0.0.1:8765`
and its DNS record live in the Cloudflare dashboard (Zero Trust → Networks → Tunnels). There is no `config.yml` on the Mac.
It is separate from the `yams` tunnel; leave that one alone.

On a new Mac: put `cloudflared` in `bin/` (or on the PATH) and copy the tunnel token from the dashboard
(Tunnels → astracore → install command) into `.env.production` as `CLOUDFLARE_TUNNEL_TOKEN`. The start script runs
`cloudflared tunnel run` as a child process with the token in its environment. Don't use `cloudflared service install`:
that starts it at boot and breaks the on/off switch.

## Layout

```
astracore                 the on/off script
src/astracore/
  core/        auth (EVE SSO), sessions + CSRF, accounts (move/merge/reset), registry, pages, solve gate, formatting, icons
  esi/         ESI client (shared rate/error budget), SSO tokens (JWT validated against EVE's JWKS), character sync
  modules/pi/  AstracorePI: planner/, intel/, static_data/, routes, store (per-profile data), templates
  templates/   layout, home, dashboard, profile, onboarding, privacy, what we read, admin, errors
  static/      css (astracore.css, the brand stylesheet), fonts (Barlow, IBM Plex Mono), js (fmt, icons, astracore), img, icons (Lucide)
tests/
```

Adding a module: build `src/astracore/modules/<id>/`, call `registry.register(Module(...))` with its bundles,
nav, dashboard tile and reset hooks, and include its router in `app.py`. Home cards, the dashboard, the module
switcher, "What we read", sign-in scopes and resets pick it up from the registry.

## AstracorePI

1. **Log in** with your characters (profile page). Skills, slots, colonies, hangars, contracts, orders and wallet are read from ESI.
2. **Area**: your alliance's sov space and where you already have colonies, grouped by region/constellation; plus the drop-off.
3. **Plan**: one question per screen (goal, logins, area, products, planets, teamwork, selling, batches). Every answer card
   is planned live; the suggestion is the best ISK once extra work is weighed the way your goal asks (a fixed ISK per extra hour per goal).
   The result has per-character build lists, routes, a templates zip and "How you get paid". Plans are saved per
   profile; one is the **active plan**. **Advanced** (`/pi/plan?view=advanced`) has every option on one screen.
4. **Operate**: an upkeep schedule per colony (extractor restarts, factory restocks and collections derived from its
   launchpad/storage space, market shipments on their own cycle, measured output vs. the plan and data freshness),
   products waiting on launchpads, factories low on inputs, one "Consolidate & sell" card for everything in hangars, courier contracts and sell orders in progress, and the ISK that came in vs. the active plan.

Only [DalShooth/EVE_PI_Templates](https://github.com/DalShooth/EVE_PI_Templates) templates are suggested
(`Miner - 00/LS - <P1>`, `Factory - <product>`); each template's CPU/PG is checked against every character's
Command Center Upgrades (nullsec miners CCU 4, lowsec miners 5, factories 2–3).

### Selling: couriers

- Courier providers live in `modules/pi/static_data/carrier.py` (`PROVIDERS`): name, corporation, site, an optional
  live tariff source with its parser, fallback routes and whether it's active by default.
  Plans use every active provider and, per route, the cheapest. Contracts of every known provider count on Operate.
- **Humpback Whale Logistic** (Dracarys.) is active: routes read at most daily from the Dracarys courier calculator,
  Jita daily, Amarr weekly, 5M minimum. Courier fee = max(min fee, m³ × rate + collateral × col%). No buyback.
- **Red Frog Freight**, **Black Frog Logistics** and **PushX** (#429) are public services that pick up wherever they
  serve: AstraCore asks their public calculators for the price from the drop-off to Jita and Amarr at most once a day
  per route (`carrier.refresh_quotes`) and keeps dated, hand-recorded routes for when they don't answer. They are
  priced by jumps, volume and collateral tiers (`tiers`, `max_collateral`); a shipment above a contract limit is split.
- **VOC Hauling** stopped in November 2026 and is inactive. Switch providers without a code change with
  `ASTRACORE_COURIERS=humpback,voc` (comma-separated ids; empty = each provider's default).
- Pilots can add their own courier rates for their profile (#428, Selling → Fine-tune or Plan assumptions).
- **Buybacks** are their own list (`modules/pi/static_data/buyback.py`, #430): built-in public buybacks (VOC's, inactive;
  `ASTRACORE_BUYBACKS=voc`) and the alliance or corp buyback a pilot enters for their profile at the Selling step or in
  Plan assumptions (name, station or system, % of Jita buy for P1 and P2–P4, refused tiers, contract-to, link). Its terms
  are live like taxes, so saved plans and Operate use today's buyback. The trip to a buyback in another system isn't priced.
- The **home market** is the region-wide order books of the home regions (`static_data/markets.py`, `ASTRACORE_HOME_REGIONS`, default Paragon Soul + Esoteria). A drop-off in a home region can sell into and buy from it without a courier; when the alliance moves, change the setting.
- Batches whose courier fee would be eaten by the minimum fee fall back to another channel or are marked "hold".
- `/couriers` lists every provider and the tariff in use. Add a provider only with its consent and credit it
  (docs/third-party.md).

### Model notes

- Planet richness isn't in ESI: it's estimated from security. Set it per planet on the Area page after scanning in game.
  Once 2+ of your colonies extract, richness is measured from your extractors (manual values still win).
- P0/hour/head is 1000 at richness 1.0 on a 3-day program until your characters have extractors; then it is calibrated
  with EVE's official extraction formula (<https://developers.eveonline.com/docs/guides/pi/>: bar width + decay).
  While it's an estimate, the plan's headline says so and, on request, shows the ISK at 0.5× and 2× the yield.
- Sales tax and broker fee come from the selling character's skills and standings. Customs tax is read from ESI for
  characters with the optional customs bundle switched on (needs a Director of the owning corp), otherwise the Settings value.
- A 2nd/3rd colony on the same resource on one planet counts at 70% / 49% yield (Settings).
- The engine solves a pooled integer program over (planet, template) pairs (PuLP/CBC). At most
  `ASTRACORE_SOLVE_CONCURRENCY` solves run at once; one request per profile; results are cached and a solve
  two requests need is shared. The guided setup streams each answer card as soon as it is planned, shows the
  pilot's place in the queue when the planner is busy, and plans the next question's cards in the background
  while the pilot reads (only in a free slot nobody waits for). `scripts/bench_guided_setup.py` measures it.

## Tests

```bash
.venv/bin/python -m pytest -q tests
node --test tests/test_*.cjs             # shared browser controls and request recovery
```

They never touch `data/` or the real env files. Covered: profile isolation, every login flow, scope bundles,
opt-in/opt-out, revocation on remove/reset, owner-hash changes, CSRF, cookie flags, JWT validation, the invite gate,
migration from an MVP database, the solve gate, and the planner.

## Access

Production lets in: admin characters (`ASTRACORE_ADMIN_CHARACTER_IDS`, always), everyone in the corporations and alliances
listed in `ASTRACORE_ALLOWED_CORPS` / `_ALLIANCES` (`.env.production`), and whoever the admin invites on
`/admin` (characters, corporations or alliances; no restart needed). Characters already in a profile can always sign
in again; to take someone's access away, remove their profile under **People** on `/admin` (this revokes their EVE
logins) and take them off the invite list.

To let every EVE pilot in for a while, press **Open to every EVE pilot** under **Who can log in** on `/admin`; the
invite list is kept and applies again once you make it invite-only.

## Static files and caching

Every static URL the app renders carries a content hash (`/static/img/logo.svg?v=3f9a1c2b7d`, see
`core/assets.py`). Change a file and its URL changes, so browsers, phones and Cloudflare fetch the new one immediately.

- In templates, always write `{{ asset('img/x.svg') }}`, never a bare `/static/...` path. Module icons: `{{ asset(m.icon) }}`.
- In CSS, use relative `url(../fonts/x.woff2)`: the stylesheet is served with those rewritten to versioned URLs.
- Replaced an EVE image? Run `.venv/bin/python -m astracore.core.eveimg` to regenerate `static/js/eve-images.js`
  (a test fails if you forget).
- Headers: versioned files `public, max-age=31536000, immutable`; unversioned or stale-version files `no-cache`;
  pages and API `private, no-cache`; `/favicon.ico` and `/apple-touch-icon.png` `no-cache`.
- Templates and static files are read from disk on every request. Production reads them from its pinned checkout,
  so nothing goes live until `./astracore deploy`.

## Brand

The brand (tokens, type, logos, voice) lives in [`docs/brand/`](docs/brand/README.md) and the AstraCore design system
artifact it links to. `static/css/astracore.css` implements it; templates never use colour literals.

## EVE images

`src/astracore/static/img/eve/` holds a curated subset of `assets for possible usage/` (from the EVE Image Server, see its
`manifest.json`): PI commodity and planet icons, a few PI structure icons, the Dutch Legions logo and PI
ship renders. `core/eveimg.py` looks them up by name or type id (`eve_img()`, `planet_img()`, `logo_img()` in templates;
`AC.eveImg()` etc. in the browser, generated with `python -m astracore.core.eveimg`). Anything not bundled loads live from
images.evetech.net.

## Credits

AstraCore began with CosmicCarrot and welcomes contributions from fellow capsuleers. The introduction and
`/credits#contributors` showcase public GitHub contributor profiles; `/credits#creator` preserves the origin story.
The background community worker refreshes the contributor list hourly without credentials, follows pagination,
and keeps the last complete snapshot in the shared SQLite cache if GitHub is unavailable. Page loads do not
call GitHub. GitHub's own contributor data may take a few hours to update; the showcase links to its full list.
Bot accounts and anonymous commit identities are not displayed. Contributors may opt in to public EVE
character credits through `src/astracore/contributor_identities.json`; compact circular EVE and GitHub
portraits identify the same contributor together. Links use GitHub's numeric account ID, are applied to
cached snapshots without a network request, and never read private AstraCore profiles. The directory is
packaged with the application; see CONTRIBUTING.md for verification and updates.
Bug reports, testing and ideas are acknowledged
alongside the source contributors, with a link to the public discussion.

Astracore © 2026 is its own fan-made product; `/credits` thanks everything it builds on: ESI, EVE SSO and the Image Server
(Fenris Creations), DalShooth's templates, Fuzzwork's SDE, Humpback Whale Logistic, Red Frog Freight, Black Frog Logistics, PushX and VOC Hauling, Lucide, Barlow, IBM Plex Mono, FastAPI, PuLP/CBC and more.
EVE Online material is used under the EVE Developer License: © 2014 CCP hf. All rights reserved. "EVE", "EVE Online",
"CCP", and all related logos and images are trademarks or registered trademarks of CCP hf.
