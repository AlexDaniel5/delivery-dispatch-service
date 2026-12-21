SELECT created_at ca, id cid FROM orders ORDER BY created_at DESC, id DESC OFFSET 500000 LIMIT 1 \gset
\echo === keyset row comparison, uniform DESC (uses ix_orders_created_desc backward? or needs (created_at,id) asc index scanned backward)
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT * FROM orders WHERE (created_at, id) < (:'ca'::timestamptz, :'cid') ORDER BY created_at DESC, id DESC LIMIT 50;
\echo === count(*) for total with indexes
EXPLAIN (ANALYZE, COSTS OFF) SELECT count(*) FROM orders;
\echo === planner estimate as cheap total
EXPLAIN SELECT 1 FROM orders;
SELECT reltuples::bigint FROM pg_class WHERE relname='orders';
