"""Low priority collection of the current recommendation city's public menu.
No job switching, filter confirmation, candidate reads or network calls under the UI lock.
"""
import ctypes
import threading
import time

import anomaly_monitor as am
from adapters import boss_electron as be, recommend_region as rr


class Deferred(Exception):
    pass


def require(ok):
    if not ok:
        raise Deferred()


def labels(nodes):
    names = [x for x, _ in nodes]
    require(names and names[0] == "不限" and len(names) == len(set(names)))
    return names[1:]


def preview(adapter, title, guard, due, *, sleep=time.sleep):
    """Use the uncommitted district column only. Never toggle an area or local switch."""
    def read(cleanup=False):
        guard(cleanup)
        value = rr.read(adapter, title)
        guard(cleanup)
        return value

    def click(node, cleanup=False):
        guard(cleanup)
        require(not be._element_is_offscreen(node))
        require(adapter.dispatch_action_once(node).get("ok"))
        sleep(.19)

    first = read()
    require(not first.city and "·" not in first.label and "•" not in first.label)
    click(first.trigger)
    opened = None
    expected = first.label
    choices = []
    original = None
    checked = None
    result = None

    def verify(p):
        require(p.city == opened.city and p.checked() == checked)
        require(labels(p.districts) == choices)
        return p

    def select(p, name, cleanup=False):
        nonlocal expected
        verify(p)
        require(p.label == expected)
        node = p.option(name)
        if be._element_is_offscreen(node):
            guard(cleanup)
            require(adapter.scroll_into_view(node).get("ok"))
            sleep(.15)
            p = verify(read(cleanup))
            require(p.label == expected)
            node = p.option(name)
        click(node, cleanup)
        expected = name if name != "不限" else (first.label if original == "不限" else opened.city)
        for _ in range(5):
            p = verify(read(cleanup))
            if p.label == expected:
                return p
            sleep(.12)
        raise Deferred()

    try:
        p = read()
        opened = p
        require(p.city and p.label == first.label)
        checked = p.checked()
        choices = labels(p.districts)
        require(0 < len(choices) <= 100)
        city = p.city.removesuffix("市") if p.city.endswith("市") and len(p.city) > 2 else p.city
        if p.label in choices:
            original = p.label
        else:
            require(p.label in ("不限", "区域", "地区", "地点", p.city, city) and not labels(p.areas))
            original = "不限"
        if not due(city):
            return None
        result = {}
        for name in choices:
            if p.label != name:
                p = select(p, name)
            areas = labels(p.areas)
            # Ensure the third column has actually finished changing.
            for _ in range(4):
                sleep(.18)
                p = verify(read())
                require(p.label == name)
                more = labels(p.areas)
                if areas == more and (more or _ >= 2):
                    break
                areas = more
            else:
                raise Deferred()
            require(len(areas) <= 300)
            if areas and areas in result.values():
                # Two districts can legitimately have the same list. Re-check after an empty column.
                p = select(p, "不限")
                require(not labels(p.areas))
                p = select(p, name)
                require(labels(p.areas) == areas)
            result[name] = areas
        require(any(result.values()))
    finally:
        # Yield immediately to manual activity, account changes and verification dialogs.
        # A hosting start may request cancellation, but cleanup still owns the same lock.
        p = read(True)
        if p.city:
            require(p.label == expected and (not opened or p.city == opened.city))
            if original is not None and p.label != first.label:
                p = select(p, original, True)
            require(p.label == first.label and (checked is None or p.checked() == checked))
            click(p.trigger, True)
        last = read(True)
        require(not last.city and last.label == first.label)
    return city, result


def attach():
    # Independent UIA handles in this thread. Never replace the hosting adapter's binding.
    adapter = be.BossElectronAdapter()
    wins = adapter.find_main_windows()
    require(len(wins) == 1)
    win = wins[0]
    require(win.is_visible and not win.is_iconic and not win.is_foreground)
    docs = adapter.discover_documents(win.hwnd, timeout_s=.2)
    layers = adapter.classify_document_layers(docs)
    require(not layers.resume_frame and layers.active_module in ("recommend", "unknown", "other"))
    for doc in docs:
        require(not (am.HUMAN_VERIFICATION_URL_RE.search(doc.url or "") or
                     am.LOGIN_EXPIRED_URL_RE.search(doc.url or "") or
                     am.HUMAN_VERIFICATION_TEXT_RE.search(doc.name or "")))
    frame = layers.recommend_frame
    if frame is None:
        # Some Electron builds expose the visible document but omit the nested URL.
        uia = adapter.backend._get_uia()
        root = uia.ElementFromHandle(win.hwnd)
        docs = root.FindAll(4, uia.CreatePropertyCondition(30003, 50030))
        matches = []
        for i in range(docs.Length):
            doc = docs.GetElement(i)
            if not doc.CurrentIsOffscreen:
                require(not am.HUMAN_VERIFICATION_TEXT_RE.search(doc.CurrentName or ""))
                if doc.CurrentName == "推荐牛人":
                    matches.append(doc)
        require(len(matches) == 1)
        elem = matches[0]
        frame = be.DocumentInfo(tuple(elem.GetRuntimeId()), "", win.hwnd, element=elem, name="推荐牛人")
        layers.recommend_frame = frame
    require(not frame.is_offscreen and not be._element_is_offscreen(frame.element))
    adapter.bound_window = win
    adapter.bound_layers = layers
    title = adapter._extract_live_recommend_header(frame, walker=adapter._resolve_walker())["current_job_title"]
    require(title)
    return adapter, title


def idle_seconds():
    class LastInput(ctypes.Structure):
        _fields_ = [("size", ctypes.c_uint), ("tick", ctypes.c_uint)]
    value = LastInput(ctypes.sizeof(LastInput), 0)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(value)):
        return 0
    return ((ctypes.windll.kernel32.GetTickCount() - value.tick) & 0xffffffff) / 1000


class CityCollector:
    def __init__(self, server):
        self.server = server
        self.interrupt = threading.Event()
        self.cooldown = 0
        self.seen = {}
        self.person = None

    def yield_now(self):
        self.cooldown = time.monotonic() + 45
        self.interrupt.set()

    def available(self):
        s = self.server
        return (not s._retry_flush_stop.is_set() and not s._terminating.is_set()
                and not s._monthly_reading.is_set() and not s._render_restarting.is_set()
                and not s.anomaly_monitor.active_alert and s.is_idle_for_background_boss_ui()
                and not s._has_blocking_anomaly_for_schedule() and not s._cloud_blocked
                and time.monotonic() >= self.cooldown)

    def tick(self):
        s = self.server
        client = s.platform_client
        if not self.available() or idle_seconds() < 25:
            return
        person = client.operation_person_stamp()
        if not person[0]:
            return
        if person != self.person:
            self.seen.clear()
            self.person = person
        self.interrupt.clear()
        if not self.available():
            return

        def locked(fn):
            require(self.available() and not self.interrupt.is_set())
            require(s._boss_ui_lock.acquire(blocking=False))
            try:
                require(self.available() and not self.interrupt.is_set())
                return fn()
            finally:
                s._boss_ui_lock.release()

        def identify():
            a, title = attach()
            return a.bound_window.hwnd, title
        key = locked(identify)
        if self.seen.get(key, (0, ""))[0] > time.monotonic():
            return
        catalog = client._request_json("GET", "/boss-regions/catalog", operation_person=person, timeout_seconds=5)
        require(catalog.get("can_collect") and isinstance(catalog.get("cities"), list))
        known = {row["city"]: row for row in catalog["cities"]}

        cached_city = self.seen.get(key, (0, ""))[1]
        if cached_city and not known.get(cached_city, {}).get("due", True):
            self.seen[key] = (time.monotonic() + 180, cached_city)
            return
        observed = []
        def due(city):
            observed.append(city)
            return known.get(city, {}).get("due", True)

        def scan():
            a, title = attach()
            require((a.bound_window.hwnd, title) == key)
            def guard(cleanup):
                require(not s.anomaly_monitor.active_alert and not s._terminating.is_set())
                require(client.operation_person_stamp() == person)
                require(ctypes.windll.user32.IsWindow(key[0]) and not ctypes.windll.user32.IsIconic(key[0]))
                require(ctypes.windll.user32.GetForegroundWindow() != key[0])
                require(not a.detect_boss_app_error_window())
                require(not be._element_is_offscreen(a.bound_layers.recommend_frame.element))
                if not cleanup:
                    require(self.available() and not self.interrupt.is_set() and idle_seconds() >= 2)
            guard(False)
            frame = a.bound_layers.recommend_frame
            samples = s.anomaly_monitor.collector._sample_element_texts(
                frame.element, a._resolve_walker(),
                skip_subtree=lambda n: be._element_automation_id(n) == "recommend-list")
            require(not any(am.HUMAN_VERIFICATION_TEXT_RE.search(t) for t in samples))
            return preview(a, title, guard, due)

        snapshot = locked(scan)
        if snapshot:
            city, districts = snapshot
            require(client.operation_person_stamp() == person and not self.interrupt.is_set())
            body = {"city": city, "order": list(districts), "districts": districts,
                    "revision": known.get(city, {}).get("revision", 0)}
            ack = client._request_json("PUT", "/boss-regions/city", body=body,
                                       operation_person=person, timeout_seconds=8)
            count = sum(map(len, districts.values()))
            require(ack.get("count") == count and ack.get("district_count") == len(districts))
            s.log("info", "platform", f"商圈已同步 · {len(districts)} 个区县 · {count} 个商圈")
        self.seen[key] = (time.monotonic() + 180, observed[0])

    def run(self):
        while not self.server._retry_flush_stop.wait(60):
            try:
                self.tick()
            except Deferred:
                self.cooldown = time.monotonic() + 45
            except Exception:
                # No retry loop inside a session, no UI alert and no private menu text in logs.
                self.cooldown = time.monotonic() + 300
                self.server.log("info", "platform", "商圈采集稍后重试，原筛选和云端数据保留")

