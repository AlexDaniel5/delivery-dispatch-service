\timing on
TRUNCATE orders, couriers;
CREATE TEMP TABLE cities AS
SELECT row_number() over () - 1 AS cid, lat, lon FROM (VALUES
 (40.71,-74.00),(34.05,-118.24),(41.88,-87.63),(29.76,-95.37),(33.45,-112.07),
 (51.51,-0.13),(48.86,2.35),(52.52,13.40),(40.42,-3.70),(41.90,12.50),
 (35.68,139.69),(37.57,126.98),(-33.87,151.21),(19.43,-99.13),(-23.55,-46.63),
 (28.61,77.21),(1.35,103.82),(55.76,37.62),(30.04,31.24),(-26.20,28.05)) v(lat,lon);
INSERT INTO couriers (id,name,lat,lon,status,current_order_id,created_at)
SELECT gen_random_uuid()::text, 'courier '||g,
       c.lat + (random()-0.5)*0.3, c.lon + (random()-0.5)*0.4,
       CASE WHEN r < 0.30 THEN 'available' WHEN r < 0.70 THEN 'busy' ELSE 'offline' END,
       NULL, now() - random()*interval '365 days'
FROM (SELECT g, random() r, (g % 20) cid FROM generate_series(1,50000) g) s JOIN cities c USING (cid);
INSERT INTO orders (id,status,pickup_lat,pickup_lon,dropoff_lat,dropoff_lon,courier_id,distance_km,eta_minutes,idempotency_key,created_at,updated_at)
SELECT gen_random_uuid()::text,
  CASE WHEN r < 0.0005 THEN 'pending' WHEN r < 0.003 THEN 'queued' WHEN r < 0.008 THEN 'assigned'
       WHEN r < 0.012 THEN 'picked_up' WHEN r < 0.04 THEN 'cancelled' ELSE 'delivered' END,
  c.lat + (random()-0.5)*0.3, c.lon + (random()-0.5)*0.4,
  c.lat + (random()-0.5)*0.3, c.lon + (random()-0.5)*0.4,
  NULL, random()*10, random()*20,
  CASE WHEN random() < 0.8 THEN gen_random_uuid()::text END,
  ts, ts + interval '30 minutes'
FROM (SELECT g, random() r, (g % 20) cid, now() - random()*interval '180 days' ts FROM generate_series(1,1000000) g) s JOIN cities c USING (cid);
-- active orders get a busy courier; give ~10% of delivered a courier too (simulating P1-3 fix where courier_id retained)
UPDATE orders o SET courier_id = x.id FROM (
  SELECT o2.id oid, c.id FROM (SELECT id, row_number() over () rn FROM orders WHERE status IN ('assigned','picked_up')) o2
  JOIN (SELECT id, row_number() over () rn FROM couriers WHERE status='busy') c USING (rn)) x WHERE o.id = x.oid;
VACUUM ANALYZE couriers; VACUUM ANALYZE orders;
SELECT status, count(*) FROM orders GROUP BY 1 ORDER BY 2 DESC;
SELECT status, count(*) FROM couriers GROUP BY 1;
SELECT pg_size_pretty(pg_total_relation_size('orders')) orders_sz, pg_size_pretty(pg_relation_size('ix_orders_status')) ix_status_sz;
