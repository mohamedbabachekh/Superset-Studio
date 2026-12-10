-- KPIs Voix par Ville (J-1) : migration du rapport Power BI « KPIs Voix par Ville (J-1) »
-- Cartes, tableaux et alertes du J-1 : une ligne par ville et par KPI voix.
--   2G CSSR / DCR : « 2G_Card » (sbo_eniq.mut_2g_ville_all_daily_kpi) ; 2G Dispo site : « 2G_Dispo_Card » (tables *_dsm) ;
--   3G CSSR CS / Drop Call Speech : « 3G_Card » (sbo_eniq.mut_3g_ville_all_daily_kpi) ; nombre de sites : « Nbr_sites_2G »
--   et « Nbr_sites_3G » ; coordonnées : sapbi.BI_PARAM_CITY_LAT_LONG (« Params_city »). Requêtes d'origine reprises
--   telles quelles, fenêtre élargie à 2 jours pour comparer le J-1 à la veille.
-- J = dernier jour collecté du KPI, veille = J - 1. poids_trafic = trafic de la ville en % de la ville la plus chargée
-- (taille des bulles). Hors seuil : CSSR / Dispo < 99 %, DCR >= 1 %. Classes = seuils des cartes Power BI.
WITH k2 AS (
    SELECT
        tstamp,
        ville,
        vendor,
        cssr AS CSSR_Voix,
        dcr  AS DCR_Voix,
        trafic_voice
    FROM sbo_eniq.mut_2g_ville_all_daily_kpi
    WHERE tstamp BETWEEN TRUNC(SYSDATE) - 2
                     AND TRUNC(SYSDATE) - (1/24)
),
dp AS (
    SELECT TRUNC(tstamp) AS tstamp, ville, CAST(AVG(dispo_site) AS NUMBER(20,6)) AS dispo_site
    FROM (
        SELECT
          tab1.tstamp,
          tab3.ville,
          ROUND(
            100 * DECODE(
              (SUM(BTS_IN_SERV_DURATION) + SUM(BTS_OUT_OF_SERV_DURATION)),
              0, 0,
              (SUM(BTS_IN_SERV_DURATION)) / (SUM(BTS_IN_SERV_DURATION) + SUM(BTS_OUT_OF_SERV_DURATION))
            ), 2
          ) AS dispo_site
        FROM sbo_eniq.hua_2g_dispo_counters_dsm tab1
        JOIN sbo_eniq.dim_cell_2g tab3
          ON SUBSTR(tab1.site_name,1,8) = SUBSTR(tab3.cell_name,1,8)
        WHERE tab1.tstamp BETWEEN TRUNC(SYSDATE) - 2 AND TRUNC(SYSDATE) - (1/24)
          AND SUBSTR(tab1.site_name,1,8) NOT LIKE 'MOB%'
          AND tab3.ville NOT IN (
            SELECT DISTINCT ville
            FROM Sbo_eniq.MUT_2G_VILLE_DAILY_KPI
            WHERE tstamp BETWEEN TRUNC(SYSDATE) - 2 AND TRUNC(SYSDATE) - (1/24)
          )
        GROUP BY tab1.tstamp, tab3.ville

        UNION

        SELECT
          DATE_TIME AS tstamp,
          t2.ville,
          ROUND(
            100 * DECODE(
              SUM(TDWNSCAN),
              0, 0,
              ((SUM(TDWNSCAN) - SUM(TDWNACC)) / SUM(TDWNSCAN))
            ), 2
          ) AS Disponibilite
        FROM Sbo_eniq.ENIQ_2G_COUNTERS_DSM t1
        JOIN Sbo_eniq.DIM_CELL_ENIQ_2G t2
          ON t1.CELL_NAME = t2.CELL_NAME
        WHERE DATE_TIME BETWEEN TRUNC(SYSDATE) - 2 AND TRUNC(SYSDATE) - (1/24)
          AND (
              t2.ville NOT IN (
                SELECT DISTINCT ville
                FROM Sbo_eniq.MUT_2G_VILLE_DAILY_KPI
                WHERE tstamp BETWEEN TRUNC(SYSDATE) - 2 AND TRUNC(SYSDATE) - (1/24)
              )
              OR t2.ville = 'ElHoceima'
          )
          AND SUBSTR(t1.CELL_NAME,1,8) NOT LIKE 'MOB%'
        GROUP BY t2.ville, DATE_TIME

        UNION

        SELECT
          Eniq.tstamp,
          Eniq.ville,
          ROUND(
            100 * DECODE(
              (BTS_IN_SERV_DURATION + BTS_OUT_OF_SERV_DURATION + TDWNSCAN),
              0, 0,
              ((BTS_IN_SERV_DURATION) + (TDWNSCAN - TDWNACC)) /
              (BTS_IN_SERV_DURATION + BTS_OUT_OF_SERV_DURATION + TDWNSCAN)
            ), 2
          ) AS dispo_site
        FROM (
          SELECT
            tab1.tstamp,
            tab3.ville,
            SUM(BTS_IN_SERV_DURATION)       AS BTS_IN_SERV_DURATION,
            SUM(BTS_OUT_OF_SERV_DURATION)   AS BTS_OUT_OF_SERV_DURATION
          FROM sbo_eniq.hua_2g_dispo_counters_dsm tab1
          JOIN sbo_eniq.dim_cell_2g tab3
            ON SUBSTR(tab1.site_name,1,8) = SUBSTR(tab3.cell_name,1,8)
          WHERE tab1.tstamp BETWEEN TRUNC(SYSDATE) - 2 AND TRUNC(SYSDATE) - (1/24)
            AND SUBSTR(tab1.site_name,1,8) NOT LIKE 'MOB%'
          GROUP BY tab1.tstamp, tab3.ville
        ) Huawei,
        (
          SELECT
            DATE_TIME AS tstamp,
            t2.ville,
            SUM(TDWNSCAN) AS TDWNSCAN,
            SUM(TDWNACC)  AS TDWNACC
          FROM Sbo_eniq.ENIQ_2G_COUNTERS_DSM t1
          JOIN Sbo_eniq.DIM_CELL_ENIQ_2G t2
            ON t1.CELL_NAME = t2.CELL_NAME
          WHERE DATE_TIME BETWEEN TRUNC(SYSDATE) - 2 AND TRUNC(SYSDATE) - (1/24)
            AND SUBSTR(t1.CELL_NAME,1,8) NOT LIKE 'MOB%'
          GROUP BY t2.ville, DATE_TIME
        ) Eniq
        WHERE Eniq.tstamp = Huawei.tstamp
          AND Eniq.ville  = Huawei.ville
    )
    GROUP BY TRUNC(tstamp), ville
),
k3 AS (
    SELECT
      tstamp,
      villeid,
      vendor,
      "3G_CALL_SETUP_SUCC_RATE_CS",
      "3G_CALL_SETUP_SR_HSDPA_DATA",
      "3G_DROP_CALL_RATE_Speech",
      "3G_DROP_CALL_RATE_DATA_SERV",
      trafic_data_dl_gb,
      trafic_data_ul_gb,
      ROUND(trafic_data_dl_gb + trafic_data_ul_gb, 2) AS TRAFIC_DATA,
      hsdpa_avg_throughput_per_user,
      hsupa_avg_throughput_per_user,
      "3G_TRAFFIC_SPEECH_BH_ERL"
    FROM sbo_eniq.mut_3g_ville_all_daily_kpi
    WHERE tstamp BETWEEN TRUNC(SYSDATE) - 2
                     AND TRUNC(SYSDATE) - (1/24)
),
s2 AS (
    SELECT ville, MAX(nbr_site) AS nbr_site
    FROM (
        SELECT
          tstamp,
          ville,
          COUNT(DISTINCT SITE_HUA) AS nbr_site
        FROM (
          SELECT
            tab1.tstamp,
            tab2.ville,
            SUBSTR(tab1.cell_name,1,8) AS SITE_HUA
          FROM SBO_ENIQ.HUA_2G_PERF_COUNTERS_DSM tab1
          JOIN sbo_eniq.dim_cell_2G tab2
            ON tab1.cell_name = tab2.cell_name
          WHERE tab1.tstamp BETWEEN TRUNC(SYSDATE) - 1 AND TRUNC(SYSDATE) - (1/24)
            AND tab2.ville NOT IN (
              SELECT ville FROM sbo_eniq.mut_2G_ville_daily_kpi
            )
          GROUP BY tab1.tstamp, SUBSTR(tab1.cell_name,1,8), tab2.ville
        )
        GROUP BY tstamp, ville

        UNION

        /* Bloc 2 : ERICSSON seul */
        SELECT
          date_time,
          ville,
          COUNT(DISTINCT SITE_ERIC) AS nbr_site_eric
        FROM (
          SELECT
            t1.date_time,
            t2.ville,
            SUBSTR(t2.hua_cell_name,1,8) AS SITE_ERIC
          FROM SBO_ENIQ.ENIQ_2G_COUNTERS_DSM t1
          JOIN SBO_ENIQ.dim_cell_eniq_2g t2
            ON t1.cell_name = t2.cell_name
          WHERE t1.date_time BETWEEN TRUNC(SYSDATE) - 1 AND TRUNC(SYSDATE) - (1/24)
            AND t2.ville NOT IN (
              SELECT ville FROM sbo_eniq.mut_2G_ville_daily_kpi
            )
          GROUP BY t1.date_time, SUBSTR(t2.hua_cell_name,1,8), t2.ville
        )
        GROUP BY date_time, ville

        UNION

        /* Bloc 3 : Agrégation HUA + ERIC par ville/date */
        SELECT
          t1.tstamp,
          t1.ville,
          (t1.nbr_site_hua + t2.nbr_site_eric) AS nbr_site
        FROM (
          SELECT
            tstamp,
            ville,
            COUNT(DISTINCT SITE_HUA) AS nbr_site_hua
          FROM (
            SELECT
              tab1.tstamp,
              tab2.ville,
              SUBSTR(tab1.cell_name,1,8) AS SITE_HUA
            FROM SBO_ENIQ.HUA_2G_PERF_COUNTERS_DSM tab1
            JOIN sbo_eniq.dim_cell_2G tab2
              ON tab1.cell_name = tab2.cell_name
            WHERE tab1.tstamp BETWEEN TRUNC(SYSDATE) - 1 AND TRUNC(SYSDATE) - (1/24)
            GROUP BY tab1.tstamp, SUBSTR(tab1.cell_name,1,8), tab2.ville
          )
          GROUP BY tstamp, ville
        ) t1
        JOIN (
          SELECT
            date_time,
            ville,
            COUNT(DISTINCT SITE_ERIC) AS nbr_site_eric
          FROM (
            SELECT
              t1.date_time,
              t2.ville,
              SUBSTR(t2.hua_cell_name,1,8) AS SITE_ERIC
            FROM SBO_ENIQ.ENIQ_2G_COUNTERS_DSM t1
            JOIN SBO_ENIQ.dim_cell_eniq_2g t2
              ON t1.cell_name = t2.cell_name
            WHERE t1.date_time BETWEEN TRUNC(SYSDATE) - 1 AND TRUNC(SYSDATE) - (1/24)
            GROUP BY t1.date_time, SUBSTR(t2.hua_cell_name,1,8), t2.ville
          )
          GROUP BY date_time, ville
        ) t2
          ON t1.tstamp = t2.date_time
         AND t1.ville  = t2.ville
    )
    GROUP BY ville
),
s3 AS (
    SELECT villeid AS ville, MAX(nbr_site) AS nbr_site
    FROM (
        SELECT
          tstamp,
          villeid,
          COUNT(DISTINCT SITE_HUA) AS nbr_site
        FROM (
          SELECT
            tab1.tstamp,
            tab2.villeid,
            SUBSTR(tab1.cellname,1,8) AS SITE_HUA
          FROM sapbi.HUA_URAN_CELL_DSM tab1
          JOIN sapbi.DIM_CELL tab2
            ON tab1.cellname = tab2.cellname
          WHERE tab1.tstamp BETWEEN TRUNC(SYSDATE) - 1 AND TRUNC(SYSDATE) - (1/24)
            AND tab2.villeid NOT IN (
              SELECT villeid FROM sbo_eniq.mut_3G_ville_daily_kpi
            )
          GROUP BY tab1.tstamp, SUBSTR(tab1.cellname,1,8), tab2.villeid
        )
        GROUP BY tstamp, villeid

        UNION

        /* Bloc 2 : Ericsson (par ville) */
        SELECT
          date_time,
          ville,
          COUNT(DISTINCT SITE_ERIC) AS nbr_site_eric
        FROM (
          SELECT
            t1.date_time,
            t2.ville,
            SUBSTR(t2.hua_cell_name,1,8) AS SITE_ERIC
          FROM SBO_ENIQ.ENIQ_3G_RNC_COUNTERS_DSM t1
          JOIN SBO_ENIQ.dim_cell_eniq_3g t2
            ON t1.cell_name = t2.cellname
          WHERE t1.date_time BETWEEN TRUNC(SYSDATE) - 1 AND TRUNC(SYSDATE) - (1/24)
            AND t2.ville NOT IN (
              SELECT ville FROM sbo_eniq.mut_2G_ville_daily_kpi
            )
          GROUP BY t1.date_time, SUBSTR(t2.hua_cell_name,1,8), t2.ville
        )
        GROUP BY date_time, ville

        UNION

        /* Bloc 3 : Agrégé Huawei + Ericsson */
        SELECT
          t1.tstamp,
          t1.villeid,
          (t1.nbr_site_hua + t2.nbr_site_eric) AS nbr_site
        FROM (
          SELECT
            tstamp,
            villeid,
            COUNT(DISTINCT SITE_HUA) AS nbr_site_hua
          FROM (
            SELECT
              tab1.tstamp,
              tab2.villeid,
              SUBSTR(tab1.cellname,1,8) AS SITE_HUA
            FROM sapbi.HUA_URAN_CELL_DSM tab1
            JOIN sapbi.DIM_CELL tab2
              ON tab1.cellname = tab2.cellname
            WHERE tab1.tstamp BETWEEN TRUNC(SYSDATE) - 1 AND TRUNC(SYSDATE) - (1/24)
            GROUP BY tab1.tstamp, SUBSTR(tab1.cellname,1,8), tab2.villeid
          )
          GROUP BY tstamp, villeid
        ) t1
        JOIN (
          SELECT
            date_time,
            ville,
            COUNT(DISTINCT SITE_ERIC) AS nbr_site_eric
          FROM (
            SELECT
              t1.date_time,
              t2.ville,
              SUBSTR(t2.hua_cell_name,1,8) AS SITE_ERIC
            FROM SBO_ENIQ.ENIQ_3G_RNC_COUNTERS_DSM t1
            JOIN SBO_ENIQ.dim_cell_eniq_3g t2
              ON t1.cell_name = t2.cellname
            WHERE t1.date_time BETWEEN TRUNC(SYSDATE) - 1 AND TRUNC(SYSDATE) - (1/24)
            GROUP BY t1.date_time, SUBSTR(t2.hua_cell_name,1,8), t2.ville
          )
          GROUP BY date_time, ville
        ) t2
          ON t1.tstamp = t2.date_time
         AND t1.villeid = t2.ville
    )
    GROUP BY villeid
),
p AS (
    SELECT ville, MAX(latitude) AS latitude, MAX(longitude) AS longitude
    FROM sapbi.BI_PARAM_CITY_LAT_LONG GROUP BY ville
),
v2 AS (
    SELECT TRUNC(tstamp) AS jour, ville, MAX(vendor) AS vendor, MAX(trafic_voice) AS trafic,
           AVG(cssr_voix) AS cssr, AVG(dcr_voix) AS dcr
    FROM k2 GROUP BY TRUNC(tstamp), ville
),
v3 AS (
    SELECT TRUNC(tstamp) AS jour, villeid AS ville, MAX(vendor) AS vendor, MAX("3G_TRAFFIC_SPEECH_BH_ERL") AS trafic,
           AVG("3G_CALL_SETUP_SUCC_RATE_CS") AS cssr, AVG("3G_DROP_CALL_RATE_Speech") AS dcr
    FROM k3 GROUP BY TRUNC(tstamp), villeid
),
g0 AS (
    SELECT 'cssr2g' AS kpi, jour, ville, vendor, trafic, cssr AS val FROM v2
    UNION ALL SELECT 'dcr2g', jour, ville, vendor, trafic, dcr FROM v2
    UNION ALL SELECT 'dispo2g', dp.tstamp, dp.ville, v2.vendor, v2.trafic, dp.dispo_site
        FROM dp LEFT JOIN v2 ON v2.jour = dp.tstamp AND v2.ville = dp.ville
    UNION ALL SELECT 'cssr3g', jour, ville, vendor, trafic, cssr FROM v3
    UNION ALL SELECT 'dcr3g', jour, ville, vendor, trafic, dcr FROM v3
),
jj AS (
    SELECT kpi, MAX(jour) AS j FROM g0 GROUP BY kpi
),
g AS (
    SELECT g0.kpi, g0.jour, g0.ville, g0.vendor, g0.trafic, g0.val, g1.val AS val_v,
           MAX(CASE WHEN g0.ville <> '-' THEN g0.trafic END) OVER (PARTITION BY g0.kpi) AS trafic_max
    FROM g0
        JOIN jj ON jj.kpi = g0.kpi AND g0.jour = jj.j
        LEFT JOIN g0 g1 ON g1.kpi = g0.kpi AND g1.ville = g0.ville AND g1.jour = jj.j - 1
),
x AS (
    SELECT
        g.kpi,
        CASE g.kpi WHEN 'cssr2g' THEN '2G CSSR Voix' WHEN 'dcr2g' THEN '2G DCR Voix' WHEN 'dispo2g' THEN '2G Dispo site' WHEN 'cssr3g' THEN '3G CSSR CS' WHEN 'dcr3g' THEN '3G Drop Call Speech' END AS kpi_nom,
        CASE g.kpi WHEN 'cssr2g' THEN 'CSSR 2G' WHEN 'dcr2g' THEN 'DCR 2G' WHEN 'dispo2g' THEN 'Dispo 2G' WHEN 'cssr3g' THEN 'CSSR CS 3G' WHEN 'dcr3g' THEN 'DCR Speech 3G' END AS kpi_court,
        CASE g.kpi WHEN 'cssr2g' THEN 1 WHEN 'dcr2g' THEN 2 WHEN 'dispo2g' THEN 3 WHEN 'cssr3g' THEN 4 WHEN 'dcr3g' THEN 5 END AS kpi_ordre,
        CASE WHEN g.kpi IN ('cssr3g', 'dcr3g') THEN '3G' ELSE '2G' END AS techno,
        g.jour AS date_time,
        TO_CHAR(g.jour, 'DD/MM/YYYY') AS jour,
        g.ville,
        g.vendor,
        CAST(CASE WHEN g.kpi IN ('cssr3g', 'dcr3g') THEN s3.nbr_site ELSE s2.nbr_site END AS NUMBER(20,6)) AS nbr_sites,
        CAST(g.trafic AS NUMBER(20,6)) AS trafic_voix,
        CAST(100 * NVL(g.trafic, 0) / NULLIF(g.trafic_max, 0) AS NUMBER(20,6)) AS poids_trafic,
        CAST(g.val AS NUMBER(20,6)) AS valeur,
        CAST(g.val_v AS NUMBER(20,6)) AS valeur_veille,
        CAST(g.val - g.val_v AS NUMBER(20,6)) AS ecart,
        g.ville AS ville_nom,
        NVL2(g.val, TO_CHAR(g.val, 'FM9990D00', 'NLS_NUMERIC_CHARACTERS='', ''') || ' %', 'n.d.') AS valeur_txt,
        NVL2(g.val_v, TO_CHAR(g.val_v, 'FM9990D00', 'NLS_NUMERIC_CHARACTERS='', ''') || ' %', 'n.d.') AS veille_txt,
        NVL2(g.val - g.val_v, TO_CHAR(g.val - g.val_v, 'FMS9990D00', 'NLS_NUMERIC_CHARACTERS='', ''') || ' pt', 'n.d.') AS ecart_txt,
        NVL2(g.trafic, TO_CHAR(g.trafic, 'FM999G999G990D0', 'NLS_NUMERIC_CHARACTERS='', ''') || ' Erl', 'n.d.') AS trafic_txt,
        NVL(TO_CHAR(CASE WHEN g.kpi IN ('cssr3g', 'dcr3g') THEN s3.nbr_site ELSE s2.nbr_site END, 'FM99990'), 'n.d.') AS sites_txt,
        CAST(p.longitude AS NUMBER(20,6)) AS longitude,
        CAST(p.latitude AS NUMBER(20,6)) AS latitude,
        CASE g.kpi WHEN 'cssr2g' THEN CASE WHEN g.val >= 99 THEN 'CSSR 2G [99-100]' WHEN g.val >= 98 THEN 'CSSR 2G [98-99]' WHEN g.val >= 97 THEN 'CSSR 2G [97-98]' WHEN g.val >= 95 THEN 'CSSR 2G [95-97]' WHEN g.val >= 90 THEN 'CSSR 2G [90-95]' WHEN g.val >= 0 THEN 'CSSR 2G [0-90]' ELSE 'CSSR 2G n.d.' END WHEN 'dcr2g' THEN CASE WHEN g.val >= 2 THEN 'DCR 2G [2-100]' WHEN g.val >= 1 THEN 'DCR 2G [1-2]' WHEN g.val >= 0.5 THEN 'DCR 2G [0.5-1]' WHEN g.val >= 0 THEN 'DCR 2G [0-0.5]' ELSE 'DCR 2G n.d.' END WHEN 'dispo2g' THEN CASE WHEN g.val >= 99 THEN 'Dispo 2G [99-100]' WHEN g.val >= 98 THEN 'Dispo 2G [98-99]' WHEN g.val >= 97 THEN 'Dispo 2G [97-98]' WHEN g.val >= 95 THEN 'Dispo 2G [95-97]' WHEN g.val >= 90 THEN 'Dispo 2G [90-95]' WHEN g.val >= 0 THEN 'Dispo 2G [0-90]' ELSE 'Dispo 2G n.d.' END WHEN 'cssr3g' THEN CASE WHEN g.val >= 99 THEN 'CSSR 3G [99-100]' WHEN g.val >= 98 THEN 'CSSR 3G [98-99]' WHEN g.val >= 97 THEN 'CSSR 3G [97-98]' WHEN g.val >= 95 THEN 'CSSR 3G [95-97]' WHEN g.val >= 90 THEN 'CSSR 3G [90-95]' WHEN g.val >= 0 THEN 'CSSR 3G [0-90]' ELSE 'CSSR 3G n.d.' END WHEN 'dcr3g' THEN CASE WHEN g.val >= 2 THEN 'DCR 3G [2-100]' WHEN g.val >= 1 THEN 'DCR 3G [1-2]' WHEN g.val >= 0.5 THEN 'DCR 3G [0.5-1]' WHEN g.val >= 0 THEN 'DCR 3G [0-0.5]' ELSE 'DCR 3G n.d.' END END AS classe,
        CASE WHEN g.val IS NULL THEN 0
             WHEN g.kpi IN ('dcr2g', 'dcr3g') AND g.val >= 1 THEN 1
             WHEN g.kpi NOT IN ('dcr2g', 'dcr3g') AND g.val < 99 THEN 1 ELSE 0 END AS hors_seuil,
        CASE WHEN g.val IS NULL OR g.val_v IS NULL THEN 'Veille n.d.'
             WHEN (g.val - g.val_v) * CASE WHEN g.kpi IN ('dcr2g', 'dcr3g') THEN -1 ELSE 1 END <= -(CASE WHEN g.kpi IN ('dcr2g', 'dcr3g') THEN 0.3 ELSE 1 END) THEN 'Forte dégradation'
             WHEN (g.val - g.val_v) * CASE WHEN g.kpi IN ('dcr2g', 'dcr3g') THEN -1 ELSE 1 END <= -(CASE WHEN g.kpi IN ('dcr2g', 'dcr3g') THEN 0.1 ELSE 0.3 END) THEN 'Dégradation'
             WHEN (g.val - g.val_v) * CASE WHEN g.kpi IN ('dcr2g', 'dcr3g') THEN -1 ELSE 1 END >= (CASE WHEN g.kpi IN ('dcr2g', 'dcr3g') THEN 0.3 ELSE 1 END) THEN 'Forte amélioration'
             WHEN (g.val - g.val_v) * CASE WHEN g.kpi IN ('dcr2g', 'dcr3g') THEN -1 ELSE 1 END >= (CASE WHEN g.kpi IN ('dcr2g', 'dcr3g') THEN 0.1 ELSE 0.3 END) THEN 'Amélioration'
             ELSE 'Stable' END AS evolution
    FROM g
        LEFT JOIN s2 ON s2.ville = g.ville
        LEFT JOIN s3 ON s3.ville = g.ville
        LEFT JOIN p ON p.ville = g.ville
)
SELECT
    x.*,
    CASE WHEN x.hors_seuil = 1 THEN x.classe ELSE 'Dans le seuil' END AS classe_ko,
    x.classe AS classe_nom,
    CASE WHEN x.hors_seuil = 1 THEN 'crit' WHEN x.valeur IS NULL THEN 'info' ELSE 'ok' END AS statut,
    CAST(CASE WHEN x.hors_seuil = 1 THEN GREATEST(NVL(x.poids_trafic, 0), 6) ELSE 0 END AS NUMBER(20,6)) AS rayon_ko,
    CASE WHEN x.kpi = 'cssr2g' THEN x.valeur END AS v_cssr2g,
    CASE WHEN x.kpi = 'dcr2g' THEN x.valeur END AS v_dcr2g,
    CASE WHEN x.kpi = 'dispo2g' THEN x.valeur END AS v_dispo2g,
    CASE WHEN x.kpi = 'cssr3g' THEN x.valeur END AS v_cssr3g,
    CASE WHEN x.kpi = 'dcr3g' THEN x.valeur END AS v_dcr3g,
    COUNT(DISTINCT x.ville) OVER (PARTITION BY x.kpi) AS nb_villes_total
FROM x
