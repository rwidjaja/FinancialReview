-- cleanup_2026_11_11.sql
-- Repairs the bad data written on 2026-11-11 (price feed outage -> $0 prices).
-- Run MANUALLY, after backing up dashboard.db, e.g.:
--     sqlite3 server/dashboard.db ".backup server/dashboard.db.bak_pre_cleanup"
--     sqlite3 server/dashboard.db < server/scripts/cleanup_2026_11_11.sql
-- Safe to re-run (idempotent). All changes are in one transaction.
--
-- What it fixes
--  1. eod_values 2026-11-11: 9 non-cash symbols stored with price 0 (cash rows
--     alone give a bogus $257,619 day). No real prices exist for that day, so
--     the whole day is removed (readers fall back to the previous trading day).
--  2. balance_snapshots 2026-11-11 'close' = $257,619 (real value ~ $5.2-5.4M,
--     per its own session_high/low). Deleted rather than invented.
--  3. (OPTIONAL, commented out below) signals_history drawdown_breach rows: their "peak_value" (~$7.3M) was
--     synthetic (current value / (1 - weighted per-symbol 6M drawdown)), not a
--     recorded high; the highest real close is $6,223,286 (2026-10-06). The
--     detector now uses closes only; deleting the stale rows is the user's call.
-- Intentionally NOT touched: eod_values ASGI.RT 2026-09-24/25 (price 0). A
-- rights issue with no quote; zero is plausible and the new guard allows it.

BEGIN;

SELECT 'before eod_values 2026-11-11 rows'      AS what, COUNT(*) AS n FROM eod_values WHERE trade_date = '2026-11-11'
UNION ALL SELECT 'before balance_snapshots 2026-11-11', COUNT(*) FROM balance_snapshots WHERE date = '2026-11-11'
UNION ALL SELECT 'before drawdown_breach signals',      COUNT(*) FROM signals_history WHERE kind = 'drawdown_breach';

DELETE FROM eod_values
 WHERE trade_date = '2026-11-11'
   AND EXISTS (SELECT 1 FROM eod_values z
                WHERE z.trade_date = '2026-11-11' AND z.price = 0 AND z.shares > 0
                  AND z.symbol NOT LIKE '%.RT');

DELETE FROM balance_snapshots
 WHERE date = '2026-11-11' AND label = 'close' AND total_value < 1000000;

-- OPTIONAL (disabled by default): drop the old drawdown_breach alert history, whose
-- peak_value was synthetic. Uncomment only if you do not want to keep that history.
-- DELETE FROM signals_history WHERE kind = 'drawdown_breach';

SELECT 'after eod_values 2026-11-11 rows'       AS what, COUNT(*) AS n FROM eod_values WHERE trade_date = '2026-11-11'
UNION ALL SELECT 'after balance_snapshots 2026-11-11', COUNT(*) FROM balance_snapshots WHERE date = '2026-11-11'
UNION ALL SELECT 'after drawdown_breach signals',      COUNT(*) FROM signals_history WHERE kind = 'drawdown_breach'
UNION ALL SELECT 'max balance close',  MAX(total_value) FROM balance_snapshots WHERE label = 'close'
UNION ALL SELECT 'zero-price non-cash eod rows (excl .RT)', COUNT(*) FROM eod_values
           WHERE price = 0 AND shares > 0 AND symbol NOT LIKE '%.RT';

COMMIT;
