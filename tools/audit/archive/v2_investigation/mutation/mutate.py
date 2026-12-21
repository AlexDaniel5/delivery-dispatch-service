"""Apply one mutant at a time to the work copy, run pytest, record failures."""
import re, subprocess, sys, pathlib, os
ROOT = pathlib.Path("/tmp/claude-1000/s/524240135651/scratchpad/work-test/repo")
PY = "/tmp/claude-1000/s/524240135651/scratchpad/venv/bin/python"
M_ORIG = [
 ("M01 drop status guard in claim UPDATE", "app/dispatch.py",
  "                            Courier.id == courier.id,\n                            Courier.status == CourierStatus.AVAILABLE,\n",
  "                            Courier.id == courier.id,\n"),
 ("M02 radius > -> >=", "app/dispatch.py", "if distance > self.settings.assignment_radius_km:", "if distance >= self.settings.assignment_radius_km:"),
 ("M03 radius check removed", "app/dispatch.py", "if distance > self.settings.assignment_radius_km:\n                continue", "if False:\n                continue"),
 ("M04 drop rollback on race loss", "app/dispatch.py", "                    session.rollback()\n                    continue", "                    continue"),
 ("M05 race loss -> give up (return False)", "app/dispatch.py", "                    session.rollback()\n                    continue", "                    session.rollback()\n                    return False"),
 ("M06 remove QUEUED->ASSIGNED... no: remove PICKED_UP->CANCELLED", "app/state_machine.py", "OrderStatus.PICKED_UP: frozenset({OrderStatus.DELIVERED, OrderStatus.CANCELLED})", "OrderStatus.PICKED_UP: frozenset({OrderStatus.DELIVERED})"),
 ("M07 add illegal ASSIGNED->QUEUED", "app/state_machine.py", "OrderStatus.ASSIGNED: frozenset({OrderStatus.PICKED_UP, OrderStatus.CANCELLED})", "OrderStatus.ASSIGNED: frozenset({OrderStatus.PICKED_UP, OrderStatus.CANCELLED, OrderStatus.QUEUED})"),
 ("M08 FIFO: drop ORDER BY", "app/dispatch.py", "                .order_by(Order.created_at.asc(), Order.id.asc())\n", ""),
 ("M09 FIFO: order by id only", "app/dispatch.py", ".order_by(Order.created_at.asc(), Order.id.asc())", ".order_by(Order.id.asc())"),
 ("M10 release_courier skips process_queue", "app/dispatch.py", "        session.commit()\n        self.process_queue(session)\n\n    def update_courier", "        session.commit()\n\n    def update_courier"),
 ("M11 PATCH /couriers without auth", "app/main.py", '    "/couriers/{courier_id}",\n    response_model=CourierRead,\n    dependencies=[Depends(require_api_key)],', '    "/couriers/{courier_id}",\n    response_model=CourierRead,'),
 ("M12 idempotency IntegrityError -> re-raise", "app/dispatch.py", "            session.rollback()\n            if idempotency_key is None:\n                raise", "            session.rollback()\n            raise"),
 ("M13 idempotency pre-check removed", "app/dispatch.py", "            if existing is not None:\n                return existing, False\n\n        order = Order(", "\n        order = Order("),
 ("M14 ETA formula *60 dropped", "app/geo.py", "return (distance_km / speed_kmh) * 60.0", "return (distance_km / speed_kmh) * 60"),
 ("M15 ETA uses dropoff leg add", "app/dispatch.py", "order.eta_minutes = eta_minutes(distance, self.settings.courier_speed_kmh)", "order.eta_minutes = eta_minutes(distance * 1.3, self.settings.courier_speed_kmh)"),
 ("M16 no metrics refresh in transition", "app/dispatch.py", "        session.refresh(order)\n        self.refresh_metrics(session)\n        self._publish(order, previous)\n        logger.info(\n            \"order transition\"", "        session.refresh(order)\n        self._publish(order, previous)\n        logger.info(\n            \"order transition\""),
 ("M17 terminal release only on DELIVERED (cancel leaks courier)", "app/dispatch.py", "is_terminal = target in (OrderStatus.DELIVERED, OrderStatus.CANCELLED)", "is_terminal = target in (OrderStatus.DELIVERED,)"),
 ("M18 keep courier_id on terminal order", "app/dispatch.py", "            order.courier_id = None\n", ""),
 ("M19 update_courier allows busy->offline", "app/dispatch.py", "if changing_status and courier.status == CourierStatus.BUSY:", "if False:"),
 ("M20 update_courier no queue drain", "app/dispatch.py", "        if courier.status == CourierStatus.AVAILABLE:\n            self.process_queue(session)", "        if False:\n            self.process_queue(session)"),
 ("M21 try_assign ignores order status guard", "app/dispatch.py", "        if order.status not in (OrderStatus.PENDING, OrderStatus.QUEUED):\n            return False\n", ""),
 ("M22 auth: constant 'not in' -> accept any non-empty", "app/auth.py", "if x_api_key not in settings.api_key_set:", "if not x_api_key:"),
 ("M23 courier not set current_order_id", "app/dispatch.py", ".values(status=CourierStatus.BUSY, current_order_id=order.id)", ".values(status=CourierStatus.BUSY)"),
 ("M24 nearest: < -> <= (picks last tie)", "app/dispatch.py", "if best is None or distance < best[1]:", "if best is None or distance <= best[1]:"),
 ("M25 nearest -> farthest", "app/dispatch.py", "if best is None or distance < best[1]:", "if best is None or distance > best[1]:"),
 ("M26 list_orders newest-first -> oldest", "app/main.py", ".order_by(Order.created_at.desc(), Order.id.asc())", ".order_by(Order.created_at.asc(), Order.id.asc())"),
 ("M27 auto_create ignored (lifespan never creates)", "app/main.py", "    if get_settings().auto_create_tables:\n        init_db()", "    pass"),
 ("M28 middleware no X-Request-ID reset (none) -> drop ws unsubscribe", "app/main.py", "        event_bus.unsubscribe(queue)", "        pass"),
 ("M29 publish skipped on assignment", "app/dispatch.py", "                self.refresh_metrics(session)\n                self._publish(order, previous)", "                self.refresh_metrics(session)"),
 ("M30 haversine uses asin(sqrt(a)) without clamp", "app/geo.py", "c = 2 * math.asin(min(1.0, math.sqrt(a)))", "c = 2 * math.asin(math.sqrt(a))"),
]
M2 = [
 ("M31 ETA x6 instead of x60", "app/geo.py", "return (distance_km / speed_kmh) * 60.0", "return (distance_km / speed_kmh) * 6.0"),
 ("M32 create_courier no queue drain", "app/main.py", "    session.refresh(courier)\n    dispatch.process_queue(session)\n", "    session.refresh(courier)\n"),
 ("M33 list_orders courier filter ignored", "app/main.py", "        filters.append(Order.courier_id == courier_id)", "        pass"),
 ("M34 list total ignores filters", "app/main.py", "total = session.scalar(select(func.count()).select_from(Order).where(*filters)) or 0", "total = session.scalar(select(func.count()).select_from(Order)) or 0"),
 ("M35 lifespan no bind_loop", "app/main.py", "    event_bus.bind_loop(asyncio.get_running_loop())\n", ""),
 ("M36 JSON log drops request_id", "app/logging_config.py", "            payload[\"request_id\"] = request_id", "            pass"),
 ("M37 JSON log drops extra fields", "app/logging_config.py", "                payload[key] = value", "                pass"),
 ("M38 advance_order ignores current_order_id guard", "app/dispatch.py", "if courier is not None and courier.current_order_id == freed_order_id:", "if courier is not None:"),
 ("M39 update_courier no refresh after drain", "app/dispatch.py", "            self.process_queue(session)\n            session.refresh(courier)\n        return courier", "            self.process_queue(session)\n        return courier"),
 ("M40 OrderCreate dropoff_lat unbounded", "app/schemas.py", "    dropoff_lat: float = Field(ge=-90, le=90)", "    dropoff_lat: float"),
 ("M41 CourierCreate name allows empty", "app/schemas.py", "    name: str = Field(min_length=1, max_length=255)", "    name: str = Field(max_length=255)"),
 ("M42 status code 201 always (replay)", "app/main.py", "response.status_code = 201 if created else 200", "response.status_code = 201"),
 ("M43 health always ok (no change) -> metrics content type", "app/main.py", "media_type=CONTENT_TYPE_LATEST", "media_type=\"text/plain\""),
 ("M44 assignments_total not incremented", "app/dispatch.py", "                assignments_total.inc()\n", ""),
 ("M45 websocket handler swallows nothing: drop unsubscribe+finally", "app/events.py", "        self._subscribers.discard(queue)", "        pass"),
]
M = M2 if os.environ.get("SET")=="2" else (M_ORIG + M2 if os.environ.get("SET")=="all" else M_ORIG)
sel = sys.argv[1:] 
for name, f, old, new in M:
    if sel and name.split()[0] not in sel: continue
    p = ROOT / f; src = p.read_text()
    if src.count(old) != 1:
        print(f"{name}: PATTERN COUNT {src.count(old)}"); continue
    p.write_text(src.replace(old, new))
    try:
        r = subprocess.run([PY, "-m", "pytest", "-p", "no:cacheprovider", "-o", "asyncio_default_fixture_loop_scope=function", "-q", "-x" if False else "-q", "--timeout=60"] if False else
                           [PY, "-m", "pytest", "-p", "no:cacheprovider", "-o", "asyncio_default_fixture_loop_scope=function", "-q"],
                           cwd=ROOT, capture_output=True, text=True, timeout=90)
        failed = re.findall(r"^(?:FAILED|ERROR) (\S+)", r.stdout, re.M)
        summary = r.stdout.strip().splitlines()[-1] if r.stdout.strip() else r.stderr[-300:]
        status = "KILLED" if r.returncode != 0 else "SURVIVED"
        print(f"{name}: {status} | {summary} | {', '.join(x.split('::')[-1] for x in failed[:4])}")
    except subprocess.TimeoutExpired:
        print(f"{name}: KILLED(timeout=hang)")
    finally:
        p.write_text(src)
