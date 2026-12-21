\echo === Q1 refresh_metrics
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT status, count(*) FROM orders GROUP BY status;
\echo === Q2 pop_next_queued (as emitted: no LIMIT)
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT * FROM orders WHERE status='queued' ORDER BY created_at, id;
\echo === Q2b with LIMIT 1
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT * FROM orders WHERE status='queued' ORDER BY created_at, id LIMIT 1;
\echo === Q3 nearest courier scan
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT * FROM couriers WHERE status='available';
\echo === Q4 list_orders no filter
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT count(*) FROM orders;
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT * FROM orders ORDER BY created_at DESC, id LIMIT 50 OFFSET 0;
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT * FROM orders ORDER BY created_at DESC, id LIMIT 50 OFFSET 500000;
\echo === Q5 list_orders status=delivered
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT count(*) FROM orders WHERE status='delivered';
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT * FROM orders WHERE status='delivered' ORDER BY created_at DESC, id LIMIT 50;
\echo === Q5b list_orders status=queued
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT * FROM orders WHERE status='queued' ORDER BY created_at DESC, id LIMIT 50;
\echo === Q6 list_orders courier_id
SELECT courier_id FROM orders WHERE courier_id IS NOT NULL LIMIT 1 \gset
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT count(*) FROM orders WHERE courier_id=:'courier_id';
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT * FROM orders WHERE courier_id=:'courier_id' ORDER BY created_at DESC, id LIMIT 50;
\echo === Q7 list_couriers
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT * FROM couriers WHERE status='available' ORDER BY created_at, id LIMIT 50 OFFSET 0;
\echo === Q8 idempotency lookup
SELECT idempotency_key FROM orders WHERE idempotency_key IS NOT NULL LIMIT 1 \gset
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT * FROM orders WHERE idempotency_key=:'idempotency_key';
\echo === stats on status
SELECT attname, n_distinct, most_common_vals, most_common_freqs FROM pg_stats WHERE tablename='orders' AND attname='status';
