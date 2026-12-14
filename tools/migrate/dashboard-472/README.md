# Dashboard 472 « Planification ML · User Throughput » on .119

Changes made on 2026-12-14 to bring the dashboard closer to the mockup
(claude.ai artifact « Planification ML · User Throughput »). Every step was approved one by one, with a map check
before and after (378/378 map requests in cache each time, identical).

The scripts run inside `sharpsight-superset-devkit-superset-devkit-1`
(`docker cp x.py <container>:/tmp/ && docker exec <container> python /tmp/x.py dry|apply`), except the two
`*_records.py` scripts, which run in `devkit-refresh` (they use its Redis URL). The `checks/` scripts run headless with
`docker compose run --rm -v /tmp/shot:/shot --entrypoint python devkit-discover /shot/<script>.py`, logged in as
devkit-refresh. They only open pages.

| Step | What it does | Backup on .119 (`~`) |
|---|---|---|
| 01 | Tiles 13657–13661 → Handlebars, French values formatted in T-SQL; table 13663 « Mois », latest first, « – »; bars 13670 largest at the bottom | `d472-before-tiles-20261214.json` |
| 02 | Tile titles 13 px (`[data-test="slice-header"]`, not `.chart-header`), card titles 18 px | `d472-css-before-titlefix-20261214.css` |
| 03 | Tile row widths 2/2/2/3/3, height 20 | `d472-position-before-layout-20261214.json` |
| 04 | Removes the 6 refresher records of the old tile/table queries | – |
| 05, 06 | Hides the filter bar (`[data-test="filter-bar"]`, defaults still apply), no scroll inside tiles, header sentence about Période removed | `d472-before-bar-20261214.json` |
| 07 | MD3: ⋮ 40 px, titles 16/24, tables without stripes, non-breaking « % », icon rail below 1200 px (page link later removed by 13) | `d472-before-ux-20261214.json` |
| 08 | Calendrier Maroc annotation layers on chart 13665 | `s13665-before-cal-20261214.json` |
| 09 | Short labels (notes to json_metadata), Ramadan and CAN layers, rail labels wrap | `d472-before-labels-20261214.json` |
| 10 | Removes the 3 older refresher records of 13665 | – |
| 11 | Calendar on/off: clean copy 13673 + nested tabs as an MD3 segmented button | `d472-before-toggle-20261214.json` |
| 12 | Fix of 11: drawer CSS scoped by `.dashboard-component-tabs` nesting | `d472-css-before-scopefix-20261214.css` |
| 13 | Removes the per-page link icon again (user request) | `d472-css-before-nolink-20261214.css` |

After 11–12 the cache was refreshed with `devkit_refresh.py --now 472` (17 PM5G queries, 0 failed).

`dashboard-472-snapshot.json` is the state after step 13 (export_snapshot.py): CSS, layout, filters, the 16 charts'
params and the 4 Calendrier Maroc layers (ids 1, 2, 3, 5; 48 dates).

## Calendrier Maroc

Stored as Superset native annotation layers (Paramètres › Couches d'annotations), no source table, 0 Oracle/CEM queries.
2025–2026 Islamic dates are the Ministry of Habous announcements, except Aïd al-Adha 2026 (27 May, one source);
2027 dates are estimates (±1 day) to correct when announced. Dates are cached inside the chart data: an edit shows
after the 07:00 run or `devkit_refresh.py --now 472`.

## Things learned (Superset 6.1)

- Card title: `[data-test="slice-header"] .header-title`; filter bar: `[data-test="dashboard-header-wrapper"] [data-test="filter-bar"]`.
- The top-level tabs are inside an `.ant-tabs-tabpane`; nested tabs are inside another `.dashboard-component-tabs`.
- Handlebars `formatNumber` only takes a locale; fixed decimals and French month names come from T-SQL `FORMAT`.
- Stacked series are always sorted (by name or by value).
- Annotation label = « layer name - title », then the description; only one layer per chart may have an empty name.
