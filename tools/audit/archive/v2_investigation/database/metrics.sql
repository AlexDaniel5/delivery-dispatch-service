CREATE INDEX ix_orders_active_status ON orders (status) WHERE status IN ('pending','queued','assigned','picked_up');
ANALYZE orders;
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT status, count(*) FROM orders WHERE status IN ('pending','queued','assigned','picked_up') GROUP BY status;
