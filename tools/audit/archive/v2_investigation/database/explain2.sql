\timing on
CREATE INDEX ix_orders_queue ON orders (created_at, id) WHERE status = 'queued';
CREATE INDEX ix_orders_created_desc ON orders (created_at DESC, id);
CREATE INDEX ix_orders_courier_created ON orders (courier_id, created_at DESC, id);
CREATE INDEX ix_orders_status_created ON orders (status, created_at DESC, id);
CREATE INDEX ix_orders_created_asc ON orders (created_at, id);
ANALYZE orders;
\timing off
\echo === Q2 pop no LIMIT
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT * FROM orders WHERE status='queued' ORDER BY created_at, id;
\echo === Q2b pop LIMIT 1
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT * FROM orders WHERE status='queued' ORDER BY created_at, id LIMIT 1;
\echo === Q2c pop LIMIT 1 FOR UPDATE SKIP LOCKED
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT * FROM orders WHERE status='queued' ORDER BY created_at, id LIMIT 1 FOR UPDATE SKIP LOCKED;
\echo === Q4 list first page
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT * FROM orders ORDER BY created_at DESC, id LIMIT 50 OFFSET 0;
\echo === Q4 list deep page
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT * FROM orders ORDER BY created_at DESC, id LIMIT 50 OFFSET 500000;
\echo === Q4 keyset
SELECT created_at ca, id cid FROM orders ORDER BY created_at DESC, id OFFSET 500000 LIMIT 1 \gset
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT * FROM orders WHERE (created_at < :'ca') OR (created_at = :'ca' AND id > :'cid') ORDER BY created_at DESC, id LIMIT 50;
\echo === Q5 delivered list
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT * FROM orders WHERE status='delivered' ORDER BY created_at DESC, id LIMIT 50;
\echo === Q6 courier list
SELECT courier_id FROM orders WHERE courier_id IS NOT NULL LIMIT 1 \gset
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT count(*) FROM orders WHERE courier_id=:'courier_id';
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT * FROM orders WHERE courier_id=:'courier_id' ORDER BY created_at DESC, id LIMIT 50;
